"""The monthly conference refresh (H16 #372) accepts only dates it can trace to a page it actually read."""

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import refresh_conferences as rc

TODAY = date(2027, 2, 1)
ENTRY = {
    "key": "asco-gi",
    "name": "ASCO Gastrointestinal Cancers Symposium",
    "society": "American Society of Clinical Oncology",
    "start": "2027-01-21",
    "end": "2027-01-23",
    "place": "美國・舊金山",
    "url": "https://www.asco.org/gi",
    "source": "https://www.asco.org/gi",
    "checked": "2026-12-02",
}
FOUND = {
    "announced": True,
    "start": "2028-01-20",
    "end": "2028-01-22",
    "place": "美國・舊金山",
    "url": "https://www.asco.org/gi",
    "source": "https://www.asco.org/gi/2028",
}


class Block(SimpleNamespace):
    def model_dump(self) -> dict[str, Any]:
        return dict(self.__dict__)


class FakeClient:
    """First call: research (one fetched page, then text); second call: the structured record."""

    def __init__(self, record: dict[str, Any], read: str) -> None:
        self.calls = 0
        self.record, self.read = record, read
        self.messages = self

    def create(self, **kwargs: Any) -> SimpleNamespace:
        self.calls += 1
        if "tools" in kwargs:
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[
                    Block(type="web_fetch_tool_result", content={"url": self.read}),
                    Block(type="text", text="ASCO GI 2028: January 20-22, 2028, San Francisco."),
                ],
            )
        return SimpleNamespace(stop_reason="end_turn", content=[Block(type="text", text=json.dumps(self.record))])


def test_an_ended_edition_or_an_old_check_is_due() -> None:
    assert rc.due(ENTRY, TODAY)  # ended 2027-01-23
    upcoming = ENTRY | {"start": "2027-06-04", "end": "2027-06-08"}
    assert not rc.due(upcoming, TODAY)
    assert rc.due(upcoming | {"checked": "2026-10-01"}, TODAY)
    assert rc.due(ENTRY | {"start": None, "end": None}, TODAY)


def test_a_found_edition_replaces_the_ended_one() -> None:
    client = FakeClient(FOUND, read="https://asco.org/gi/2028/")
    new = rc.refresh(ENTRY, client, TODAY)
    assert (new["start"], new["end"], new["source"], new["checked"]) == (
        "2028-01-20",
        "2028-01-22",
        "https://www.asco.org/gi/2028",
        "2027-02-01",
    )


def test_a_source_the_search_never_read_is_refused_and_the_ended_edition_leaves_the_page() -> None:
    client = FakeClient(FOUND, read="https://conferenceindex.org/asco-gi")
    new = rc.refresh(ENTRY, client, TODAY)
    assert new["start"] is None and new["end"] is None and new["place"] is None


def test_an_upcoming_edition_is_kept_when_the_recheck_fails() -> None:
    upcoming = ENTRY | {"start": "2027-06-04", "end": "2027-06-08", "checked": "2026-10-01"}
    client = FakeClient(FOUND | {"announced": False}, read="https://www.asco.org/gi")
    assert rc.refresh(upcoming, client, TODAY) == upcoming


def test_accept_refuses_records_the_page_could_not_show_honestly() -> None:
    seen, sites = {"https://www.asco.org/gi/2028"}, {"asco.org"}
    assert rc.accept(FOUND, seen, TODAY, sites) is None
    assert rc.accept(FOUND | {"end": "2028-02-22"}, seen, TODAY, sites) == "dates out of order or too far apart"
    assert rc.accept(FOUND | {"start": "Jan 20"}, seen, TODAY, sites) == "dates not in YYYY-MM-DD"
    assert rc.accept(FOUND | {"start": "2027-01-01", "end": "2027-01-03"}, seen, TODAY, sites) == "already ended"
    assert rc.accept(FOUND | {"url": "http://asco.org"}, seen, TODAY, sites) == "url is not a plain https URL"
    injected = FOUND | {"place": "美國\r\nDTSTART:19700101"}
    assert rc.accept(injected, seen, TODAY, sites) == "empty place or control characters in it"


def test_a_link_to_a_new_site_is_never_published_but_raised(tmp_path, monkeypatch) -> None:
    """Text injected into a page the search read must not be able to point the site at another domain."""
    monkeypatch.setattr(rc, "NEW_SITES", tmp_path / "new.md")
    lure = FOUND | {"url": "https://asco-gi-2028.example/", "source": "https://asco-gi-2028.example/dates"}
    new = rc.refresh(ENTRY, FakeClient(lure, read="https://asco-gi-2028.example/dates"), TODAY)
    assert new["url"] == ENTRY["url"] and new["start"] is None  # the ended edition leaves; the lure is not shown
    assert "asco-gi-2028.example" in (tmp_path / "new.md").read_text()


def test_only_plain_https_urls_survive() -> None:
    assert rc.clean("https://www.ACPGBI.org.uk/events/1829") == "https://www.acpgbi.org.uk/events/1829"
    for trick in (
        "https://asco.org@evil.example/",
        "https://evil.example\\@asco.org/",
        "https://asco.org:8443/",
        "https://user:pw@asco.org/",
        "https://asco.org /x",
        "https://asco.org/\x00",
        "http://asco.org/",
        "javascript:alert(1)",
        "https://localhost/",
    ):
        assert rc.clean(trick) is None, trick


def test_a_new_host_must_be_the_same_host_or_a_subdomain() -> None:
    hosts = {"asco.org", "essoweb.org"}
    assert rc.on_known_host("https://www.asco.org/gi", hosts)
    assert rc.on_known_host("https://esso47.essoweb.org/", hosts)
    assert not rc.on_known_host("https://asco.org.evil.example/", hosts)
    assert not rc.on_known_host("https://notasco.org/", hosts)
    assert not rc.on_known_host("https://co.uk/", {"acpgbi.org.uk"})


def test_the_shipped_file_parses_and_every_entry_has_the_fields_the_script_uses() -> None:
    data = json.loads(Path(rc.FILE).read_text())
    for entry in data["conferences"]:
        assert set(ENTRY) <= set(entry), entry.get("key")
