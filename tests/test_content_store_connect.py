"""Ports and connection errors of the content database, without a database (#576, #577).

#577: the transaction-pooler check reads each port as a number, so "06543" counts as 6543, and a host without a port
gets PGPORT before libpq's 5432. #576: when content_session opens its own connection and it fails, the error names
only the port and the exception type; libpq's message, which can quote the host and user, never reaches the log.
"""

import traceback
from unittest.mock import MagicMock

import psycopg
import pytest

import content_store
from content_store import content_session, database_ports, paper_watch_lock

SECRETS = ("fake-host.example", "fakeuser", "fakepass", "fakedb")


def assert_no_secrets(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


def chain(exc: BaseException | None) -> str:
    """The messages along the chain a traceback would print, without its source lines (which hold the test's URLs)."""
    parts: list[str] = []
    while exc is not None:
        parts += traceback.format_exception_only(exc)
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "".join(parts)


# --- #577: ports as numbers, PGPORT --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "ports"),
    [
        ("postgresql://fakeuser:fakepass@fake-host.example:06543/fakedb", [6543]),
        ("host=fake-host.example port=06543 user=fakeuser", [6543]),
        ("postgresql://fakeuser@fake-host.example:5432,fake-host.example:006543/fakedb", [5432, 6543]),
    ],
)
def test_a_port_with_leading_zeros_is_read_as_its_number(url, ports, monkeypatch):
    monkeypatch.delenv("PGPORT", raising=False)
    assert database_ports(url) == ports


def test_pgport_is_used_when_the_string_has_no_port(monkeypatch):
    monkeypatch.setenv("PGPORT", "6543")
    assert database_ports("postgresql://fakeuser:fakepass@fake-host.example/fakedb") == [6543]
    assert database_ports("host=fake-host.example user=fakeuser") == [6543]


def test_the_port_in_the_string_wins_over_pgport(monkeypatch):
    monkeypatch.setenv("PGPORT", "6543")
    assert database_ports("postgresql://fakeuser:fakepass@fake-host.example:5432/fakedb") == [5432]
    monkeypatch.setenv("PGPORT", "5432")
    assert database_ports("postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb") == [6543]


def test_an_empty_entry_in_the_string_s_own_list_is_5432_not_pgport(monkeypatch):
    """libpq reads PGPORT only when the string gives no port at all (checked with psql: host=a,b port=1, with
    PGPORT=6543 tries port 1 and then 5432)."""
    monkeypatch.setenv("PGPORT", "6543")
    assert database_ports("postgresql://fakeuser@fake-host.example,fake-host.example:5432/fakedb") == [5432, 5432]
    assert database_ports("host=fake-host.example,fake-host.example port=5432, user=fakeuser") == [5432, 5432]
    monkeypatch.setenv("PGPORT", "bad")
    assert database_ports("host=fake-host.example,fake-host.example port=5432, user=fakeuser") == [5432, 5432]


def test_without_pgport_or_a_port_it_is_5432(monkeypatch):
    monkeypatch.delenv("PGPORT", raising=False)
    assert database_ports("postgresql://fakeuser:fakepass@fake-host.example/fakedb") == [5432]
    monkeypatch.setenv("PGPORT", "  ")  # set but blank, as libpq treats it
    assert database_ports("postgresql://fakeuser:fakepass@fake-host.example/fakedb") == [5432]


@pytest.mark.parametrize("value", ["65x43", "fakepass", "6543,x", "-1", "６５４３"])
def test_a_pgport_that_is_not_a_number_fails_without_quoting_it(value, monkeypatch):
    monkeypatch.setenv("PGPORT", value)
    with pytest.raises(ValueError, match=r"^PGPORT is not a number$") as info:
        database_ports("postgresql://fakeuser:fakepass@fake-host.example/fakedb")
    assert value not in chain(info.value)


# --- PR #586 review: PGPORT as libpq reads it --------------------------------------------------------------------


def test_a_pgport_list_gives_one_port_per_host(monkeypatch):
    monkeypatch.setenv("PGPORT", "5432,6543")
    assert database_ports("host=fake-host.example,fake-host.example user=fakeuser") == [5432, 6543]
    # A multi-host URI without ports already carries the port list "," (checked with psql): 5432 each, no PGPORT.
    assert database_ports("postgresql://fakeuser@fake-host.example,fake-host.example/fakedb") == [5432, 5432]


@pytest.mark.parametrize("value", ["65x43", "fakepass", ""])
def test_pgport_is_not_read_when_every_host_has_a_port(value, monkeypatch):
    monkeypatch.setenv("PGPORT", value)
    assert database_ports("postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb") == [6543]
    assert database_ports("host=fake-host.example,fake-host.example port=5432,6543") == [5432, 6543]


