"""Display titles for the home page headline (ADR-0051).

The rule check and generation need nothing: the model is a stub that returns a fixed candidate, so every run is the
same and nothing goes over the network. The storage tests need Supabase local (GUTHUB_TEST_DATABASE_URL) and run in a
rolled-back transaction.
"""

import os
from datetime import date
from typing import Any

import pytest

import display_title
from display_title import MAX_CHARS, RECOMMENDATION_PHRASES, generate, paper_text, problems

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")

# The headline of 2026-12-08, as the live API returned it (full-width parentheses) and with half-width ones.
RAW_TITLE = (
    "First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024"
    "（Oncol Res 2026）"
)
RAW_TITLE_HALF = RAW_TITLE.replace("（", " (").replace("）", ")")
CONCLUSION = (
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高；"
    "僅肝轉移者轉化手術率 50.0% vs bevacizumab 19.4%，但 PFS、OS 三組相近"
)
GOOD = "RAS 野生型肝轉移：panitumumab 轉化手術率最高"
PAPER: dict[str, Any] = {
    "id": "chiang-liver-limited",
    "doi": None,
    "regimen": RAW_TITLE.split("（")[0],
    "studyType": "Retrospective",
    "n": None,
    "endpoint": None,
    "result": None,
    "bottomLine": CONCLUSION,
    "journal": "Oncol Res",
    "year": 2026,
    "summary": None,
}


def stub(candidate: str, calls: list[str] | None = None) -> display_title.Caller:
    def call(prompt: str) -> str:
        if calls is not None:
            calls.append(prompt)
        return candidate

    return call


def acceptance(title: str, journal: str = "Oncol Res") -> None:
    """The headline acceptance: Chinese, at most 30 characters, no n=, no year, no journal."""
    assert display_title._CJK.search(title)
    assert len(title) <= MAX_CHARS
    assert "n=" not in title.lower() and "n＝" not in title.lower()
    assert not display_title._YEAR.search(title)
    assert journal.lower() not in title.lower()


# --- today's headline -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [RAW_TITLE, RAW_TITLE_HALF])
def test_todays_headline_gets_the_good_title_and_the_raw_title_is_refused(raw: str) -> None:
    paper = {**PAPER, "regimen": raw.split("（")[0].split(" (Oncol")[0]}
    item, sources = paper_text(paper)
    calls: list[str] = []

    title, found = generate(stub(GOOD, calls), item, sources, paper["journal"])
    assert (title, found) == (GOOD, [])
    acceptance(GOOD)
    assert len(GOOD) == 30
    # The model was given the entry, never the journal or the year as such.
    assert "Oncol Res" not in calls[0] and "year:" not in calls[0]

    title, found = generate(stub(raw), item, sources, paper["journal"])
    assert title is None
    assert "no Chinese characters" in found and "contains n=" in found and "contains a year" in found
    assert "contains the journal Oncol Res" in found
    assert any(f.startswith(f"{len(raw)} characters") for f in found)


def test_the_backfilled_title_in_the_migration_passes_the_check() -> None:
    from pathlib import Path

    sql = (Path(__file__).resolve().parent.parent / "supabase/migrations/20261208080000_display_title.sql").read_text()
    assert f"set display_title = '{GOOD}'" in sql
    assert problems(GOOD, paper_text(PAPER)[1], "Oncol Res") == []


def test_an_altered_number_is_refused() -> None:
    _, sources = paper_text(PAPER)
    title, found = generate(stub("panitumumab 轉化手術率 43.2% 最高"), "", sources, "Oncol Res")
    assert title is None and found == ["numbers not in the source: 43.2"]
    # The number as written in the source is fine.
    assert problems("panitumumab 轉化手術率 34.2% 最高", sources, "Oncol Res") == []


def test_recommendation_wording_needs_the_same_phrase_in_the_source() -> None:
    candidate = "RAS 野生型 mCRC：panitumumab 為最佳一線標靶"  # 32 characters, so the length rule refuses it too
    _, sources = paper_text(PAPER)
    title, found = generate(stub(candidate), "", sources, "Oncol Res")
    assert title is None and "recommendation wording not in the source: 最佳" in found
    short = "RAS 野生型：panitumumab 為最佳一線標靶"
    assert problems(short, sources, "Oncol Res") == ["recommendation wording not in the source: 最佳"]
    with_phrase = sources + "\n作者認為 panitumumab 是最佳一線標靶"
    assert problems(short, with_phrase, "Oncol Res") == []
    assert problems(candidate, with_phrase, "Oncol Res") == ["32 characters, more than 30"]
    assert {"最佳", "建議使用", "首選", "優於所有", "必用", "recommended", "best"} <= set(RECOMMENDATION_PHRASES)
    assert problems("RAS 野生型：Best 一線標靶", sources) == ["recommendation wording not in the source: best"]


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("肝" * 31, "31 characters, more than 30"),
        ("", "empty"),
        ("   ", "empty"),
        ("RAS wild-type liver metastases", "no Chinese characters"),
        ("panitumumab 組（N＝76）轉化手術率最高", "contains n="),
        ("panitumumab 組 n = 76 轉化手術率最高", "contains n="),
        ("2016 年起 panitumumab 轉化手術率最高", "contains a year"),
        ("１９９９ 年 panitumumab 轉化手術率最高", "contains a year"),
        ("回溯 2016-2024：panitumumab 轉化手術率最高", "contains a year"),
        ("ONCOL. RES. 研究：panitumumab 轉化手術率最高", "contains the journal Oncol Res"),
    ],
)
def test_each_rule_refuses_on_its_own(title: str, message: str) -> None:
    sources = "76 2016 2024 1999 " + CONCLUSION
    assert message in problems(title, sources, "Oncol Res")


