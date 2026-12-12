"""Self-counted page views (ADR-0053, ADR-0055, ADR-0056) against the real database, connected as guthub_api like the deployed API.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import json
import os
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg import errors

from guthub_api import maintenance
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
BROWSER = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"}
TABLES = ("app.page_views", "app.page_view_salts", "app.page_view_daily_drops")


def sql(statement: str, params: Any = None, url: str | None = None) -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(url or DB_URL, autocommit=True) as conn:
        cur = conn.execute(statement, params)  # pyright: ignore[reportArgumentType]
        return cur.fetchall() if cur.description else []


@pytest.fixture(autouse=True)
def empty_tables() -> Iterator[None]:
    for table in TABLES:
        sql(f"delete from {table}")
    yield
    for table in TABLES:
        sql(f"delete from {table}")


def make_client(**settings: Any) -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL, **settings))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from make_client()


def views() -> list[tuple[Any, ...]]:
    return sql("select path, visitor from app.page_views order by id")


def drops() -> list[tuple[Any, ...]]:
    return sql("select site_cap_dropped, visitor_cap_dropped, first_site_cap_at from app.page_view_daily_drops")


def view(client: TestClient, path: str, address: str = "203.0.113.7", **headers: str) -> int:
    response = client.post(
        f"{API_PREFIX}/page-views",
        json={"path": path},
        headers={**BROWSER, "X-Forwarded-For": address, **headers},
    )
    if response.status_code == 204:
        assert response.headers["Cache-Control"] == "no-store"
    return response.status_code


def test_a_view_is_stored_with_a_hash_and_no_address(client: TestClient) -> None:
    assert view(client, "/updates/") == 204
    assert view(client, "/topics/") == 204
    assert view(client, "/topics/", address="198.51.100.2") == 204
    rows = views()
    assert [path for path, _ in rows] == ["/updates/", "/topics/", "/topics/"]
    assert rows[0][1] == rows[1][1] != rows[2][1]  # same reader, then another one
    stored = sql("select row_to_json(v)::text from app.page_views v")
    assert not any("203.0.113.7" in text or "iPhone" in text for (text,) in stored)


def test_uncounted_pages_and_crawlers_are_dropped_quietly(client: TestClient) -> None:
    assert view(client, "/admin/feedback/") == 204
    assert view(client, "/account/") == 204
    assert view(client, "/wp-login.php") == 204
    assert view(client, "/papers/KEYNOTE-177/") == 204
    assert view(client, "/papers/" + "a" * 192) == 204  # 201 characters once the slash is added
    assert view(client, "/", **{"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"}) == 204
    assert views() == []
    assert drops() == []  # not counted at all, so not a dropped view either


@pytest.mark.parametrize("path", ["/some-future-page/", "/wp-login.php/"])
def test_a_well_formed_path_outside_the_public_pages_is_a_204_and_not_stored(client: TestClient, path: str) -> None:
    """Only PUBLIC_PAGES decides this: the path passes the format check and is under no NOT_COUNTED prefix."""
    assert view(client, path) == 204
    assert views() == []
    assert drops() == []


def test_a_path_without_its_trailing_slash_is_stored_with_it(client: TestClient) -> None:
    assert view(client, "/papers/keynote-177") == 204
    assert [path for path, _ in views()] == ["/papers/keynote-177/"]


def test_viewed_at_is_stored_to_the_hour(client: TestClient) -> None:
    assert view(client, "/") == 204
    sql("insert into app.page_views (path, visitor) values ('/', %s)", ("a" * 32,))  # the column default
    stored = sql("select viewed_at from app.page_views")
    assert len(stored) == 2
    assert all((at.minute, at.second, at.microsecond) == (0, 0, 0) for (at,) in stored)
    with pytest.raises(errors.CheckViolation):
        sql("insert into app.page_views (viewed_at, path, visitor) values (now(), '/', %s)", ("a" * 32,))


@pytest.mark.parametrize("body", [{"path": "/x/?q=1"}, {"path": "x"}, {"path": "/", "referrer": "y"}, {}])
def test_invalid_views_are_rejected(client: TestClient, body: dict[str, Any]) -> None:
    assert client.post(f"{API_PREFIX}/page-views", json=body, headers=BROWSER).status_code == 422
    assert views() == []


def sources() -> list[tuple[Any, ...]]:
    return sql("select path, source from app.page_views order by id")


def test_a_landing_view_keeps_a_known_source(client: TestClient) -> None:
    for source in ("line", "line-reply"):
        body = {"path": "/news/x/", "source": source}
        assert client.post(f"{API_PREFIX}/page-views", json=body, headers=BROWSER).status_code == 204
    assert view(client, "/updates/") == 204
    assert sources() == [("/news/x/", "line"), ("/news/x/", "line-reply"), ("/updates/", None)]


def test_an_unknown_source_still_counts_the_view_without_it(client: TestClient) -> None:
    body = {"path": "/updates/", "source": "newsletter"}
    assert client.post(f"{API_PREFIX}/page-views", json=body, headers=BROWSER).status_code == 204
    assert sources() == [("/updates/", None)]


@pytest.mark.parametrize("source", ["LINE", "line?x=1", "https://line.me/", "-line", "", "a" * 21])
def test_a_malformed_source_is_a_422_and_never_stored(client: TestClient, source: str) -> None:
    body = {"path": "/updates/", "source": source}
    assert client.post(f"{API_PREFIX}/page-views", json=body, headers=BROWSER).status_code == 422
    assert views() == []


@pytest.mark.parametrize("source", ["LINE", "https://line.me/", "a" * 21])
def test_the_database_refuses_a_malformed_source(source: str) -> None:
    with pytest.raises(errors.CheckViolation):
        sql("insert into app.page_views (path, visitor, source) values ('/', %s, %s)", ("a" * 32, source))


@pytest.mark.parametrize("character", ["\x00", "\n", "\t", "\x7f"])
def test_control_characters_are_a_422_and_never_stored(client: TestClient, character: str) -> None:
    assert view(client, f"/papers/a{character}b/") == 422
    assert view(client, f"/{character}") == 422
    assert views() == []


@pytest.mark.parametrize("character", ["\x01", "\x7f", "\x80", "\x85", "\x9f"])
def test_the_database_refuses_control_characters_in_a_path(character: str) -> None:
    with pytest.raises(errors.CheckViolation):
        sql("insert into app.page_views (path, visitor) values (%s, %s)", (f"/a{character}b/", "a" * 32))


def test_one_client_is_limited_per_minute() -> None:
    for client in make_client(page_views_per_minute=2):
        assert [view(client, f"/papers/p{i}/") for i in range(3)] == [204, 204, 429]
        assert len(views()) == 2


def test_views_past_the_daily_limit_are_dropped_and_counted() -> None:
    for client in make_client(page_view_daily_limit=2):
        assert [view(client, "/", address=f"203.0.113.{i}") for i in range(4)] == [204, 204, 204, 204]
        assert len(views()) == 2
        [(site, visitor, first_at)] = drops()
        assert (site, visitor) == (2, 0)
        assert (first_at.minute, first_at.second, first_at.microsecond) == (0, 0, 0)


def test_one_visitor_is_limited_per_day() -> None:
    for client in make_client(page_view_visitor_daily_limit=2):
        assert [view(client, f"/papers/p{i}/") for i in range(3)] == [204, 204, 204]
        assert view(client, "/", address="198.51.100.2") == 204  # another reader still counts
        assert len(views()) == 3
        assert drops() == [(0, 1, None)]


def test_earlier_days_salts_are_deleted(client: TestClient) -> None:
    sql("insert into app.page_view_salts (day, salt) values (%s, %s)", (date(2026, 1, 1), bytes(32)))
    assert view(client, "/") == 204
    days = [day for (day,) in sql("select day from app.page_view_salts")]
    assert len(days) == 1 and days[0] > date(2026, 1, 1)


# --- concurrent requests, as from several API instances -----------------------------------------------------------


def concurrently(count: int, send: Callable[[TestClient, int], int], **settings: Any) -> list[int]:
    """Sends count views at once, each from its own app (its own connection pool), like separate instances."""
    ready = threading.Barrier(count)

    def one(i: int) -> int:
        for client in make_client(**settings):
            ready.wait()
            return send(client, i)
        raise AssertionError("no client")

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(one, range(count)))


def test_the_daily_limit_holds_under_concurrent_views() -> None:
    sent = concurrently(12, lambda client, i: view(client, "/", address=f"203.0.113.{i}"), page_view_daily_limit=5)
    assert sent == [204] * 12
    assert len(views()) == 5
    assert [(site, visitor) for site, visitor, _ in drops()] == [(7, 0)]


def test_the_visitor_limit_holds_under_concurrent_views() -> None:
    sent = concurrently(12, lambda client, i: view(client, f"/papers/p{i}/"), page_view_visitor_daily_limit=5)
    assert sent == [204] * 12
    assert len(views()) == 5
    assert drops() == [(0, 7, None)]


def test_concurrent_first_views_of_a_day_share_one_salt() -> None:
    sent = concurrently(12, lambda client, i: view(client, f"/papers/p{i}/"))
    assert sent == [204] * 12
    assert len(sql("select day from app.page_view_salts")) == 1
    assert len({visitor for _, visitor in views()}) == 1
    assert len(views()) == 12


# --- the daily purge (13 months, salts) ---------------------------------------------------------------------------


def seed_purge_boundaries() -> None:
    """Rows on both sides of each purge boundary, relative to today in Taiwan as the database sees it."""
    sql(
        "with d as (select (now() at time zone 'Asia/Taipei')::date as today,"
        " ((now() at time zone 'Asia/Taipei')::date - interval '13 months')::date as kept_from)"
        " insert into app.page_views (day, path, visitor)"
        " select day, '/', repeat('a', 32) from d, lateral (values (kept_from - 1), (kept_from), (today)) v(day)"
    )
    sql(
        "with d as (select (now() at time zone 'Asia/Taipei')::date as today)"
        " insert into app.page_view_salts (day, salt)"
        " select day, decode(repeat('00', 32), 'hex') from d, lateral (values (today - 400), (today - 1), (today)) v(day)"
    )
    sql(
        "with d as (select ((now() at time zone 'Asia/Taipei')::date - interval '13 months')::date as kept_from)"
        " insert into app.page_view_daily_drops (day, visitor_cap_dropped)"
        " select day, 1 from d, lateral (values (kept_from - 1), (kept_from)) v(day)"
    )


def test_the_purge_keeps_13_months_of_views_and_only_todays_salt() -> None:
    seed_purge_boundaries()
    assert sql("select salts, views, drops from app.purge_page_views()", url=API_DB_URL) == [(2, 1, 1)]
    kept_from = sql("select ((now() at time zone 'Asia/Taipei')::date - interval '13 months')::date")[0][0]
    today = sql("select (now() at time zone 'Asia/Taipei')::date")[0][0]
    assert sorted(day for (day,) in sql("select day from app.page_views")) == [kept_from, today]
    assert [day for (day,) in sql("select day from app.page_view_salts")] == [today]
    assert [day for (day,) in sql("select day from app.page_view_daily_drops")] == [kept_from]


def test_the_daily_job_runs_the_page_view_purge(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    seed_purge_boundaries()
    monkeypatch.setenv("GUTHUB_DATABASE_URL", API_DB_URL)
    assert maintenance.main(["purge-deleted-authors"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["deletedPageViewSalts"] == 2
    assert printed["deletedPageViews"] == 1
    assert printed["deletedPageViewDrops"] == 1


@pytest.mark.parametrize("table", ["app.page_views", "app.page_view_daily_drops"])
def test_guthub_api_cannot_delete_page_views_itself(table: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        sql(f"delete from {table}", url=API_DB_URL)
