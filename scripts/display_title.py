"""Short Traditional Chinese display titles for the home page headline (ADR-0051).

python scripts/display_title.py [--database-url URL] [--kind paper news event] [--only ID ...] [--dry-run]

The headline on the home page is the daily pick. A journal article's own title is long English with n counts, years
and the journal; display_title is a reader-facing Chinese title of at most 30 characters instead. Claude writes a
candidate from the item's public text only (abstract and entry fields, a story's text, a Newsroom event's revision and
the quotes its claims rest on); never patient data. A candidate is stored only if the deterministic check below
passes; otherwise display_title stays null and the page shows the original title, which keeps its own column.

Paper Watch fills it for new papers (paper_summary.summarize_new) and new stories (news_writer.write_news_for_new),
the Newsroom pipeline for the events it stores. This command fills rows that are still null, e.g. older ones.
"""

import argparse
import json
import os
import re
import sys
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, LiteralString

from config import ANTHROPIC_API_KEY, CLASSIFY_MODEL, FALLBACK_BETA
from content_store import DATABASE_ENV
from paper_summary import entry_text, numbers, spelled
from usage import USAGE

MAX_CHARS = 30
# Wording that tells a reader what to do or ranks a treatment absolutely. Allowed only when the item's own source
# text uses the same phrase; matched case-insensitively.
RECOMMENDATION_PHRASES = ("最佳", "建議使用", "首選", "優於所有", "必用", "recommended", "best")
TABLES: dict[str, LiteralString] = {"paper": "papers", "news": "news", "event": "news_events"}

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
_N_EQUALS = re.compile(r"(?<![a-z])n\s*=")  # on NFKC-folded text, so full-width ＝ and Ｎ are caught too
# A 19xx/20xx year, alone or as either end of a range ("2016-2024"). A count such as "2000 位" is refused as well.
_YEAR = re.compile(r"(?<![\d.])(?:19|20)\d{2}(?![\d.])")

SCHEMA = {
    "type": "object",
    "properties": {"display_title": {"type": "string", "description": "30 字以內的繁體中文標題"}},
    "required": ["display_title"],
    "additionalProperties": False,
}

PROMPT = """你替一個給台灣大腸直腸外科醫師看的實證網站，替首頁頭條寫一個短標題。原本的標題常是英文、帶收案數、年份和期刊，在手機上會占七行。

規則：
- 繁體中文、台灣用語，30 個字以內（英文字母與空白也算字），手機上最多兩行。
- 寫出族群與最重要的發現，格式像「族群：治療與最重要的結果」。
- 不寫收案數（n=）、年份或年份區間、期刊名稱或縮寫。
- 數字盡量不寫；要寫就只能照抄下面原文出現過的寫法。
- 不寫推薦或絕對排名的字眼（例如「最佳」「首選」「建議使用」），除非原文就這樣寫。
- 只用下面提供的內容，不加入其他知識。藥名、試驗名、指標縮寫保留英文。

<item>
{item}
</item>

請只回傳 display_title。"""

type Caller = Callable[[str], str]


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _compact(text: str) -> str:
    """Letters and digits only, so "Oncol. Res." and "oncol res" are the same journal."""
    return re.sub(r"[\W_]+", "", _fold(text))


def problems(title: str | None, sources: str, journal: str | None = None) -> list[str]:
    """Why a candidate cannot be stored (ADR-0051); empty when it may be. `sources` is the item's own text."""
    text = (title or "").strip()
    if not text:
        return ["empty"]
    found: list[str] = []
    if not _CJK.search(text):
        found.append("no Chinese characters")
    if len(text) > MAX_CHARS:
        found.append(f"{len(text)} characters, more than {MAX_CHARS}")
    folded, source_folded = _fold(text), _fold(sources)
    if _N_EQUALS.search(folded):
        found.append("contains n=")
    if _YEAR.search(folded):
        found.append("contains a year")
    if journal and (name := _compact(journal)) and name in _compact(text):
        found.append(f"contains the journal {journal}")
    for phrase in RECOMMENDATION_PHRASES:
        if phrase.casefold() in folded and phrase.casefold() not in source_folded:
            found.append(f"recommendation wording not in the source: {phrase}")
    plain_sources = unicodedata.normalize("NFKC", sources)
    allowed = numbers(plain_sources) | spelled(plain_sources)
    if missing := sorted(numbers(unicodedata.normalize("NFKC", text)) - allowed):
        found.append(f"numbers not in the source: {', '.join(missing)}")
    return found


