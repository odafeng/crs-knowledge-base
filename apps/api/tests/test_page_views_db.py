"""Self-counted page views (ADR-0053) against the real database, connected as guthub_api like the deployed API.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import os
from collections.abc import Iterator
from datetime import date
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from fastapi.testclient import TestClient

from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
BROWSER = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)"}


@pytest.fixture(autouse=True)
def empty_tables() -> Iterator[None]:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("delete from app.page_views")
        conn.execute("delete from app.page_view_salts")
        yield
        conn.execute("delete from app.page_views")
        conn.execute("delete from app.page_view_salts")


def make_client(**settings: Any) -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL, **settings))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from make_client()


def views() -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        return conn.execute("select path, visitor from app.page_views order by id").fetchall()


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
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        stored = conn.execute("select row_to_json(v)::text from app.page_views v").fetchall()
    assert not any("203.0.113.7" in text or "iPhone" in text for (text,) in stored)


def test_uncounted_pages_and_crawlers_are_dropped_quietly(client: TestClient) -> None:
    assert view(client, "/admin/feedback/") == 204
    assert view(client, "/account/") == 204
    assert view(client, "/", **{"User-Agent": "Mozilla/5.0 (compatible; Googlebot/2.1)"}) == 204
    assert views() == []


@pytest.mark.parametrize("body", [{"path": "/x/?q=1"}, {"path": "x"}, {"path": "/", "referrer": "y"}, {}])
def test_invalid_views_are_rejected(client: TestClient, body: dict[str, Any]) -> None:
    assert client.post(f"{API_PREFIX}/page-views", json=body, headers=BROWSER).status_code == 422
    assert views() == []


def test_one_client_is_limited_per_minute() -> None:
    for client in make_client(page_views_per_minute=2):
        assert [view(client, f"/p{i}/") for i in range(3)] == [204, 204, 429]
        assert len(views()) == 2


def test_views_past_the_daily_limit_are_dropped_without_an_error() -> None:
    for client in make_client(page_view_daily_limit=2):
        assert [view(client, "/", address=f"203.0.113.{i}") for i in range(3)] == [204, 204, 204]
        assert len(views()) == 2


def test_earlier_days_salts_are_deleted(client: TestClient) -> None:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("insert into app.page_view_salts (day, salt) values (%s, %s)", (date(2026, 1, 1), bytes(32)))
    assert view(client, "/") == 204
    with psycopg.connect(DB_URL) as conn:
        days = [row[0] for row in conn.execute("select day from app.page_view_salts").fetchall()]
    assert len(days) == 1 and days[0] > date(2026, 1, 1)
