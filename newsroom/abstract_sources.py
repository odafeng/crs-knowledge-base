"""The abstract of a DOI from open bibliographic APIs, for papers whose publisher refuses the pipeline (ADR-0059).

Publishers such as JAMA, OUP and Elsevier answer 403 to Cloud Run. That refusal is respected: the page is not asked for
again another way. The abstract is read instead from services that offer it to programs, in this order:

1. Crossref    — what the publisher itself deposited with the DOI.
2. Europe PMC  — includes every PubMed record, usually a few days after publication.

A DOI none of them has yet raises SourcePendingError, which the pipeline retries once a day instead of rejecting.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from html import escape, unescape
from typing import Any

from newsroom.sources import (
    BLOCKED_STATUSES,
    CROSSREF_MAILTO,
    FetchResult,
    UpstreamHTTPError,
    fetch_archived_copy,
    safe_fetch,
)

# Shorter than this is a stub ("Abstract", a teaser line), not an abstract a draft could be checked against.
MIN_ABSTRACT_CHARS = 200

type Fetch = Callable[[str], FetchResult]


class SourcePendingError(RuntimeError):
    """No text to verify against yet: the publisher refused and no open source has the abstract. Worth a retry."""


@dataclass(frozen=True)
class FetchedText:
    """Source bytes with where they came from: publisher | archive | crossref | europepmc."""

    body: bytes
    origin: str

    @property
    def abstract_only(self) -> bool:
        return self.origin in ABSTRACT_SOURCES


_DOI_RESOLVERS = frozenset({"doi.org", "dx.doi.org"})
# Publishers whose article URLs carry the DOI after /doi/, with or without a view name in between.
_DOI_PATH_HOSTS = frozenset({"academic.oup.com", "ascopubs.org", "www.nejm.org", "onlinelibrary.wiley.com"})
_DOI_PATH_RE = re.compile(r"/doi/(?:(?:abs|full|pdf|epdf|pdfdirect)/)?(10\.\d{4,9}/.+)$")
_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")
# A tag starts with a letter, so "p<0.05 ... >65" in an abstract is left alone.
_MARKUP_RE = re.compile(r"</?[A-Za-z][^<>]*>")


def doi_from_url(url: str) -> str | None:
    """The DOI a candidate URL points at, lowercase; None when the URL does not carry one."""
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    path = urllib.parse.unquote(parsed.path)
    if host in _DOI_RESOLVERS:
        doi = path.lstrip("/")
    elif host in _DOI_PATH_HOSTS and (match := _DOI_PATH_RE.search(path)):
        doi = match.group(1)
        if host == "academic.oup.com":  # OUP appends its own article id: /doi/10.1093/oncolo/oyag477/9200263
            doi = re.sub(r"/\d+$", "", doi)
    else:
        return None
    doi = doi.rstrip("/").lower()
    return doi if _DOI_RE.fullmatch(doi) else None


def _plain(markup: Any) -> str:
    return re.sub(r"\s+", " ", unescape(_MARKUP_RE.sub(" ", str(markup or "")))).strip()


def _same_doi(value: Any, doi: str) -> bool:
    return str(value or "").strip().lower() == doi


def _crossref(doi: str, fetch: Fetch) -> tuple[str, str]:
    url = f"https://api.crossref.org/works/{urllib.parse.quote(doi, safe='')}?mailto={CROSSREF_MAILTO}"
    work = json.loads(fetch(url).body).get("message") or {}
    if not _same_doi(work.get("DOI"), doi):
        return "", ""
    return _plain(" ".join(work.get("title") or [])), _plain(work.get("abstract"))


def _europepmc(doi: str, fetch: Fetch) -> tuple[str, str]:
    query = urllib.parse.urlencode({"query": f'DOI:"{doi}"', "format": "json", "resultType": "core"})
    data = json.loads(fetch(f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?{query}").body)
    for record in (data.get("resultList") or {}).get("result") or []:
        if _same_doi(record.get("doi"), doi) and record.get("abstractText"):
            return _plain(record.get("title")), _plain(record["abstractText"])
    return "", ""


ABSTRACT_SOURCES: dict[str, Callable[[str, Fetch], tuple[str, str]]] = {
    "crossref": _crossref,
    "europepmc": _europepmc,
}


def find_abstract(doi: str, *, fetch: Fetch = safe_fetch) -> tuple[FetchedText | None, dict[str, str]]:
    """The first source with a usable abstract of this exact DOI, and what each source asked answered.

    One source is used whole, never mixed with another, so the numbers all come from the same text. One that fails
    does not stop the next."""
    answers: dict[str, str] = {}
    for name, read in ABSTRACT_SOURCES.items():
        try:
            title, abstract = read(doi, fetch)
        except Exception as exc:
            answers[name] = "not found" if isinstance(exc, UpstreamHTTPError) and exc.status == 404 else str(exc)
            continue
        if len(abstract) < MIN_ABSTRACT_CHARS:
            answers[name] = "no abstract"
            continue
        answers[name] = "abstract"
        # Escaped, as the registry text is, so the tag stripping applied to every source leaves "p<0.05" alone.
        text = escape(f"{title}\n{abstract}", quote=False)
        return FetchedText(text.encode("utf-8"), name), answers
    return None, answers


def fetch_doi_source(url: str, doi: str, *, fetch: Fetch = safe_fetch) -> FetchedText:
    """The publisher's page; when it refuses (401/403) or does not answer, the abstract from an open source, then the
    archived page. Any other answer, such as 404, is raised unchanged."""
    try:
        return FetchedText(fetch(url).body, "publisher")
    except UpstreamHTTPError as exc:
        if exc.status not in BLOCKED_STATUSES:
            raise
        failure: Exception = exc
    except OSError as exc:
        failure = exc

    found, answers = find_abstract(doi, fetch=fetch)
    if found is not None:
        return found
    try:
        return FetchedText(fetch_archived_copy(url, fetch=fetch), "archive")
    except Exception as exc:
        tried = ", ".join(f"{name}: {answer}" for name, answer in answers.items())
        raise SourcePendingError(f"{failure}; no open abstract ({tried}); no archived copy: {exc}") from exc
