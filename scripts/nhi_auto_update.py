"""Apply a new NHI rule chapter version to the treatment cards it affects, without a person (G14 #344, ADR-0037).

regulatory_watch.py finds that a chapter a card cites has a newer PDF. This module decides what that means for each
card row and returns the rows to write:

1. The clauses amended in this version are found by their dates (nhi_rules.amended_clauses). Only those that mention
   colorectal cancer or one of the affected regimens' drugs are relevant.
2. No relevant clause, and every row's own clause still has the same latest date: the rows only move to the new PDF,
   version label and check date. No model is called.
3. Otherwise the model reads the new chapter and the relevant clauses and returns each row's new state. Every update
   must pass checks that do not trust the model: the quoted text is in the clause it names, the clause exists in the
   new PDF, every drug in the regimen appears in that clause, the effective date is read from the PDF by code, and a
   row never loses coverage this way. One failed check rejects the whole chapter, which is then reported as an issue.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Callable
from datetime import date
from typing import Any

import nhi_rules

RELEVANT = re.compile(r"大腸|直腸|結腸|colorectal|\bCRC\b", re.IGNORECASE)
DRUG = re.compile(r"\b[a-z]{4,}(?:mab|ib|cept)\b")  # nivolumab, encorafenib, sotorasib, aflibercept
STATUSES = ("covered", "conditional", "none")

type Card = tuple[str, dict[str, Any]]  # (topic key, regulatory row)
type Decider = Callable[[str, dict[str, Any]], dict[str, Any]]


class AutoUpdateError(ValueError):
    """The chapter cannot be applied without a person; the message says why."""


class NotYetEffectiveError(Exception):
    """The new version takes effect after today. NHI publishes some versions ahead; the card waits for the day."""


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).lower()


def drugs(regimen: str) -> list[str]:
    return DRUG.findall(regimen.lower())


def label(version: str) -> str:
    return f"（{nhi_rules.roc(version)} 版）"


def _moved(row: dict[str, Any], chapter: str, checked: str, current: tuple[str, str], today: date) -> dict[str, Any]:
    """The row cited against the new PDF: link, version label and check date. Coverage fields untouched.

    Only string links are replaced; anything else in `sources` is kept as it is, and a `sources` that is not a list
    (missing, None, a string, a dict) is left unchanged. Likewise only a string `nhiNote` gets the new label; any other
    value is kept as it is."""
    old_pdf = f"DurgFileName={chapter}_{checked}.pdf"
    moved = dict(row)
    sources = row.get("sources")
    if isinstance(sources, list):
        moved["sources"] = [current[1] if isinstance(s, str) and old_pdf in s else s for s in sources]
    note = row.get("nhiNote")
    if isinstance(note, str):
        moved["nhiNote"] = note.replace(label(checked), label(current[0]))
    moved["checkedAt"] = today.isoformat()
    return moved


RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["rows"],
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["regimen", "change", "nhi", "nhiClause", "nhiNote", "quote"],
                "properties": {
                    "regimen": {"type": "string"},
                    "change": {"type": "string", "enum": ["none", "update"]},
                    "nhi": {"type": "string", "enum": list(STATUSES)},
                    "nhiClause": {"type": "string"},
                    "nhiNote": {"type": "string"},
                    "quote": {"type": "string"},
                },
            },
        }
    },
}


def prompt(chapter: str, version: str, text: str, relevant: dict[str, str], rows: list[dict[str, Any]]) -> str:
    current = [{k: row.get(k, "") for k in ("regimen", "nhi", "nhiClause", "nhiNote")} for row in rows]
    amended = "\n\n".join(f"[{name}]\n{body}" for name, body in relevant.items())
    prefix = f"給付規定 {chapter[:-1]}{label(version)}"
    return f"""你在更新大腸直腸癌治療卡片上的健保給付欄位。健保給付規定 {chapter} 出了 {nhi_rules.roc(version)} 新版。

卡片目前的給付欄位（每列一個治療方案）：
{json.dumps(current, ensure_ascii=False, indent=1)}

這一版修訂、且提到大腸直腸癌或上述藥名的條次：
{amended}

新版全文：
{text}

對卡片上的每一列各回覆一筆，regimen 照抄：
- 這一版沒有改變該方案在大腸直腸癌的給付：change 為 "none"，其他欄位照抄目前的值，quote 留空。
- 有改變：change 為 "update"，並填
  - nhi：covered（無條件給付）、conditional（有條件給付，例如限特定病人、須事前審查）或 none。
  - nhiClause：給付該方案用於大腸直腸癌的條次，格式如 "9.69 2.(12)"。
  - nhiNote：以「{prefix}」開頭，接條次與冒號，用一兩句話寫出給付範圍與主要限制，只寫條文裡有的內容。
  - quote：從該條次逐字複製、能證明這個給付的一段原文。