def test_thirty_characters_is_the_limit() -> None:
    assert problems("肝" * 30, "") == []
    assert len(GOOD) == 30 and problems(GOOD + "。", paper_text(PAPER)[1]) == ["31 characters, more than 30"]


def test_a_failed_call_stores_nothing() -> None:
    def broken(prompt: str) -> str:
        raise TimeoutError("api down")

    assert generate(broken, "item", "sources") == (None, ["generation failed: TimeoutError"])


def test_numbers_an_abstract_spells_out_count() -> None:
    assert problems("二十八位 pMMR：8 位 irAE", "Twenty-eight patients; eight had irAEs") == []


# --- the Newsroom hook ------------------------------------------------------------------------------------------------


class FakeConn:
    def __init__(self, fail: bool = False) -> None:
        self.updates: list[tuple[Any, ...]] = []
        self.fail = fail

    def transaction(self) -> "FakeConn":
        return self

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def execute(self, query: str, params: tuple[Any, ...]) -> Any:
        if self.fail:
            raise RuntimeError("check constraint")
        self.updates.append((query, params))
        return type("Cur", (), {"rowcount": 1})()


EVENT_DRAFT = {
    "headline": "PERIQxA 試驗：膿瘍引流後使用抗生素未顯著降低瘻管",
    "what_happened": "多中心隨機雙盲試驗中，瘻管發生率為 12% 與 14%，差異未達統計顯著。",
    "why_it_matters": "肛門膿瘍引流後是否常規給抗生素，一直沒有定論。",
    "clinical_relevance": "目前資料不支持引流後常規給予 amoxicillin/clavulanic acid 預防瘻管。",
    "evidence_limitations": "僅為早期結果。",
    "claims": [{"evidence_quote": "anal fistula developed in 12% of patients"}],
}


def test_the_newsroom_hook_stores_a_passing_title_and_charges_its_cost() -> None:
    from newsroom.pipeline import DISPLAY_TITLE_TOOL, write_display_title

    seen: list[dict[str, Any]] = []

    def caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        seen.append(schema)
        return {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}, 0.002

    conn = FakeConn()
    assert write_display_title(conn, caller, "e1", EVENT_DRAFT, "source text") == (True, 0.002)
    assert seen == [DISPLAY_TITLE_TOOL]
    assert conn.updates[0][1] == ("肛門膿瘍引流後：抗生素未減少瘻管", "e1")


@pytest.mark.parametrize(
    "reply",
    [{"display_title": "瘻管發生率 21% 與 14%"}, {"display_title": "最佳抗生素：膿瘍引流後"}, {}, {"headline": "x"}],
)
def test_the_newsroom_hook_stores_nothing_when_the_check_fails(reply: dict[str, Any]) -> None:
    from newsroom.pipeline import write_display_title

    conn = FakeConn()
    assert write_display_title(conn, lambda p, s: (reply, 0.001), "e1", EVENT_DRAFT, "source") == (False, 0.001)
    assert conn.updates == []


