"""Congress abstracts that are not in PubMed (ESMO supplement abstracts and the like).

Metadata comes from Crossref. The abstract text comes only from a file the maintainer
commits under ``data/congress-abstracts/``; that text is what the provenance gate checks.
A Crossref abstract, when the publisher supplies one, is ignored so a second source cannot
change the numbers. The paper is marked as a conference abstract, not a peer-reviewed full text.
"""

import html
import re
import urllib.parse
from pathlib import Path

from config import PROJECT_ROOT
from net import fetch_json
from review_dispatch import DispatchError, canonical_doi

ABSTRACTS_DIR = PROJECT_ROOT / "data" / "congress-abstracts"
_FILE_NAME = re.compile(r"^10\.\d{4,9}_[-._()a-z0-9]+\.txt$")
_TAG = re.compile(r"<[^>]+>")
_USER_AGENT = "GutHub-paper-watch (https://guthub.tw)"


class CongressAbstractError(ValueError):
    """A DOI review cannot start: the DOI, the abstract file, or Crossref is unusable."""


def abstract_filename(doi: str) -> str:
    """``10.1016/j.annonc.2026.08.1044`` -> ``10.1016_j.annonc.2026.08.1044.txt``."""
    try:
        name = canonical_doi(doi).replace("/", "_") + ".txt"
    except DispatchError as exc:
        raise CongressAbstractError(str(exc)) from exc
    if not _FILE_NAME.fullmatch(name):
        raise CongressAbstractError(f"摘要檔名不合法：{name}")
    return name


def abstract_path(doi: str, directory: Path | None = None) -> Path:
    root = (directory or ABSTRACTS_DIR).resolve()
    path = (root / abstract_filename(doi)).resolve()
    if path.parent != root:
        raise CongressAbstractError(f"摘要路徑超出目錄：{doi}")
    return path


def read_abstract(doi: str, directory: Path | None = None) -> str:
    """The maintainer's file, without a leading ``#`` comment block. That text is the provenance source."""
    path = abstract_path(doi, directory)
    if not path.is_file():
        raise CongressAbstractError(
            f"{doi}: 沒有摘要檔 data/congress-abstracts/{path.name}。"
            "請放入 Annals 增刊上的摘要原文；沒有這份文字就不能送審。"
        )
    lines = path.read_text(encoding="utf-8").splitlines()
    start = 0
    while start < len(lines) and (not lines[start].strip() or lines[start].lstrip().startswith("#")):
        start += 1
    text = "\n".join(lines[start:]).strip()
    if not text:
        raise CongressAbstractError(f"{doi}: 摘要檔是空的")
    return text


def _plain(value: str) -> str:
    return re.sub(r"\s+", " ", _TAG.sub("", html.unescape(value or ""))).strip()


def _authors(raw: list) -> str:
    names = []
    for person in raw:
        if not isinstance(person, dict):
            continue
        family = _plain(str(person.get("family") or ""))
        given = _plain(str(person.get("given") or ""))
        if family:
            names.append(f"{family} {given}".strip())
    shown = ", ".join(names[:3])
    if len(names) > 3:
        shown += ", et al."
    return shown


def _year(message: dict) -> str:
    parts = (message.get("issued") or {}).get("date-parts") or []
    if parts and parts[0]:
        return str(parts[0][0])
    return ""


def _first(message: dict, key: str) -> str:
    values = message.get(key) or []
    if isinstance(values, list) and values:
        return _plain(str(values[0]))
    return ""


def paper_from_crossref(message: dict, abstract: str, doi: str) -> dict:
    """Bibliographic fields from Crossref, abstract text from the maintainer's file.

    ``source`` is ``conference_abstract`` on this path even when Crossref types the
    supplement item as a journal article. The file text replaces any Crossref abstract.
    """
    return {
        "pmid": "",
        "doi": doi,
        "title": _first(message, "title"),
        "authors": _authors(message.get("author") or []),
        "journal": _first(message, "short-container-title") or _first(message, "container-title"),
        "year": _year(message),
        "volume": _plain(str(message.get("volume") or "")),
        "pages": _plain(str(message.get("page") or "")),
        "abstract": abstract,
        "publication_types": ["Congress abstract"],
        "comment_on_pmids": [],
        "source": "conference_abstract",
        "crossref_type": message.get("type") or "",
        "link": f"https://doi.org/{doi}",
    }


def fetch_crossref(doi: str) -> dict:
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi, safe="")
    try:
        payload = fetch_json(url, headers={"User-Agent": _USER_AGENT}, timeout=30)
    except Exception as exc:
        raise CongressAbstractError(f"{doi}: Crossref 讀取失敗（{exc}）") from exc
    message = payload.get("message") if isinstance(payload, dict) else None
    if not isinstance(message, dict) or not message.get("title"):
        raise CongressAbstractError(f"{doi}: Crossref 沒有這筆書目")
    return message


def load_congress_paper(doi: str, directory: Path | None = None) -> dict:
    """One review candidate. Raises CongressAbstractError before returning a paper with no abstract."""
    try:
        canonical = canonical_doi(doi)
    except DispatchError as exc:
        raise CongressAbstractError(str(exc)) from exc
    abstract = read_abstract(canonical, directory)
    return paper_from_crossref(fetch_crossref(canonical), abstract, canonical)
