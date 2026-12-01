"""Members' own pictures (D6 #354, ADR-0043).

A member uploads a JPEG, PNG or WebP of at most 2 MB, or asks for the picture their Google sign-in carries. Either
way the API decodes it, crops it to a centred square, scales it to 256 px and stores a fresh WebP: re-encoding keeps
no EXIF, so location and device data never reach the site. Before it is stored, a vision model checks that it is fit
for a professional forum; a refused picture is not stored. Without a model key the upload answers 503, never storing
an unchecked picture.

GET /avatars/{key}.webp serves a picture by its public key, which changes with every new picture, so it can be cached
forever. Forum posts carry the key only when they are signed (app.visible_forum_posts); anonymous and AI posts never
do. Removing the picture, or the account, deletes the row.
"""

import base64
import io
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import warnings
from collections.abc import Callable
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request, Response
from fastapi.concurrency import run_in_threadpool
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, ConfigDict

from guthub_api.accounts import SignedIn
from guthub_api.comments import PRIVATE
from guthub_api.db import Conn, get_conn

router = APIRouter()
logger = logging.getLogger("guthub_api.avatars")

type Db = Annotated[Conn, Depends(get_conn)]
type Check = Callable[[bytes], tuple[bool, str]]

MAX_UPLOAD = 2 * 1024 * 1024
SIZE = 256
TYPES = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
MAX_PIXELS = 25_000_000  # checked from the header, before any pixel is decoded
Image.MAX_IMAGE_PIXELS = MAX_PIXELS
GOOGLE_HOST = "lh3.googleusercontent.com"
MODEL = "claude-haiku-5-5"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["allowed", "reason"],
    "properties": {"allowed": {"type": "boolean"}, "reason": {"type": "string"}},
}
PROMPT = (
    "This image will be a member's profile picture on a forum for colorectal surgeons. Allow ordinary portraits, "
    "illustrations, logos, landscapes and similar. Refuse nudity or sexual content, graphic gore or clinical images "
    "of patients, hate symbols, harassment, or text that advertises or insults. Answer in JSON."
)


class GooglePicture(BaseModel):
    model_config = ConfigDict(extra="forbid")


def processed(raw: bytes) -> bytes:
    """A 256 px square WebP from an uploaded picture, with no metadata. Raises ValueError for anything unusable."""
    try:
        with warnings.catch_warnings():
            # Pillow only warns between MAX_IMAGE_PIXELS and twice that; treat the warning as a refusal too.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            image = Image.open(io.BytesIO(raw))
        with image:
            width, height = image.size
            if image.format not in TYPES.values() or width * height > MAX_PIXELS:
                raise ValueError("unsupported or oversized picture")
            image.draft("RGB", (SIZE * 2, SIZE * 2))  # JPEG: decode at reduced scale; others ignore it
            image.load()
            square = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (SIZE, SIZE), Image.Resampling.LANCZOS)
    except (UnidentifiedImageError, Image.DecompressionBombError, Image.DecompressionBombWarning, OSError) as error:
        raise ValueError("not a readable picture") from error
    out = io.BytesIO()
    square.save(out, "WEBP", quality=82, method=6)
    return out.getvalue()


def anthropic_check(api_key: str) -> Check:
    from anthropic import Anthropic

    client = Anthropic(api_key=api_key)

    def check(webp: bytes) -> tuple[bool, str]:
        response = client.beta.messages.create(
            model=MODEL,
            max_tokens=400,
            output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/webp",
                                "data": base64.b64encode(webp).decode(),
                            },
                        },
                        {"type": "text", "text": PROMPT},
                    ],
                }
            ],
        )
        if response.stop_reason != "end_turn":
            return False, f"check stopped: {response.stop_reason}"
        answer = json.loads(next(b.text for b in response.content if b.type == "text"))
        return bool(answer["allowed"]), str(answer["reason"])[:300]

    return check


