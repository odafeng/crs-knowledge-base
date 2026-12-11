"""Self-counted page views (ADR-0053): the rules that need no database."""

import pytest
from pydantic import ValidationError

from guthub_api.page_views import PageView, counted, visitor_hash


@pytest.mark.parametrize("path", ["/", "/updates/", "/papers/keynote-177/", "/authors/", "/accounts-help"])
def test_public_pages_are_counted(path: str) -> None:
    assert counted(path)


@pytest.mark.parametrize("path", ["/auth/callback/", "/unsubscribe/", "/account", "/account/", "/admin/feedback/"])
def test_pages_that_handle_tokens_or_private_data_are_not(path: str) -> None:
    assert not counted(path)


@pytest.mark.parametrize(
    "path", ["", "updates/", "/updates/?q=ctDNA", "/a#b", "/with space/", "https://guthub.tw/", "/" + "x" * 200]
)
def test_only_a_bare_path_is_accepted(path: str) -> None:
    with pytest.raises(ValidationError):
        PageView(path=path)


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