只看大腸直腸癌：其他癌別的修訂不算改變。"""


def _decided(answer: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    by_regimen = {str(item.get("regimen")): item for item in answer.get("rows", []) if isinstance(item, dict)}
    expected = {row["regimen"] for row in rows}
    if set(by_regimen) != expected:
        raise AutoUpdateError(f"模型回覆的方案與卡片不符：{sorted(set(by_regimen) ^ expected)}")
    return by_regimen


def _checked_update(row: dict[str, Any], item: dict[str, Any], chapter: str, version: str, text: str) -> dict[str, Any]:
    regimen = row["regimen"]
    if item.get("nhi") not in STATUSES:
        raise AutoUpdateError(f"{regimen}：給付狀態 {item.get('nhi')!r} 不在允許值內")
    if item["nhi"] == "none":
        raise AutoUpdateError(f"{regimen}：自動更新不會把給付改成未給付，請人工確認")
    clause = str(item.get("nhiClause", "")).strip()
    if clause.split(" ")[0] != chapter[:-1]:
        raise AutoUpdateError(f"{regimen}：條次 {clause!r} 不屬於 {chapter}")
    try:
        body = nhi_rules.clause_text(text, clause)
        effective = nhi_rules.clause_dates(text, clause)[-1]
    except nhi_rules.RuleError as error:
        raise AutoUpdateError(f"{regimen}：新版找不到條次 {clause}（{error}）") from error
    quote = str(item.get("quote", ""))
    if len(_norm(quote)) < 10 or _norm(quote) not in _norm(body):
        raise AutoUpdateError(f"{regimen}：引用的原文不在條次 {clause} 裡")
    missing = [d for d in drugs(regimen) if d not in _norm(body)]
    if missing:
        raise AutoUpdateError(f"{regimen}：條次 {clause} 沒有提到 {', '.join(missing)}")
    note = str(item.get("nhiNote", "")).strip()
    prefix = f"給付規定 {chapter[:-1]}{label(version)}"
    if not note.startswith(prefix):
        raise AutoUpdateError(f"{regimen}：說明沒有以「{prefix}」開頭")
    return {"nhi": item["nhi"], "nhiClause": clause, "nhiEffective": effective.isoformat(), "nhiNote": note}


def relevant_clauses(text: str, chapter: str, version: str, regimens: list[str]) -> dict[str, str]:
    """Clauses amended in `version` that mention colorectal cancer or a drug of one of the regimens."""
    names = {d for regimen in regimens for d in drugs(regimen)}
    on = date(int(version[:4]), int(version[4:6]), int(version[6:]))
    amended = nhi_rules.amended_clauses(text, chapter.rstrip("."), on)
    return {k: v for k, v in amended.items() if RELEVANT.search(v) or any(d in _norm(v) for d in names)}


def plan(
    chapter: str,
    checked: str,
    current: tuple[str, str],
    text: str,
    affected: list[Card],
    decide: Decider | None,
    today: date,
) -> tuple[list[Card], dict[str, str]]:
    """The affected rows as they should be under the new version, and the relevant amended clauses.

    `chapter` keeps the trailing dot of the PDF name ("9.69."). Raises AutoUpdateError when a person must decide.
    """
    version = current[0]
    if version > today.strftime("%Y%m%d"):
        raise NotYetEffectiveError(f"{chapter}{version}")
    regimens = [row["regimen"] for _, row in affected]
    if len(set(regimens)) != len(regimens):
        raise AutoUpdateError("同一章節有重複的方案名稱，無法對應")
    try:
        relevant = relevant_clauses(text, chapter, version, regimens)
    except nhi_rules.RuleError as error:
        raise AutoUpdateError(f"無法解析新版條文（{error}）") from error

    moved = [(topic, _moved(row, chapter, checked, current, today)) for topic, row in affected]
    for _, row in moved:
        if "nhiClause" in row:
            try:
                latest = nhi_rules.clause_dates(text, row["nhiClause"])[-1].isoformat()
            except nhi_rules.RuleError as error:
                raise AutoUpdateError(f"{row['regimen']}：條次 {row['nhiClause']} 在新版找不到（{error}）") from error
            if latest != row.get("nhiEffective") and not relevant:
                raise AutoUpdateError(f"{row['regimen']}：條次 {row['nhiClause']} 日期改為 {latest}，但找不到修訂內容")
    if not relevant:
        return moved, relevant
    if decide is None:
        raise AutoUpdateError("有相關的修訂條次，但沒有設定模型")

    rows = [row for _, row in moved]
    decided = _decided(decide(prompt(chapter, version, text, relevant, rows), RESPONSE_SCHEMA), rows)
    result: list[Card] = []
    for topic, row in moved:
        item = decided[row["regimen"]]
        if item.get("change") == "update":
            row = row | _checked_update(row, item, chapter, version, text)
        elif "nhiClause" in row:
            latest = nhi_rules.clause_dates(text, row["nhiClause"])[-1].isoformat()
            if latest != row.get("nhiEffective"):
                raise AutoUpdateError(f"{row['regimen']}：條次日期改為 {latest}，模型卻判斷沒有改變")
        result.append((topic, row))
    return result, relevant


def write(conn: Any, updates: list[Card]) -> int:
    """Replace each updated row, found by topic and regimen, in app.topics.standard_of_care. One transaction."""
    from psycopg.types.json import Jsonb

    by_topic: dict[str, dict[str, dict[str, Any]]] = {}
    for topic, row in updates:
        by_topic.setdefault(topic, {})[row["regimen"]] = row
    written = 0
    with conn.transaction():
        for topic, rows in by_topic.items():
            found = conn.execute(
                "select standard_of_care from app.topics where key = %s for update", (topic,)
            ).fetchone()
            if not found:
                raise AutoUpdateError(f"找不到主題 {topic}")
            cards = found[0]
            for card in cards:
                for i, row in enumerate(card.get("regulatory") or []):
                    if row.get("regimen") in rows:
                        card["regulatory"][i] = rows[row["regimen"]]
                        written += 1
            conn.execute("update app.topics set standard_of_care = %s where key = %s", (Jsonb(cards), topic))
    if written != len(updates):
        raise AutoUpdateError(f"預期更新 {len(updates)} 列，實際找到 {written} 列")
    return written


STATUS_WORDS = {"covered": "給付", "conditional": "有條件給付", "none": "不給付", "unknown": "未確認"}


def news_candidate(
    conn: Any, chapter: str, current: tuple[str, str], before: list[Card], updates: list[Card], today: date
) -> str | None:
    """Queue a Newsroom candidate for a coverage change the cards just took (N15 #345). A version that only moved the
    PDF link and check date is not news. The Newsroom drafts it from the PDF text on its next run."""
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from newsroom.sources import canonicalize_url, make_dedup_key, sync_source_registry

    old = {(topic, row["regimen"]): row for topic, row in before}
    changes = [
        row
        for topic, row in updates
        if (prev := old.get((topic, row["regimen"]))) is not None
        and (prev.get("nhi"), prev.get("nhiClause")) != (row.get("nhi"), row.get("nhiClause"))
    ]
    if not changes:
        return None
    version, link = current
    effective = f"{version[:4]}-{version[4:6]}-{version[6:]}"
    what = "、".join(f"{row['regimen']}改為{STATUS_WORDS.get(row['nhi'], row['nhi'])}" for row in changes)
    canon = canonicalize_url(link)
    key = make_dedup_key(canonical_url=canon, event_type="regulatory", milestone_stage="nhi_clause_update")
    with conn.transaction():
        sync_source_registry(conn)
        _insert_candidate(conn, chapter, version, key, canon, what, today, effective, changes)
    return key


def _insert_candidate(
    conn: Any, chapter: str, version: str, key: str, canon: str, what: str, today: date, effective: str,
    changes: list[dict[str, Any]],
) -> None:  # fmt: skip
    from psycopg.types.json import Jsonb

    conn.execute(
        "insert into app.news_candidates (source_id, external_id, dedup_key, canonical_url, title, event_type,"
        " published_at, event_date, effective_date, primary_domain_hint, raw_metadata)"
        " values ('tw-nhi-tfda', %s, %s, %s, %s, 'regulatory', %s, %s, %s, 'colorectal-oncology', %s)"
        " on conflict (dedup_key) do nothing",
        (
            f"nhi:{chapter.rstrip('.')}:{version}",
            key,
            canon,
            f"健保藥品給付規定 {chapter.rstrip('.')}（{nhi_rules.roc(version)} 生效）：{what}"[:500],
            today,
            effective,
            effective,
            Jsonb(
                {
                    "geography": "taiwan",
                    "evidence_status": "approved",
                    "source_id": "tw-nhi-tfda",
                    "clauses": sorted({str(row["nhiClause"]) for row in changes if row.get("nhiClause")}),
                }
            ),
        ),
    )


def anthropic_decider(client: Any) -> Decider:
    """The Paper Watch model, answering in the given JSON schema. A refusal or cut-off answer decides nothing."""
    from config import CLASSIFY_EFFORT, CLASSIFY_MODEL, FALLBACK_BETA

    def decide(text: str, schema: dict[str, Any]) -> dict[str, Any]:
        import anthropic

        try:
            response = client.beta.messages.create(
                model=CLASSIFY_MODEL,
                max_tokens=16000,
                output_config={"effort": CLASSIFY_EFFORT, "format": {"type": "json_schema", "schema": schema}},
                messages=[{"role": "user", "content": text}],
                betas=[FALLBACK_BETA],
                fallbacks="default",
            )
        except anthropic.APIError as error:
            raise AutoUpdateError(f"模型呼叫失敗（{error.__class__.__name__}）") from error
        usage = getattr(response, "usage", None)
        print(json.dumps({"job": "regulatory-watch", "model": getattr(response, "model", CLASSIFY_MODEL),
                          "input_tokens": getattr(usage, "input_tokens", None),
                          "output_tokens": getattr(usage, "output_tokens", None)}))  # fmt: skip
        if getattr(response, "stop_reason", None) != "end_turn":
            raise AutoUpdateError(f"模型沒有完成回覆（{getattr(response, 'stop_reason', None)}）")
        body = next((b.text for b in response.content if getattr(b, "type", None) == "text"), "")
        try:
            return json.loads(body)
        except json.JSONDecodeError as error:
            raise AutoUpdateError("模型回覆不是 JSON") from error

    return decide