def _store(request: Request, db: Db, user_id: UUID, raw: bytes, source: str) -> dict[str, str]:
    check: Check | None = request.app.state.avatar_check
    if check is None:
        raise HTTPException(status_code=503, detail="Picture uploads are not available")
    try:
        webp = processed(raw)
    except ValueError as error:
        raise HTTPException(status_code=422, detail="Upload a JPEG, PNG or WebP picture") from error
    try:
        allowed, reason = check(webp)
    except Exception as error:
        logger.exception("avatar check failed")
        raise HTTPException(status_code=503, detail="The picture could not be checked; try again later") from error
    if not allowed:
        logger.info("avatar refused", extra={"reason": reason})
        raise HTTPException(status_code=422, detail="This picture cannot be used as a profile picture")
    row = db.execute(
        "insert into app.avatars (account_id, image, source) values (%s, %s, %s)"
        " on conflict (account_id) do update set image = excluded.image, source = excluded.source,"
        " key = gen_random_uuid(), created_at = now() returning key",
        (user_id, webp, source),
    ).fetchone()
    assert row is not None
    return {"avatar": str(row["key"])}


def _member(db: Db, user_id: UUID) -> None:
    if db.execute("select 1 from app.accounts where id = %s and deleted_at is null", (user_id,)).fetchone() is None:
        raise HTTPException(status_code=409, detail="Choose a display name first")


@router.put("/me/avatar")
async def upload_avatar(user: SignedIn, db: Db, request: Request, response: Response) -> dict[str, str]:
    response.headers.update(PRIVATE)
    if request.headers.get("content-type", "").split(";")[0].strip() not in TYPES:
        raise HTTPException(status_code=422, detail="Upload a JPEG, PNG or WebP picture")
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_UPLOAD:
            raise HTTPException(status_code=422, detail="The picture must be 2 MB or smaller")
    # Decoding, the model check and the database are blocking; keep them off the event loop.
    return await run_in_threadpool(_upload, request, db, user.id, raw)


def _upload(request: Request, db: Db, user_id: UUID, raw: bytes) -> dict[str, str]:
    _member(db, user_id)
    return _store(request, db, user_id, raw, "upload")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        raise urllib.error.HTTPError(args[0].full_url, 400, "redirect refused", args[3], None)


def google_picture(url: str) -> bytes:
    """Google's picture for the session. The URL comes from user_metadata, which a member can edit, so it is held to
    Google's picture host exactly, over HTTPS, with no redirects: at worst a member fetches another Google picture,
    which is then checked like any upload."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != GOOGLE_HOST or parsed.port not in (None, 443):
        raise ValueError("not a Google profile picture")
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(urllib.request.Request(url), timeout=10) as answer:
        data = answer.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise ValueError("too large")
    return data


@router.post("/me/avatar/google")
def use_google_avatar(body: GooglePicture, user: SignedIn, db: Db, request: Request, response: Response) -> Any:
    response.headers.update(PRIVATE)
    url = user.picture
    if not url:
        raise HTTPException(status_code=409, detail="This sign-in has no Google picture")
    _member(db, user.id)
    try:
        raw = request.app.state.google_picture(url)
    except Exception as error:
        raise HTTPException(status_code=503, detail="The Google picture could not be fetched") from error
    return _store(request, db, user.id, raw, "google")


@router.delete("/me/avatar", status_code=204)
def remove_avatar(user: SignedIn, db: Db, response: Response) -> None:
    response.headers.update(PRIVATE)
    db.execute("delete from app.avatars where account_id = %s", (user.id,))


@router.get("/avatars/{key}.webp")
def avatar_image(key: Annotated[UUID, Path()], db: Db) -> Response:
    row = db.execute(
        "select v.image from app.avatars v join app.accounts a on a.id = v.account_id"
        " where v.key = %s and a.deleted_at is null",
        (key,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Picture not found")
    return Response(
        content=bytes(row["image"]),
        media_type="image/webp",
        headers={"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"},
    )
