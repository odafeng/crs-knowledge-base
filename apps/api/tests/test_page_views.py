"""Self-counted page views (ADR-0053, ADR-0055): the rules that need no database."""

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from guthub_api.db import get_conn
from guthub_api.line import PUSH_SOURCE, REPLY_SOURCE
from guthub_api.main import API_PREFIX, create_app
from guthub_api.page_views import (
    NOT_COUNTED,
    PUBLIC_PAGES,
    SOURCE_PATTERN,
    SOURCES,
    PageView,
    counted,
    kept_source,
    no_control_characters,
    visitor_hash,
)
from guthub_api.settings import Settings

APP_DIR = Path(__file__).resolve().parents[3] / "apps/web/src/app"
HARDENING = Path(__file__).resolve().parents[3] / "supabase/migrations/20261212010000_page_views_hardening.sql"
SOURCE_MIGRATION = Path(__file__).resolve().parents[3] / "supabase/migrations/20261212030000_page_view_source.sql"
CONTROL_CHARACTERS = ["\x00", "\n", "\t", "\x1f", "\x7f", "\x80", "\x85", "\x9f"]


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/updates/",
        "/papers/keynote-177/",
        "/news/events/azur1-dostarlimab/",
        "/forum/0b7e7f4e-3c1a-4d0e-9a52-7d1f0c2b6a11/",
        "/specialties/colorectal-oncology/",
    ],
)
def test_public_pages_are_counted_as_they_are(path: str) -> None:
    assert counted(path) == path


@pytest.mark.parametrize("path", ["/updates", "/papers/keynote-177", "/tumor-board/msi-h"])
def test_a_page_without_its_trailing_slash_is_counted_with_it(path: str) -> None:
    assert counted(path) == f"{path}/"


@pytest.mark.parametrize("path", ["/auth/callback/", "/unsubscribe/", "/account", "/account/", "/admin/feedback/"])
def test_pages_that_handle_tokens_or_private_data_are_not(path: str) -> None:
    assert counted(path) is None


@pytest.mark.parametrize(
    "path",
    [
        "/authors/",
        "/accounts-help",
        "/wp-login.php",
        "/papers/",
        "/papers/KEYNOTE-177/",
        "/papers/keynote-177/extra/",
        "/papers/-x/",
        "/news/events/x/y/",
        "/updates//",
        "/api/health/",
        "/feed/papers.xml",
        "/topics/%E5%A4%A7%E8%85%B8/",
        "/papers/" + "a" * 192,  # 200 characters, so 201 with the slash: longer than the column allows
    ],
)
def test_paths_outside_the_public_pages_are_not_counted(path: str) -> None:
    assert counted(path) is None


def app_pages() -> set[str]:
    pages = set()
    for page in APP_DIR.rglob("page.tsx"):
        parts = page.parent.relative_to(APP_DIR).parts
        # A catch-all, an optional segment or a route group would need a rule of its own here and in PUBLIC_PAGES.
        assert not any(part.startswith(("[...", "[[", "(", "@")) for part in parts), page
        pages.add("/" + "".join(f"{part}/" for part in parts))
    return pages


def test_public_pages_match_the_web_app() -> None:
    pages = app_pages()
    private = {page for page in pages if page.startswith(NOT_COUNTED)}
    assert private  # the scan found the app directory
    assert set(PUBLIC_PAGES) == pages - private


def test_every_page_of_the_web_app_is_counted_or_left_out_on_purpose() -> None:
    for page in app_pages():
        sample = re.sub(r"\[\w+\]", "sample-1", page)
        assert (counted(sample) == sample) is (not page.startswith(NOT_COUNTED)), page


@pytest.mark.parametrize(
    "path", ["", "updates/", "/updates/?q=ctDNA", "/a#b", "/with space/", "https://guthub.tw/", "/" + "x" * 200]
)
def test_only_a_bare_path_is_accepted(path: str) -> None:
    with pytest.raises(ValidationError):
        PageView(path=path)


@pytest.mark.parametrize("character", CONTROL_CHARACTERS)
def test_control_characters_are_rejected(character: str) -> None:
    with pytest.raises(ValidationError):
        PageView(path=f"/updates/{character}")


@pytest.mark.parametrize("character", CONTROL_CHARACTERS)
def test_the_control_check_itself_covers_c0_del_and_c1(character: str) -> None:
    # Apart from the pattern, which already refuses some of these as whitespace (\t, \n, \x85).
    with pytest.raises(ValueError):
        no_control_characters(f"/updates/{character}")


@pytest.mark.parametrize("character", ["\xa0", " "])
def test_unicode_spaces_are_not_control_characters_but_the_pattern_still_refuses_them(character: str) -> None:
    assert no_control_characters(f"/a{character}b/") == f"/a{character}b/"
    with pytest.raises(ValidationError):
        PageView(path=f"/a{character}b/")


def test_the_default_visitor_limit_is_300() -> None:
    # ADR-0055: a hospital's shared address is the bigger risk; review visitor_cap_dropped two weeks after launch.
    assert Settings.model_fields["page_view_visitor_daily_limit"].default == 300


@pytest.mark.parametrize("character", CONTROL_CHARACTERS)
def test_a_view_with_control_characters_is_a_422_before_the_database(character: str) -> None:
    app = create_app(Settings(environment="test"))
    app.dependency_overrides[get_conn] = lambda: None  # reaching the database would fail on None, as a 500
    with TestClient(app) as client:
        response = client.post(
            f"{API_PREFIX}/page-views", json={"path": f"/papers/a{character}b/"}, headers={"User-Agent": "Mozilla/5.0"}
        )
    assert response.status_code == 422