def test_the_newsroom_hook_never_raises() -> None:
    from newsroom.pipeline import write_display_title

    def down(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        raise ConnectionError("api down")

    assert write_display_title(FakeConn(), down, "e1", EVENT_DRAFT, "") == (False, 0.0)
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    assert write_display_title(FakeConn(fail=True), lambda p, s: (ok, 0.0), "e1", EVENT_DRAFT, "") == (False, 0.0)


def test_paper_watch_hooks_do_nothing_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(display_title.DATABASE_ENV, raising=False)
    display_title.fill_new("paper", ["chiang-liver-limited"])  # returns without calling anything


# --- storage (Supabase local) -----------------------------------------------------------------------------------------


def _connect():
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    return psycopg.connect(DB_URL)


def _insert_paper(conn: Any, pid: str) -> None:
    topic = conn.execute("select key from app.topics order by key limit 1").fetchone()
    assert topic is not None
    conn.execute(
        "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
        " bottom_line, source, reviewed_at, detail_html)"
        " values (%s, %s, %s, 2026, 'Oncol Res', 'Retrospective', %s, 'ORR', 'ORR 69.7%%', %s, 'abstract', %s, '')",
        (pid, pid, topic[0], PAPER["regimen"], CONCLUSION, date(2026, 12, 8)),
    )


@needs_db
def test_fill_stores_a_checked_title_and_leaves_null_when_refused() -> None:
    ids = ["display-title-good", "display-title-raw"]
    with _connect() as conn, conn.transaction(force_rollback=True):
        for pid in ids:
            _insert_paper(conn, pid)

        assert display_title.fill(conn, "paper", stub(GOOD), only=ids[:1]) == {"written": ids[:1], "skipped": {}}
        refused = display_title.fill(conn, "paper", stub(RAW_TITLE), only=ids[1:])
        assert refused["written"] == [] and "contains n=" in refused["skipped"]["display-title-raw"]
        stored = conn.execute("select id, display_title from app.papers where id = any(%s) order by id", (ids,))
        assert stored.fetchall() == [("display-title-good", GOOD), ("display-title-raw", None)]

        # A stored title is never overwritten, and a filled row is not asked again.
        assert display_title.store(conn, "paper", "display-title-good", "另一個標題") is False
        assert display_title.fill(conn, "paper", stub(GOOD), only=ids[:1]) == {"written": [], "skipped": {}}
        # The public view exposes it as its last column.
        cols = conn.execute(
            "select column_name from information_schema.columns where table_schema = 'app'"
            " and table_name = 'public_papers' order by ordinal_position"
        ).fetchall()
        assert cols[-1] == ("display_title",)


@needs_db
def test_the_database_refuses_a_title_over_30_characters() -> None:
    import psycopg

    with _connect() as conn, conn.transaction(force_rollback=True):
        _insert_paper(conn, "display-title-long")
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("update app.papers set display_title = %s where id = 'display-title-long'", ("肝" * 31,))
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("update app.papers set display_title = '' where id = 'display-title-long'")
        for table in ("news", "news_events"):
            check = conn.execute(
                "select pg_get_constraintdef(c.oid) from pg_constraint c join pg_class t on t.oid = c.conrelid"
                " join pg_namespace n on n.oid = t.relnamespace"
                " where n.nspname = 'app' and t.relname = %s and pg_get_constraintdef(c.oid) like '%%display_title%%'",
                (table,),
            ).fetchone()
            assert check is not None and "30" in check[0]


@needs_db
def test_the_newsroom_run_titles_an_event_before_publishing_and_a_revision_clears_it() -> None:
    from newsroom.pipeline import run
    from newsroom.publisher import NewsroomFlags, apply_review_action

    from test_newsroom_pipeline import ITEMS, TODAY, _body, _caller, _draft, _fetcher

    factory, draft_calls = _caller(_draft())
    title_calls: list[str] = []

    def title_factory():
        def call(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
            title_calls.append(prompt)
            return {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}, 0.002

        return call

    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 7, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            title_caller=title_factory,
        )
        event = out["draft"]["events"][0]
        assert event["published"] is True and event["display_title"] is True
        # One draft and one title: the title is charged to the budget but is not counted as a draft.
        assert len(draft_calls) == 1 and len(title_calls) == 1
        assert out["draft"]["drafted"] == 1 and out["draft"]["estimated_cost_usd"] == pytest.approx(0.012)
        public = conn.execute("select display_title from app.public_news_events where id = %s", (event["id"],))
        assert public.fetchone() == ("肛門膿瘍引流後：抗生素未減少瘻管",)

        apply_review_action(
            conn,
            event_id=event["id"],
            action="revise",
            actor_label="test",
            reason="數字更正",
            idempotency_key=f"test-revise:{event['id']}",
        )
        cleared = conn.execute("select display_title from app.news_events where id = %s", (event["id"],))
        assert cleared.fetchone() == (None,)


@needs_db
def test_a_refused_title_leaves_the_published_event_with_null() -> None:
    from newsroom.pipeline import run
    from newsroom.publisher import NewsroomFlags

    from test_newsroom_pipeline import ITEMS, TODAY, _body, _caller, _draft, _fetcher

    factory, _ = _caller(_draft())

    def raw_factory():
        return lambda prompt, schema: ({"display_title": "PERIQxA (n=200), 2026: antibiotics"}, 0.0)

    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 7, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            title_caller=raw_factory,
        )
        event = out["draft"]["events"][0]
        assert event["published"] is True and event["display_title"] is False
        row = conn.execute("select headline, display_title from app.public_news_events where id = %s", (event["id"],))
        assert row.fetchone() == (_draft()["headline"], None)