def test_the_lock_is_skipped_when_a_pgport_list_names_the_pooler(monkeypatch, capsys):
    monkeypatch.setenv("PGPORT", "5432,6543")
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", "host=fake-host.example,fake-host.example user=fakeuser")
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("must not connect")))
    with paper_watch_lock() as lock:
        assert lock is None
    assert "run lock skipped: transaction-pooler port 6543" in capsys.readouterr().err


@pytest.mark.parametrize(
    "url",
    ["postgresql://fakeuser:fakepass@fake-host.example:06543/fakedb", "host=fake-host.example user=fakeuser"],
    ids=["leading-zero", "pgport"],
)
def test_the_lock_is_skipped_on_the_pooler_however_the_port_is_given(url, monkeypatch, capsys):
    monkeypatch.setenv("PGPORT", "6543")
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", url)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("must not connect")))
    with paper_watch_lock() as lock:
        assert lock is None
    out, err = capsys.readouterr()
    assert "run lock skipped: transaction-pooler port 6543" in err
    assert_no_secrets(out + err)


def test_the_lock_is_taken_on_a_session_port_given_by_pgport(monkeypatch, capsys):
    monkeypatch.setenv("PGPORT", "5432")
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", "host=fake-host.example user=fakeuser password=fakepass")
    refused = psycopg.OperationalError('connection to server at "fake-host.example" failed for user "fakeuser"')
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=refused))
    with pytest.raises(RuntimeError, match="cannot connect on port 5432") as info, paper_watch_lock():
        pass
    out, err = capsys.readouterr()
    assert "[Paper Watch] run lock on port 5432" in out
    assert_no_secrets(chain(info.value) + out + err)


# --- #576: content_session's own connection ------------------------------------------------------------------------


def refused() -> psycopg.OperationalError:
    return psycopg.OperationalError(
        'connection to server at "fake-host.example" (10.0.0.1), port 6543 failed:'
        ' FATAL: password authentication failed for user "fakeuser" (fakepass) database "fakedb"'
    )


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb",
        "host=fake-host.example port=6543 user=fakeuser password=fakepass dbname=fakedb",
    ],
)
def test_a_failed_connection_names_only_the_port_and_the_exception_type(url, monkeypatch, capsys):
    monkeypatch.delenv("PGPORT", raising=False)
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", url)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=refused()))
    monkeypatch.setattr(content_store, "_importer", MagicMock())
    with pytest.raises(RuntimeError) as info, content_session("publish_paper", "10.9999/test-576"):
        pytest.fail("the session must not open")
    assert str(info.value) == "content database: cannot connect on port 6543 (OperationalError)"
    assert info.value.__cause__ is None and info.value.__suppress_context__ is True
    out, err = capsys.readouterr()
    assert_no_secrets(chain(info.value) + out + err)


def test_the_check_fails_if_libpq_s_message_is_passed_on(monkeypatch):
    """Mutation check: the same assertion catches the message if it were carried into the error again."""
    original = content_store._connect

    def leaky(url):
        try:
            return original(url)
        except RuntimeError as exc:
            raise RuntimeError(f"{exc}: {refused()}") from None

    monkeypatch.delenv("PGPORT", raising=False)
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", "postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb")
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=refused()))
    monkeypatch.setattr(content_store, "_connect", leaky)
    monkeypatch.setattr(content_store, "_importer", MagicMock())
    with pytest.raises(RuntimeError) as info, content_session("publish_paper", "10.9999/test-576"):
        pass
    with pytest.raises(AssertionError):
        assert_no_secrets(chain(info.value))


def test_a_failed_connection_is_not_a_publish_error(monkeypatch):
    """A PublishError would hold the paper being published; a connection failure still ends the run (#576 scope)."""
    from publish import PublishError

    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", "postgresql://fakeuser:fakepass@fake-host.example:5432/fakedb")
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=refused()))
    monkeypatch.setattr(content_store, "_importer", MagicMock())
    with pytest.raises(RuntimeError) as info, content_session("publish_paper", "10.9999/test-576"):
        pass
    assert not isinstance(info.value, PublishError)


def test_a_session_on_a_passed_connection_does_not_connect(monkeypatch):
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("must not connect")))
    monkeypatch.setattr(content_store, "_importer", MagicMock(side_effect=RuntimeError("stop here")))
    with pytest.raises(RuntimeError, match="stop here"), content_session("summarize", "x", conn=MagicMock()):
        pass