def test_extra_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        PageView.model_validate({"path": "/", "referrer": "https://facebook.com/"})


def test_the_visitor_hash_changes_with_the_salt_and_reveals_neither_input() -> None:
    salt = bytes(32)
    first = visitor_hash(salt, "203.0.113.7", "Mozilla/5.0")
    assert len(first) == 32 and int(first, 16) >= 0
    assert first == visitor_hash(salt, "203.0.113.7", "Mozilla/5.0")
    assert first != visitor_hash(bytes([1]) * 32, "203.0.113.7", "Mozilla/5.0")
    assert first != visitor_hash(salt, "203.0.113.8", "Mozilla/5.0")
    assert first != visitor_hash(salt, "203.0.113.7", "Mozilla/5.1")
    assert "203" not in first


def test_the_hardening_migration_sets_a_local_lock_timeout_before_locking_inside_the_do_block() -> None:
    # ADR-0055: the CLI runs each file as one transaction, so set local bounds the lock wait, and the lock stays in a
    # do block. Comments are stripped first, since they mention the lock, the do block and the timeout.
    statements = re.sub(r"--[^\n]*", "", HARDENING.read_text())
    bound = re.search(r"^set local lock_timeout = '10s';$", statements, re.MULTILINE)
    lock = re.search(r"\block table app\.page_views in access exclusive mode;", statements)
    assert bound and lock and bound.start() < lock.start()
    do_blocks = [m.span(1) for m in re.finditer(r"\bdo \$\$(.*?)\$\$", statements, re.DOTALL)]
    assert any(start <= lock.start() and lock.end() <= end for start, end in do_blocks)


def bounds_the_alter_with_a_local_lock_timeout(sql: str) -> bool:
    # Comments, -- and /* */ alike, are stripped first: they mention the timeout, and a timeout in a comment is none.
    # One pass, so whichever comment starts first wins ("-- /*" is a line comment, "/* -- */" a block comment).
    statements = re.sub(r"--[^\n]*|/\*.*?\*/", "", sql, flags=re.DOTALL)
    bound = re.search(r"^set local lock_timeout = '10s';$", statements, re.MULTILINE)
    alter = re.search(r"\balter table app\.page_views\b", statements)
    if not (bound and alter and bound.start() < alter.start()):
        return False
    # Nothing after the bound may change it again: set ... = 0, set local ... = '0', reset, set_config(...).
    return "lock_timeout" not in statements[bound.end() :]


def test_the_source_migration_sets_a_local_lock_timeout_before_altering_the_table() -> None:
    # The alter takes an access exclusive lock on app.page_views; the CLI runs each file as one transaction, so set
    # local bounds the wait (ADR-0055).
    sql = SOURCE_MIGRATION.read_text()
    assert bounds_the_alter_with_a_local_lock_timeout(sql)
    bound = "set local lock_timeout = '10s';\n"
    alter = "alter table app.page_views\n  add column source text;\n"
    assert bounds_the_alter_with_a_local_lock_timeout(bound + alter)
    assert bounds_the_alter_with_a_local_lock_timeout(bound + "/* lock_timeout -- */\n" + alter + "-- lock_timeout\n")
    for variant in [
        sql.replace(bound, ""),  # no timeout
        alter + bound,  # the timeout after the alter
        sql.replace(bound, "") + bound,
        sql.replace(bound, "-- " + bound),  # only in a line comment
        sql.replace(bound, "/* " + bound + "*/\n"),  # only in a block comment
        sql.replace(bound, "/*\n" + bound + "*/\n"),  # only in a block comment over several lines
        sql.replace(bound, "set lock_timeout = '10s';\n"),  # not local
        sql.replace(bound, bound + "set local lock_timeout = '0';\n"),  # undone before the alter
        sql.replace(bound, bound + "set lock_timeout = 0;\n"),
        sql.replace(bound, bound + "reset lock_timeout;\n"),
        sql.replace(bound, bound + "select set_config('lock_timeout', '0', true);\n"),
        sql + "set local lock_timeout = '0';\n",  # undone after the alter
        sql.replace("alter table app.page_views", "alter table app.page_view"),  # another table
        sql.replace("alter table app.page_views", "alter table app.page_views_archive"),
        sql.replace("alter table app.page_views", "alter table app.comments"),
    ]:
        assert not bounds_the_alter_with_a_local_lock_timeout(variant), variant


def test_only_known_sources_are_kept() -> None:
    assert kept_source("line") == "line"
    assert kept_source("line-reply") == "line-reply"
    assert kept_source("newsletter") is None
    assert kept_source(None) is None


def test_line_links_use_labels_the_api_keeps() -> None:
    assert {PUSH_SOURCE, REPLY_SOURCE} <= set(SOURCES)
    assert all(re.fullmatch(SOURCE_PATTERN, source) for source in SOURCES)


@pytest.mark.parametrize("source", ["LINE", "line?x=1", "-line", "", "a" * 21])
def test_a_malformed_source_is_refused(source: str) -> None:
    with pytest.raises(ValidationError):
        PageView(path="/", source=source)


def test_the_source_check_in_the_migration_matches_the_api() -> None:
    assert f"source ~ '{SOURCE_PATTERN}'" in SOURCE_MIGRATION.read_text()
