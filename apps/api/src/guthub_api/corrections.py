"""The public corrections log (Q2 #397, ADR-0045).

Anyone can list corrections; only admins write them, behind the same require_admin gate as the feedback admin
endpoints. Public reads go through app.corrections_public, which carries no feedback link, author or deletion
fields. A summary is public text, so it passes the patient-identifier screen (phi_filter) before anything is stored.

A correction names its target by (target_kind, target_id). The target must exist in the content tables, withdrawn
or unpublished rows included, so a withdrawal can be recorded for an item that is already down; its path is looked
up from the database, never taken from the request. Deleting sets deleted_at and deleted_by and keeps the row.

After a write the site is asked to revalidate the target page and /corrections/ (revalidate.py). That runs after
the answer is sent and never fails the write.
"""

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Request, Response
from psycopg import errors
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from guthub_api.accounts import require_admin
from guthub_api.auth import User
from guthub_api.comments import PRIVATE
from guthub_api.content import CorrectionTarget, Cursor, Limit, _offset, _page, correction
from guthub_api.db import Conn, get_conn
from guthub_api.phi_filter import reject_if_phi
from guthub_api.revalidate import revalidate_site
from guthub_api.settings import Settings

router = APIRouter()

type Db = Annotated[Conn, Depends(get_conn)]
type Admin = Annotated[User, Depends(require_admin)]
type CorrectionId = Annotated[UUID, Path()]
type CorrectionKind = Literal["corrected", "withdrawn"]

CORRECTIONS_PATH = "/corrections/"


def _one_line(value: str) -> str:
    # One sentence shown on a public page: no line breaks, tabs or other control characters.
    if any(ch < " " or ch == "\x7f" for ch in value):
        raise ValueError("must not contain control characters")
    return value


class NewCorrection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_kind: CorrectionTarget = Field(alias="targetKind")
    target_id: Annotated[str, StringConstraints(min_length=1, max_length=200)] = Field(alias="targetId")
    kind: CorrectionKind
    summary: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=280), AfterValidator(_one_line)
    ]
    feedback_id: UUID | None = Field(default=None, alias="feedbackId")


def _admin_item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        **correction(row),
        "feedbackId": str(row["feedback_id"]) if row["feedback_id"] else None,
        "createdAt": row["created_at"].isoformat(),
    }


def _target_path(db: Conn, kind: str, target_id: str) -> str | None:
    row = db.execute("select app.correction_target_path(%s, %s) as path", (kind, target_id)).fetchone()
    return row["path"] if row else None


def _refresh(settings: Settings, kind: str, path: str | None) -> None:
    """Revalidate the target page (by path, and by the tag its fetch carries) and the corrections list."""
    paths, tags = [CORRECTIONS_PATH], []
    if path:
        paths.insert(0, path)
        if kind in ("paper", "news"):  # the web tags paper fetches by slug and news fetches by id
            tags.append(f"{kind}:{path.rstrip('/').rsplit('/', 1)[-1]}")
    revalidate_site(settings.revalidate_url, settings.revalidate_secret, tags=tags, paths=paths)


@router.get("/corrections")
def list_corrections(db: Db, response: Response, limit: Limit = 20, cursor: Cursor = None) -> dict[str, Any]:
    offset = _offset(cursor)
    rows = db.execute(
        "select * from app.corrections_public order by corrected_on desc, id limit %s offset %s", (limit + 1, offset)
    ).fetchall()
    return _page(response, [correction(row) for row in rows], offset, limit)


@router.post("/admin/corrections", status_code=201)
def create_correction(
    body: NewCorrection, admin: Admin, db: Db, request: Request, response: Response, background: BackgroundTasks
) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    reject_if_phi(body.summary, where="corrections.create")
    path = _target_path(db, body.target_kind, body.target_id)
    if path is None:
        raise HTTPException(status_code=422, detail="Correction target not found")
    try:
        row = db.execute(
            "insert into app.corrections (target_kind, target_id, path, kind, summary, feedback_id, created_by)"
            " values (%s, %s, %s, %s, %s, %s, %s)"
            " returning id, target_kind, target_id, path, kind, summary, corrected_on, feedback_id, created_at",
            (body.target_kind, body.target_id, path, body.kind, body.summary, body.feedback_id, admin.id),
        ).fetchone()
    except errors.ForeignKeyViolation as exc:
        raise HTTPException(status_code=422, detail="Feedback not found") from exc
    assert row is not None
    background.add_task(_refresh, request.app.state.settings, body.target_kind, path)
    return _admin_item(row)


@router.delete("/admin/corrections/{correction_id}", status_code=204)
def delete_correction(
    correction_id: CorrectionId, admin: Admin, db: Db, request: Request, response: Response, background: BackgroundTasks
) -> None:
    response.headers.update(PRIVATE)
    row = db.execute(
        "update app.corrections set deleted_at = now(), deleted_by = %s where id = %s and deleted_at is null"
        " returning target_kind, target_id",
        (admin.id, correction_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Correction not found")
    path = _target_path(db, row["target_kind"], row["target_id"])
    background.add_task(_refresh, request.app.state.settings, row["target_kind"], path)
