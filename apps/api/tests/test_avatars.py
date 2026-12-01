"""Members' own pictures (D6 #354) against the real database, connected as guthub_api.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import io
import os
import time
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from PIL import Image

from guthub_api.auth import TokenVerifier
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
ISSUER = "http://auth.test/auth/v1"
KEY = ec.generate_private_key(ec.SECP256R1())
GOOGLE = "https://lh3.googleusercontent.com/a/photo"


def bearer(user: uuid.UUID, **claims: Any) -> dict[str, str]:
    now = int(time.time())
    payload = {"sub": str(user), "aud": "authenticated", "iss": ISSUER, "role": "authenticated", "iat": now}
    return {"Authorization": f"Bearer {jwt.encode({**payload, 'exp': now + 600, **claims}, KEY, algorithm='ES256')}"}


def jpeg(size: tuple[int, int] = (800, 600), *, gps: bool = False) -> bytes:
    image = Image.new("RGB", size, (200, 80, 60))
    out = io.BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"  # camera make
    if gps:
        exif[0x8825] = {1: "N", 2: (25.0, 2.0, 0.0)}
    image.save(out, "JPEG", exif=exif.tobytes())
    return out.getvalue()


class Checker:
    def __init__(self) -> None:
        self.allow = True
        self.seen: list[bytes] = []

    def __call__(self, webp: bytes) -> tuple[bool, str]:
        self.seen.append(webp)
        return self.allow, "ok" if self.allow else "graphic clinical image"


@pytest.fixture
def members() -> Iterator[list[uuid.UUID]]:
    ids = [uuid.uuid4(), uuid.uuid4()]
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        for i, uid in enumerate(ids):
            conn.execute("insert into auth.users (id, email) values (%s, %s)", (uid, f"{uid}@example.test"))
            conn.execute("insert into app.accounts (id, display_name) values (%s, %s)", (uid, f"Member {i}"))
        yield ids
        conn.execute("delete from auth.users where id = any(%s)", (ids,))


@pytest.fixture
def checker() -> Checker:
    return Checker()


@pytest.fixture
def client(checker: Checker) -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL))  # pyright: ignore[reportArgumentType]
    app.state.avatar_check = checker
    app.state.google_picture = lambda url: jpeg((300, 500)) if url == GOOGLE else b""
    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


def upload(client: TestClient, user: uuid.UUID, body: bytes, kind: str = "image/jpeg") -> Any:
    return client.put(f"{API_PREFIX}/me/avatar", content=body, headers={**bearer(user), "Content-Type": kind})


def test_an_upload_becomes_a_256_px_webp_without_metadata(client: TestClient, members: list[uuid.UUID]) -> None:
    sent = upload(client, members[0], jpeg(gps=True))
    assert sent.status_code == 200, sent.text
    key = sent.json()["avatar"]
    assert client.get(f"{API_PREFIX}/me", headers=bearer(members[0])).json()["avatar"] == key
    served = client.get(f"{API_PREFIX}/avatars/{key}.webp")
    assert served.status_code == 200 and served.headers["content-type"] == "image/webp"
    assert "immutable" in served.headers["cache-control"]
    with Image.open(io.BytesIO(served.content)) as image:
        assert image.format == "WEBP" and image.size == (256, 256)
        assert not image.getexif()
    assert b"PhoneMaker" not in served.content


def test_a_new_picture_gets_a_new_key_and_removing_it_unpublishes_it(
    client: TestClient, members: list[uuid.UUID]
) -> None:
    first = upload(client, members[0], jpeg()).json()["avatar"]
    second = upload(client, members[0], jpeg((400, 400))).json()["avatar"]
    assert first != second
    assert client.get(f"{API_PREFIX}/avatars/{first}.webp").status_code == 404
    assert client.delete(f"{API_PREFIX}/me/avatar", headers=bearer(members[0])).status_code == 204
    assert client.get(f"{API_PREFIX}/avatars/{second}.webp").status_code == 404
    assert "avatar" not in client.get(f"{API_PREFIX}/me", headers=bearer(members[0])).json()


@pytest.mark.parametrize(
    ("body", "kind"),
    [(b"GIF89a....", "image/gif"), (b"not an image", "image/jpeg"), (b"x" * (2 * 1024 * 1024 + 1), "image/png")],
)
def test_unusable_files_are_refused(client: TestClient, members: list[uuid.UUID], body: bytes, kind: str) -> None:
    assert upload(client, members[0], body, kind).status_code == 422


def test_a_refused_picture_is_never_stored(client: TestClient, members: list[uuid.UUID], checker: Checker) -> None:
    checker.allow = False
    assert upload(client, members[0], jpeg()).status_code == 422
    assert "avatar" not in client.get(f"{API_PREFIX}/me", headers=bearer(members[0])).json()


def test_without_a_check_no_picture_is_accepted(members: list[uuid.UUID]) -> None:
    app = create_app(Settings(environment="test", database_url=API_DB_URL))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        assert upload(client, members[0], jpeg()).status_code == 503


def test_the_google_picture_needs_a_google_sign_in(client: TestClient, members: list[uuid.UUID]) -> None:
    url = f"{API_PREFIX}/me/avatar/google"
    assert client.post(url, json={}, headers=bearer(members[0])).status_code == 409
    # A picture in user_metadata is not enough: the sign-in itself must be Google's.
    forged = bearer(members[0], user_metadata={"avatar_url": GOOGLE}, app_metadata={"provider": "email"})
    assert client.post(url, json={}, headers=forged).status_code == 409
    google = bearer(members[0], user_metadata={"avatar_url": GOOGLE}, app_metadata={"provider": "google"})
    used = client.post(url, json={}, headers=google)
    assert used.status_code == 200
    assert client.get(f"{API_PREFIX}/avatars/{used.json()['avatar']}.webp").status_code == 200


def test_forum_posts_show_the_picture_only_when_signed(client: TestClient, members: list[uuid.UUID]) -> None:
    key = upload(client, members[0], jpeg()).json()["avatar"]
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        signed, anonymous = uuid.uuid4(), uuid.uuid4()
        for pid, anon in ((signed, False), (anonymous, True)):
            conn.execute(
                "insert into app.forum_posts (id, author_id, title, body, anonymous, display_name, status)"
                " values (%s, %s, 'Title', 'Body', %s, %s, 'published')",
                (pid, members[0], anon, None if anon else "Member 0"),
            )
        # New authors' first posts wait for moderation; publish them as the maintainer would.
        conn.execute("update app.forum_posts set status = 'published' where id = any(%s)", ([signed, anonymous],))
        try:
            rows = dict(
                conn.execute(
                    "select id, avatar_key from app.visible_forum_posts where id = any(%s)", ([signed, anonymous],)
                ).fetchall()
            )
        finally:
            conn.execute("delete from app.forum_posts where id = any(%s)", ([signed, anonymous],))
    assert str(rows[signed]) == key and rows[anonymous] is None


def test_deleting_the_account_deletes_the_picture(client: TestClient, members: list[uuid.UUID]) -> None:
    key = upload(client, members[1], jpeg()).json()["avatar"]
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("delete from app.accounts where id = %s", (members[1],))
        assert conn.execute("select count(*) from app.avatars where key = %s", (key,)).fetchone() == (0,)


def test_marking_the_account_deleted_removes_the_picture_at_once(client: TestClient, members: list[uuid.UUID]) -> None:
    key = upload(client, members[1], jpeg()).json()["avatar"]
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("update app.accounts set deleted_at = now() where id = %s", (members[1],))
        assert conn.execute("select count(*) from app.avatars where key = %s", (key,)).fetchone() == (0,)
    assert client.get(f"{API_PREFIX}/avatars/{key}.webp").status_code == 404


def test_a_huge_canvas_is_refused_before_it_is_decoded(client: TestClient, members: list[uuid.UUID]) -> None:
    # A tiny PNG claiming 6000 x 6000 pixels: the header alone is enough to refuse it.
    image = Image.new("1", (6000, 6000))
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    assert len(out.getvalue()) < 2 * 1024 * 1024
    assert upload(client, members[0], out.getvalue(), "image/png").status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        "http://lh3.googleusercontent.com/a/photo",
        "https://evil.example/a.jpg",
        "https://lh3.googleusercontent.com.evil.example/a",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://lh3.googleusercontent.com:8443/a",
    ],
)
def test_only_googles_picture_host_is_fetched(url: str) -> None:
    from guthub_api.avatars import google_picture

    with pytest.raises(ValueError):
        google_picture(url)
