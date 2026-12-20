"""A writer that is not postgres fails the run before its first publish, instead of holding every paper (#579).

Before, content_session raised PublishError for each paper, publish_or_hold held each one, and the run tracked them,
so every paper of a cutover window was held for good. Now require_writer_ready() runs once, right before the first
publish, and its WriterNotReadyError ends the run: nothing is published, held or tracked. No database is needed.
"""

from unittest.mock import MagicMock, patch

import psycopg
import pytest

import content_store
import main
from content_store import DATABASE_ENV, WriterNotReadyError, require_writer_ready
from test_publish import TODAY, _paper

URL = "postgresql://fakeuser:fakepass@fake-host.example:5432/fakedb"


def connection_with(writer: str | None) -> MagicMock:
    conn = MagicMock()
    conn.execute.return_value.fetchone.return_value = None if writer is None else (writer,)
    return conn


# --- require_writer_ready --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("writer", ["json", None, "postgres "])
def test_a_database_writer_that_is_not_postgres_fails(writer, monkeypatch):
    monkeypatch.setenv(DATABASE_ENV, URL)
    conn = connection_with(writer)
    monkeypatch.setattr(psycopg, "connect", MagicMock(return_value=conn))
    with pytest.raises(WriterNotReadyError, match="not 'postgres'") as info:
        require_writer_ready()
    conn.close.assert_called_once()
    for secret in ("fake-host.example", "fakeuser", "fakepass"):
        assert secret not in str(info.value)


def test_a_postgres_writer_passes_and_closes_its_connection(monkeypatch):
    monkeypatch.setenv(DATABASE_ENV, URL)
    conn = connection_with("postgres")
    monkeypatch.setattr(psycopg, "connect", MagicMock(return_value=conn))
    require_writer_ready()
    conn.close.assert_called_once()


def test_without_a_database_a_frozen_json_writer_fails(monkeypatch):
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    monkeypatch.setattr(content_store, "json_writer_active", lambda: False)
    with pytest.raises(WriterNotReadyError):
        require_writer_ready()


def test_without_a_database_an_active_json_writer_passes(monkeypatch):
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    monkeypatch.setattr(content_store, "json_writer_active", lambda: True)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("must not connect")))
    require_writer_ready()


def test_it_is_not_a_publish_error():
    from publish import PublishError

    assert not issubclass(WriterNotReadyError, PublishError)


# --- publish_or_hold ---------------------------------------------------------------------------------------------------


def gate_passing(n: int) -> dict:
    paper = _paper()
    paper["doi"] = f"10.9999/test-579-{n}"
    return paper


def test_the_run_fails_before_its_first_publish_and_holds_nothing(monkeypatch):
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    monkeypatch.setattr(content_store, "json_writer_active", lambda: False)
    session = MagicMock(side_effect=AssertionError("no publish may start"))
    with (
        patch("main.content_session", session),
        patch("main.evaluate_paper_gate", return_value=MagicMock(reasons=[])),
        pytest.raises(WriterNotReadyError),
    ):
        main.publish_or_hold([gate_passing(1), gate_passing(2)], TODAY, dry_run=False)
    session.assert_not_called()


def test_the_check_runs_once_and_then_every_paper_publishes(monkeypatch):
    checks = MagicMock()
    monkeypatch.setattr(main, "require_writer_ready", checks)
    session = MagicMock()
    session.return_value.__enter__.return_value = MagicMock(done=None, kb=None, kb_args={}, summary="ok")
    with (
        patch("main.content_session", session),
        patch("main.evaluate_paper_gate", return_value=MagicMock(reasons=[])),
        patch("main._refuse_if_published"),
        patch("main.publish_paper", return_value={"id": "x", "file": "f"}),
    ):
        published, held = main.publish_or_hold([gate_passing(1), gate_passing(2)], TODAY, dry_run=False)
    checks.assert_called_once()
    assert len(published) == 2 and held == []


def test_no_check_when_no_paper_reaches_a_publish(monkeypatch):
    """A dry run, an empty list or papers that all fail the gate never publish, so the writer is not checked."""
    checks = MagicMock(side_effect=AssertionError("must not check"))
    monkeypatch.setattr(main, "require_writer_ready", checks)
    with patch("main.ANTHROPIC_API_KEY", ""):
        main.publish_or_hold([], TODAY, dry_run=False)
        main.publish_or_hold([gate_passing(1)], TODAY, dry_run=True)
        failing = _paper(bottomLine="")  # the gate refuses it, as in test_publish's fallback test
        failing["ai_bottom_line"] = "OS 999 months"
        main.publish_or_hold([failing], TODAY, dry_run=False)


def test_commentary_fails_the_run_instead_of_going_to_review(monkeypatch):
    monkeypatch.delenv(DATABASE_ENV, raising=False)
    monkeypatch.setattr(content_store, "json_writer_active", lambda: False)
    proposal = MagicMock(target_id="some-trial")
    with (
        patch("main.evaluate_commentary_gate", return_value=MagicMock(passed=True)),
        patch("main.content_session", MagicMock(side_effect=AssertionError("no publish may start"))),
        pytest.raises(WriterNotReadyError),
    ):
        main.publish_or_hold_commentary([({"abstract": ""}, proposal)], TODAY, dry_run=False)