def generate(call: Caller, item: str, sources: str, journal: str | None = None) -> tuple[str | None, list[str]]:
    """One candidate, kept only if it passes the check. A failed call is a refusal, never an exception."""
    try:
        candidate = call(PROMPT.format(item=item)).strip()
    except Exception as exc:  # a display title is optional; the item is published either way
        return None, [f"generation failed: {type(exc).__name__}"]
    found = problems(candidate, sources, journal)
    return (None if found else candidate), found


def claude(client: Any) -> Caller:
    """The Paper Watch call (paper_summary.write): same model, fallback and usage record."""

    def call(prompt: str) -> str:
        response = client.beta.messages.create(
            model=CLASSIFY_MODEL,
            max_tokens=16000,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        USAGE.record(response, CLASSIFY_MODEL)
        if response.stop_reason != "end_turn":
            raise ValueError(f"stopped: {response.stop_reason}")
        return str(json.loads(next(b.text for b in response.content if b.type == "text"))["display_title"])

    return call


# --- what each kind of item gives the model, and what its numbers are checked against ---------------------------------


def _summary_lines(summary: Any) -> list[str]:
    if not isinstance(summary, dict):
        return []
    return [f"{k}: {summary[k]}" for k in ("title", "takeaway", "meaning") if summary.get(k)]


def paper_text(paper: dict[str, Any], abstract: str = "") -> tuple[str, str]:
    """(item, sources) for a paper: its entry and summary, plus the abstract when there is one."""
    keys = ("regimen", "studyType", "endpoint", "result", "bottomLine")
    lines = [f"{k}: {paper[k]}" for k in keys if paper.get(k)] + _summary_lines(paper.get("summary"))
    item = "\n".join(lines + ([f"abstract: {abstract}"] if abstract else []))
    sources = "\n".join([abstract, entry_text(paper), *_summary_lines(paper.get("summary"))])
    return item, sources


def _section_texts(body: Any) -> list[str]:
    if not isinstance(body, list):
        return []
    return [str(s.get("text") or "") for s in body if isinstance(s, dict)]


def news_text(story: dict[str, Any]) -> tuple[str, str]:
    """(item, sources) for a legacy news story: its headline, dek and sections, and its paper's bottom line."""
    headline = story.get("headline")
    head = "".join(headline) if isinstance(headline, list) else str(headline or "")
    lines = [f"headline: {head}", f"dek: {story.get('dek') or ''}", *_section_texts(story.get("body"))]
    if story.get("bottomLine"):
        lines.append(f"paper bottomLine: {story['bottomLine']}")
    item = "\n".join(lines)
    return item, "\n".join([item, json.dumps(story.get("key") or [], ensure_ascii=False)])


def event_text(event: dict[str, Any], verified: str = "") -> tuple[str, str]:
    """(item, sources) for a Newsroom event: its revision, and the source text its claims were checked against."""
    keys = ("headline", "what_happened", "why_it_matters", "clinical_relevance")
    item = "\n".join(f"{k}: {event[k]}" for k in keys if event.get(k))
    return item, "\n".join(
        [item, str(event.get("evidence_limitations") or ""), str(event.get("quotes") or ""), verified]
    )


def store(conn: Any, kind: str, ident: str, title: str) -> bool:
    """Write a checked title where none is stored yet. The column's own check is the last guard (1-30 characters)."""
    table = TABLES[kind]
    cur = conn.execute(
        f"update app.{table} set display_title = %s where id = %s and display_title is null",
        (title, ident),
    )
    return cur.rowcount == 1


# --- filling rows that have none ---------------------------------------------------------------------------------------


def _rows(conn: Any, kind: str, only: list[str] | None) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    queries: dict[str, LiteralString] = {
        "paper": "select id, doi, regimen, study_type, n, endpoint, result, bottom_line, journal, year, summary"
        " from app.papers where withdrawn_at is null and display_title is null",
        "news": "select n.id, n.headline, n.dek, n.key, n.body, p.bottom_line, p.journal"
        " from app.news n join app.papers p on p.id = n.paper_id"
        " where n.withdrawn_at is null and n.display_title is null",
        "event": "select e.id, r.headline, r.what_happened, r.why_it_matters, r.clinical_relevance,"
        " r.evidence_limitations,"
        " (select string_agg(c.evidence_quote, E'\\n') from app.news_claims c where c.revision_id = r.id) as quotes"
        " from app.news_events e join app.news_revisions r on r.id = e.current_revision_id"
        " where e.status = 'published' and e.withdrawn_at is null and e.hidden_at is null"
        " and e.display_title is null",
    }
    rows = conn.cursor(row_factory=dict_row).execute(queries[kind] + " order by 1").fetchall()
    names = {"study_type": "studyType", "bottom_line": "bottomLine"}
    items = [{names.get(str(k), str(k)): v for k, v in row.items()} for row in rows]
    return [i for i in items if only is None or i["id"] in only]


def fill(
    conn: Any,
    kind: str,
    call: Caller,
    *,
    only: list[str] | None = None,
    dry_run: bool = False,
    abstract: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Generate, check and store titles for `kind` rows that have none; returns what was written and why not."""
    report: dict[str, Any] = {"written": [], "skipped": {}}
    for row in _rows(conn, kind, only):
        if kind == "paper":
            text = (abstract(row["doi"]) if abstract and row.get("doi") else "") or ""
            item, sources = paper_text(row, text)
        elif kind == "news":
            item, sources = news_text(row)
        else:
            item, sources = event_text(row)
        title, found = generate(call, item, sources, row.get("journal") if kind != "event" else None)
        if dry_run:
            print(json.dumps({"kind": kind, "id": row["id"], "title": title, "problems": found}, ensure_ascii=False))
        if title is None:
            report["skipped"][row["id"]] = "; ".join(found)
            continue
        if not dry_run and not store(conn, kind, row["id"], title):
            report["skipped"][row["id"]] = "already has a display title"
            continue
        report["written"].append(row["id"])
    return report


def fill_new(kind: str, ids: list[str]) -> None:
    """Paper Watch hook, after publishing: titles for these new items. A failure is reported, never fatal."""
    url = os.environ.get(DATABASE_ENV)
    if not ids or not url or not ANTHROPIC_API_KEY:
        return
    try:
        import psycopg
        from anthropic import Anthropic

        from paper_summary import abstract_for

        with psycopg.connect(url, autocommit=True) as conn:
            report = fill(conn, kind, claude(Anthropic(api_key=ANTHROPIC_API_KEY)), only=ids, abstract=abstract_for)
        print(f"  [Display title] {kind}: {json.dumps(report, ensure_ascii=False)}")
    except Exception as exc:  # the items are already published; the page falls back to the original title
        print(f"  [Display title] {kind} not written: {type(exc).__name__}: {exc}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get(DATABASE_ENV))
    parser.add_argument("--kind", nargs="*", choices=sorted(TABLES), help="paper, news and/or event (default: all)")
    parser.add_argument("--only", nargs="*", help="item IDs")
    parser.add_argument("--dry-run", action="store_true", help="print every candidate and its check, write nothing")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error(f"--database-url (or {DATABASE_ENV}) is required")
    if not ANTHROPIC_API_KEY:
        parser.error("ANTHROPIC_API_KEY is required")
    import psycopg
    from anthropic import Anthropic

    from paper_summary import abstract_for

    call = claude(Anthropic(api_key=ANTHROPIC_API_KEY))
    report: dict[str, Any] = {}
    with psycopg.connect(args.database_url, autocommit=True) as conn:
        for kind in args.kind or ["paper", "news", "event"]:
            report[kind] = fill(conn, kind, call, only=args.only or None, dry_run=args.dry_run, abstract=abstract_for)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    print(json.dumps({"job": "display-title", **report, "at": at, "dryRun": args.dry_run}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
