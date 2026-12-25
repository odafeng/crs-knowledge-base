"""Watch Taiwan coverage and approval sources for the drugs on treatment cards (G5 #116, ADR-0022).

python scripts/regulatory_watch.py --database-url URL [--dry-run] [--defer-source-failure]

The cards are the last confirmed state, so nothing else is stored:
- NHI: each card's coverage source names the rule chapter and version it was checked against
  (DurgFileName=9.27._20260501.pdf). The NHI drug list (E41001) links each chapter's current PDF; a newer version, or
  a chapter no longer listed, is a finding.
- TFDA: each card's tfdaNote names its licences. A licence changed after the card's checkedAt, revoked, or gone from
  the open data is a finding, reported with the licence's current indication.

A new NHI chapter version is applied to the cards it affects by nhi_auto_update.py (G14 #344, ADR-0037): the rows
move to the new PDF, and a row whose colorectal coverage changed is rewritten from the new text after checks that do
not trust the model. Only a chapter that cannot be applied that way, and every TFDA finding, becomes a review issue.
Titles carry the chapter and version or the licence and change date, and an issue with the same title in any state is
never opened again. A source that cannot be fetched, or a reply that is not the NHI drug list or the TFDA export (or
names no chapter or no licence at all, or is a TFDA export with no 異動日期 or no 註銷狀態 field), is skipped for this
run (the other still runs) and the job exits 1, so the Cloud Run job-failure alert says so. So is a reply that has none
of the chapters, or none of the licences, the cards cite; one missing only some of them opens an issue for each.
No cards, or no card citing any chapter or licence, fetches nothing and exits 1 even with --defer-source-failure; so
do cards citing chapters whose tfdaNote text, where there is any, names no licence (the note format has changed), and
cards citing licences whose sources, where there are any, link no chapter (the link format has changed).
When some tfdaNote names a licence, the cards whose tfdaNote has text but names none (a tfdaNote that is not a string
counts as such text) are left out of the TFDA check, with one WARNING line naming at most three topic keys.
A cited licence whose records have no 異動日期 (blank or only whitespace) is never reported as changed; it is still
reported when revoked.
A 異動日期 is normalised to YYYY-MM-DD (ROC years, a time, 115年3月1日 too; years 1990 to next year). One that
cannot be read makes the TFDA export unavailable if a card cites its licence; any other is skipped with a WARNING
line, unless more than 1% of the dated records are skipped.
Needs GH_TOKEN and GITHUB_REPOSITORY to open issues, ANTHROPIC_API_KEY
to read amended clauses, and GUTHUB_REVALIDATE_URL/SECRET to refresh the site after a card changes.

Same-day retry (ADR-0057): the 09:00 run passes --defer-source-failure, so an unreachable source is logged as one
WARNING line ({"deferred": true, "failedSources": [...]}) and the job exits 0. A second job runs every day at 12:00,
whether or not 09:00 succeeded, without the flag: it exits 1 if a source is down at noon, so the alert fires whenever
the 12:00 run fails, including after a good morning, and never for a 09:00 failure alone. Running twice
is safe: an applied chapter has moved the cards to the new version, so it is no longer a finding, and issue titles
are deduplicated. Without the flag (manual runs, and until the 12:00 job is deployed) a failed source still exits 1.
ADR-0062 (#602) amends that: without the flag, a run whose failed sources all failed transiently (connection closed,
reset or refused, timeout, DNS failure, HTTP 5xx) logs the same WARNING line without retryAt and exits 0; any other
failed source (HTTP 4xx, a reply that cannot be read) still exits 1.
ADR-0063 (#493): only https URLs on info.nhi.gov.tw and data.fda.gov.tw are fetched, redirects included, up to 50 MB for
a rule PDF and 256 MB for the NHI list or the TFDA export. Anything else is refused at once, without a retry, and is not
transient. A new version's PDF that cannot be downloaded is a failed source too, besides the note in its issue.
"""

import argparse
import csv
import http.client
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import nhi_auto_update
import nhi_rules
from content_store import REGULATORY_WATCH_LOCK, try_run_lock

NHI_LIST = "https://info.nhi.gov.tw/api/iode0000s01/Dataset?rId=A21030000I-E41001-001"
TFDA_LICENCES = "https://data.fda.gov.tw/data/opendata/export/37/json"
ALLOWED_HOSTS = frozenset({"info.nhi.gov.tw", "data.fda.gov.tw"})  # fetch() requests no other, redirects included
MAX_PDF_BYTES = 50 * 1024 * 1024  # a rule PDF; the container has 1 GiB of memory
MAX_EXPORT_BYTES = 256 * 1024 * 1024  # the NHI list (about 97 MB) and the TFDA export
TITLE = "[G5 監測]"
RULE = re.compile(r"DurgFileName=(?P<chapter>\d+(?:\.\d+)*\.)_(?P<version>\d{8})\.pdf")
# "衛部藥輸字第029167號、第028291號": later numbers share the first one's prefix.
LICENCE = re.compile(r"(?P<prefix>衛[署部](?:藥|菌疫)[輸製]字)(?P<numbers>第\d{6}號(?:、第\d{6}號)*)")
# TFDA 異動日期: "2026/03/01", "2026-3-1", "115.03.01" (ROC year); one separator, used twice. ASCII digits only.
# Optionally a time after one space or a T: "2026-03-01T12:30:45.123Z", "115/03/01 08:00", "... +08:00" / "+0800".
CHANGE_DATE = re.compile(
    r"(?P<year>\d{1,4})(?P<sep>[-/.])(?P<month>\d{1,2})(?P=sep)(?P<day>\d{1,2})"
    r"(?:[ T](?P<hour>\d{2}):(?P<minute>\d{2})(?::(?P<second>\d{2})(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?",
    re.ASCII,
)
CHINESE_DATE = re.compile(r"(?P<year>\d{1,4})年(?P<month>\d{1,2})月(?P<day>\d{1,2})日", re.ASCII)  # 115年3月1日
EARLIEST_YEAR = 1990  # a 異動日期 before this, or after next year, is read wrongly ("15/3/1" is ROC 15, 1926)
ATTEMPTS = 3
TIMEOUT = 300  # seconds; the NHI list is about 97 MB
USER_AGENT = "GutHub-regulatory-watch/1.0 (+https://guthub.tw)"
ACCEPT = "text/csv, application/json, application/zip, application/pdf, */*;q=0.8"
RETRY_AT = "12:00 Asia/Taipei"  # the regulatory-watch-retry job, which runs without --defer-source-failure

type Card = tuple[str, dict[str, Any]]  # (topic key, regulatory row)


class SourceUnavailableError(RuntimeError):
    """`transient`: fetch() gave up on an error that may pass by itself (_transient, ADR-0062). False, the default, for
    HTTP 4xx, a URL, redirect or size fetch() refuses, and every reply that was fetched but cannot be read."""

    def __init__(self, message: str, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


@dataclass(frozen=True)
class Finding:
    title: str
    body: str


@dataclass(frozen=True)
class Licence:
    changed: str  # YYYY-MM-DD, the latest change of any record under this number
    revoked: bool
    name: str
    indication: str


class Issues(Protocol):
    def existing_titles(self) -> set[str]: ...
    def create(self, finding: Finding) -> None: ...


# --- sources -------------------------------------------------------------------------------------------------------


def _allowed(url: str, base: str = "") -> bool:
    """Whether `url` (a Location header may be relative to `base`) is https on ALLOWED_HOSTS, with no user:password@."""
    try:
        parts = urllib.parse.urlsplit(urllib.parse.urljoin(base, url))
    except ValueError:  # not a URL, such as an unclosed [ in the host
        return False
    return parts.scheme == "https" and parts.hostname in ALLOWED_HOSTS and "@" not in parts.netloc


class _AllowlistRedirects(urllib.request.HTTPRedirectHandler):
    """Refuses a redirect off the allowlist before it is requested; the error is not an OSError, so fetch() does not
    retry it."""

    def _check(self, req: urllib.request.Request, target: str) -> None:
        if not _allowed(target, base=req.full_url):
            raise SourceUnavailableError(f"{req.full_url}: redirect to {target[:200]!r} is not allowed")

    def http_error_302(self, req, fp, code, msg, headers):
        # urllib answers a redirect to file:, data: and the like with an HTTPError, which fetch() would retry, and
        # never gets to redirect_request.
        if location := headers.get("location"):
            self._check(req, location)
        return super().http_error_302(req, fp, code, msg, headers)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._check(req, newurl)  # the URL urllib is about to request
        fp.close()  # urllib would otherwise read the redirect's own body, with no limit
        return super().redirect_request(req, fp, code, msg, headers, newurl)


urlopen = urllib.request.build_opener(_AllowlistRedirects).open


def fetch(url: str) -> bytes:
    """The body of an https URL on ALLOWED_HOSTS. The NHI list and the TFDA export may have MAX_EXPORT_BYTES, anything
    else (the rule PDFs) MAX_PDF_BYTES. A URL or redirect off the allowlist, or a larger body, is not retried."""
    if not _allowed(url):
        raise SourceUnavailableError(f"{url}: not an https URL on {' or '.join(sorted(ALLOWED_HOSTS))}")
    max_bytes = MAX_EXPORT_BYTES if url in (NHI_LIST, TFDA_LICENCES) else MAX_PDF_BYTES
    # NHI closed the connection without a response from 2026-12-10 (RemoteDisconnected); urllib's default
    # "Python-urllib/3.x" agent is a suspected cause. Name ourselves and the formats we read (CSV, JSON/zip, PDF).
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": ACCEPT})
    for attempt in range(ATTEMPTS):
        try:
            with urlopen(request, timeout=TIMEOUT) as response:
                return _read(response, url, max_bytes)
        except OSError as error:
            if attempt == ATTEMPTS - 1:
                raise SourceUnavailableError(f"{url}: {error}", transient=_transient(error)) from error
            time.sleep(30 * (attempt + 1))
    raise AssertionError("unreachable")


def _read(response: http.client.HTTPResponse, url: str, max_bytes: int) -> bytes:
    declared = response.length  # Content-Length; None when it is missing or not a number, or the body is chunked
    if declared is not None and declared > max_bytes:
        raise SourceUnavailableError(f"{url}: Content-Length {declared} is over the limit of {max_bytes} bytes")
    body = response.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise SourceUnavailableError(f"{url}: reply is over the limit of {max_bytes} bytes")
    if declared is not None and len(body) < declared:
        # read() raises this for a truncated body, read(n) does not; half an NHI list would report chapters as gone.
        raise http.client.IncompleteRead(body, declared - len(body))
    return body


def _transient(error: OSError) -> bool:
    """HTTP 5xx, a timeout, a DNS failure, or a connection closed, reset, refused or aborted by the other end
    (http.client.RemoteDisconnected is a ConnectionResetError). urlopen wraps errors raised while connecting in a
    URLError; its reason is read instead. HTTP 4xx is not transient, and neither is any other OSError (an SSL error, a
    URLError whose reason is text): a failure nobody has classified should alert."""
    if isinstance(error, urllib.error.HTTPError):
        return 500 <= error.code < 600
    if isinstance(error, urllib.error.URLError) and isinstance(error.reason, OSError):
        error = error.reason
    return isinstance(error, TimeoutError | ConnectionError | socket.gaierror)


def rule_versions(nhi_csv: bytes) -> dict[str, tuple[str, str]]:
    """Chapter -> (newest version, its PDF link) across the NHI drug list.

    A reply that is not the list (a JSON error, an HTML page served with 200, bytes that are not UTF-8) has no
    給付規定章節連結 column. It is an unavailable source, not a list from which every card's chapter has gone. So is a
    list in which no row links a chapter (the column left empty, or the link format changed): it would report every
    card's chapter as missing. Column names are compared after strip(), but whole: a column that only contains the
    name is not it."""
    try:
        text = nhi_csv.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise SourceUnavailableError(f"{NHI_LIST}: reply is not UTF-8 ({error})") from error
    reader = csv.DictReader(io.StringIO(text))
    if reader.fieldnames:
        reader.fieldnames = [name.strip() for name in reader.fieldnames]  # rows are keyed by these names too
    if "給付規定章節連結" not in (reader.fieldnames or []):
        raise SourceUnavailableError(f"{NHI_LIST}: reply has no 給付規定章節連結 column, starts {text[:80]!r}")
    newest: dict[str, tuple[str, str]] = {}
    rows = 0
    for item in reader:
        rows += 1
        match = RULE.search(item.get("給付規定章節連結") or "")
        if match and match["version"] > newest.get(match["chapter"], ("", ""))[0]:
            newest[match["chapter"]] = (match["version"], item["給付規定章節連結"])
    if not newest:
        raise SourceUnavailableError(f"{NHI_LIST}: none of {rows} rows links a rule chapter (DurgFileName=…)")
    return newest


def taipei_today() -> date:
    return datetime.now(ZoneInfo("Asia/Taipei")).date()


def licences(
    tfda_export: bytes, cited: set[str] | None = None, today: Callable[[], date] = taipei_today
) -> dict[str, Licence]:
    """Licence number -> latest state. The export is a zip holding one JSON file (or, in tests, the JSON itself).

    A reply that is not a JSON list of objects (an HTML page, "{}", a broken, encrypted or unsupported zip, bytes that
    are not UTF-8) is an unavailable source, as is one that names no licence at all, [] included: either would report
    every card's licence as gone from the open data. So is an export in which no record has a 異動日期 or none has a
    註銷狀態 field (it is "" while a licence is valid): a renamed field would make every licence look unchanged or
    unrevoked. A 異動日期 of only whitespace counts as none.

    Every record's 異動日期 is normalised (_change_date, years up to today().year + 1). One that is there but cannot
    be read makes the export unavailable when its 許可證字號 is in `cited` (None: every record is cited). Any other
    record's is skipped: it counts as no date, so it never replaces a dated record of the same number, and one WARNING
    line on stderr gives the count. More than 1% of the records with a 異動日期 skipped makes the export unavailable."""
    try:
        if tfda_export[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(tfda_export)) as archive:
                tfda_export = archive.read(archive.namelist()[0])
        records = json.loads(tfda_export.decode("utf-8-sig"))
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        IndexError,
        UnicodeDecodeError,
        json.JSONDecodeError,
        RuntimeError,  # an encrypted member
        NotImplementedError,  # an unsupported compression method (a RuntimeError too; named for the reader)
    ) as error:
        raise SourceUnavailableError(f"{TFDA_LICENCES}: reply is not the export ({error})") from error
    if not isinstance(records, list) or not all(isinstance(record, dict) for record in records):
        raise SourceUnavailableError(f"{TFDA_LICENCES}: reply is not a list of records, starts {tfda_export[:80]!r}")
    found: dict[str, Licence] = {}
    latest = today().year + 1
    dated = 0  # records whose 異動日期 is not blank, readable or not
    skipped: list[str] = []
    for record in records:
        value = record.get("異動日期")
        number = record.get("許可證字號") or ""
        changed = _change_date(value, latest)
        dated += changed != ""  # None (unreadable) included
        if changed is None:
            if cited is None or number in cited:
                raise SourceUnavailableError(f"{TFDA_LICENCES}: unreadable 異動日期 {str(value)[:30]!r}")
            skipped.append(str(value)[:30])
            changed = ""
        if number and changed >= found.get(number, Licence("", False, "", "")).changed:
            found[number] = Licence(
                changed, bool(record.get("註銷狀態")), record.get("英文品名") or "", record.get("適應症") or ""
            )
    if not found:
        raise SourceUnavailableError(f"{TFDA_LICENCES}: none of {len(records)} records names a licence (許可證字號)")
    if not dated:
        raise SourceUnavailableError(f"{TFDA_LICENCES}: none of {len(records)} records has a change date (異動日期)")
    if not any("註銷狀態" in record for record in records):
        raise SourceUnavailableError(f"{TFDA_LICENCES}: none of {len(records)} records has a 註銷狀態 field")
    if len(skipped) * 100 > dated:
        raise SourceUnavailableError(
            f"{TFDA_LICENCES}: {len(skipped)} of {dated} records with a 異動日期"
            f" ({100 * len(skipped) / dated:.1f}%, more than 1%) cannot be read"
        )
    if skipped:
        examples = ", ".join(repr(value) for value in skipped[:3])
        print(
            f"WARNING: skipped {len(skipped)} of {dated} TFDA records with an unreadable 異動日期 (e.g. {examples})",
            file=sys.stderr,
        )
    return found


def _change_date(value: object, latest: int) -> str | None:
    """異動日期 as YYYY-MM-DD; "" when absent, None or only whitespace; None when it cannot be read.

    Accepted, after strip(): Y-M-D with one separator (-, / or .) used twice and month and day of one or two digits; a
    4-digit year is Gregorian, a 1- to 3-digit year is ROC (+1911): 2026/3/1 and 115.03.01 are both 2026-03-01. It may
    be followed by one space or a T and a time HH:MM or HH:MM:SS, the seconds with an optional fraction, then an
    optional Z, +08:00 or +0800; the time must exist, and the date is taken as written, with no time-zone conversion.
    Or Y年M月D日 with the same years (115年3月1日, 2026年03月01日), and no time. A whole number, or a string of digits,
    of 8 digits is YYYYMMDD and of 7 digits ROC YYYMMDD (1150301). The date must exist and its year be from
    EARLIEST_YEAR to `latest`. Anything else (another separator, other text around the date, a fractional float, a
    bool, any other type) is unreadable: a date read wrongly would hide a change or report a false one."""
    if value is None:
        return ""
    if isinstance(value, int | float) and not isinstance(value, bool):
        text = str(int(value)) if isinstance(value, int) or value.is_integer() else ""
    elif isinstance(value, str):
        if not (text := value.strip()):
            return ""
    else:
        text = ""
    if match := CHANGE_DATE.fullmatch(text) or CHINESE_DATE.fullmatch(text):
        parts = match.groupdict()
    elif re.fullmatch(r"\d{7,8}", text, re.ASCII):
        parts = {"year": text[:-4], "month": text[-4:-2], "day": text[-2:]}
    else:
        return None
    year = int(parts["year"]) + (1911 if len(parts["year"]) < 4 else 0)
    try:
        changed = datetime(
            year,
            int(parts["month"]),
            int(parts["day"]),
            int(parts.get("hour") or 0),
            int(parts.get("minute") or 0),
            int(parts.get("second") or 0),
        ).date()
    except ValueError:
        return None  # no such day or time
    return changed.isoformat() if EARLIEST_YEAR <= changed.year <= latest else None


# --- findings ------------------------------------------------------------------------------------------------------


def licence_numbers(note: str) -> list[str]:
    return [m["prefix"] + n for m in LICENCE.finditer(note) for n in re.findall(r"第\d{6}號", m["numbers"])]


def _sources(row: dict[str, Any]) -> list[str]:
    """The row's source links; anything in `sources` that is not a string is ignored (nhi_rules.row_sources)."""
    return nhi_rules.row_sources(row)


def _tfda_note(row: dict[str, Any]) -> str | None:
    """The row's tfdaNote as text to read licences from; None when it has none (the field missing or None).

    A value of any other type (a number, a list, a dict, bytes) is a note in a format we cannot read: it comes back as
    a placeholder that is not blank and names no licence, so run() treats it like a note whose format has changed
    instead of crashing, and no licence is read from inside it."""
    note = row.get("tfdaNote")
    if note is None or isinstance(note, str):
        return note
    return f"<{type(note).__name__}>"


def _cited_licences(row: dict[str, Any]) -> list[str]:
    return licence_numbers(_tfda_note(row) or "")


def _cards_list(cards: Iterable[Card]) -> str:
    return "\n".join(f"- {topic}：{row['regimen']}（卡片查核日 {row['checkedAt']}）" for topic, row in cards)


def _clause_report(affected: list[Card], text: str, relevant: list[str] | None = None) -> str:
    """The new version's date for every affected row that names its clause (G12 #167), and the amended clauses that
    mention colorectal cancer or the regimens' drugs (G14 #344): a new clause covers a regimen no row names yet."""
    amended = "\n\n本版修訂、提到大腸直腸癌或卡片藥名的條次：" + "、".join(relevant) if relevant else ""
    lines, changed = [], bool(relevant)
    for _, row in affected:
        if "nhiClause" not in row:
            continue
        try:
            latest = nhi_rules.clause_dates(text, row["nhiClause"])[-1].isoformat()
        except nhi_rules.RuleError as error:
            lines.append(f"- {row['regimen']}：{row['nhiClause']} 在新版找不到（{error}），請人工對照")
            changed = True
            continue
        if latest != row.get("nhiEffective"):
            changed = True
        lines.append(
            f"- {row['regimen']}：{row['nhiClause']} 新版最新日期 {latest}（卡片記錄 {row.get('nhiEffective')}）"
        )
    if not lines:
        return amended
    verdict = "" if changed else "\n\n這些條次的日期都沒有變，這次改版也沒有提到大腸直腸癌或卡片藥名的修訂條次。"
    return "\n\n新版條次日期（自動擷取）：\n" + "\n".join(lines) + amended + verdict


type Apply = Callable[[str, str, tuple[str, str], list[Card], str], None]


def nhi_findings(
    cards: list[Card],
    versions: dict[str, tuple[str, str]],
    read: Callable[[str], str] | None = None,
    apply: Apply | None = None,
) -> list[Finding]:
    """`read` turns a rule PDF link into its text; with it, a new version's finding reports each clause's date.

    `apply(chapter, checked, current, affected, text)` updates the cards itself (G14 #344); a chapter it applies
    raises no finding, and one it refuses (nhi_auto_update.AutoUpdateError) is reported with the reason.

    A list that has none of the chapters the cards cite is an unavailable source, checked before anything is applied;
    a list missing only some of them reports each missing one. Cards citing no chapter raise nothing here (run() stops
    before when none cites a licence either).
    """
    by_chapter: dict[tuple[str, str], list[Card]] = defaultdict(list)
    for card in cards:
        for source in _sources(card[1]):
            if match := RULE.search(source):
                by_chapter[(match["chapter"], match["version"])].append(card)
    cited = sorted({chapter for chapter, _ in by_chapter})
    if cited and not any(chapter in versions for chapter in cited):
        raise SourceUnavailableError(f"{NHI_LIST}: none of the cited chapters {', '.join(cited)} is in the list")
    findings = []
    for (chapter, checked), affected in sorted(by_chapter.items()):
        if chapter not in versions:
            findings.append(
                Finding(
                    f"{TITLE} 健保給付規定 {chapter} 不在健保用藥品項中",
                    f"健保用藥品項（E41001）已沒有任何品項連到給付規定 {chapter}。卡片依據的是 {checked} 版。\n\n"
                    f"受影響的卡片：\n{_cards_list(affected)}\n\n請確認這個章節是否刪除或改號，更新卡片後關閉。",
                )
            )
        elif (current := versions[chapter])[0] > checked:
            report = ""
            text = None
            if read:
                try:
                    text = read(current[1])
                except (OSError, nhi_rules.RuleError, SourceUnavailableError) as error:
                    report = f"\n\n無法讀取新版 PDF 擷取條次日期（{error}），請人工對照。"
            if text is not None and apply is not None:
                try:
                    apply(chapter, checked, current, affected, text)
                    continue
                except nhi_auto_update.NotYetEffectiveError:
                    continue  # applied on the day it takes effect; nothing to report before then
                except nhi_auto_update.AutoUpdateError as error:
                    report = f"\n\n無法自動更新卡片：{error}"
            if text is not None:
                try:
                    regimens = [row["regimen"] for _, row in affected]
                    relevant = list(nhi_auto_update.relevant_clauses(text, chapter, current[0], regimens))
                except nhi_rules.RuleError:
                    relevant = []
                report += _clause_report(affected, text, relevant)
            findings.append(
                Finding(
                    f"{TITLE} 健保給付規定 {chapter} 有新版 {current[0]}",
                    f"卡片依據 {checked} 版，健保用藥品項現在連到 {current[0]} 版：\n{current[1]}\n\n"
                    f"受影響的卡片：\n{_cards_list(affected)}{report}\n\n"
                    "請對照新舊條文，更新卡片的 nhiNote、來源連結與查核日後關閉；"
                    "nhiEffective 用 `python scripts/nhi_rules.py --write` 重新擷取。卡片不會自動修改。",
                )
            )
    return findings


def tfda_findings(cards: list[Card], found: dict[str, Licence]) -> list[Finding]:
    """An export that has none of the licences the cards cite is an unavailable source; one missing only some of them
    reports each missing one. Cards citing no licence raise nothing here (run() stops before when none cites a chapter
    either)."""
    by_licence: dict[str, list[Card]] = defaultdict(list)
    for card in cards:
        for number in _cited_licences(card[1]):
            by_licence[number].append(card)
    if by_licence and not any(number in found for number in by_licence):
        raise SourceUnavailableError(
            f"{TFDA_LICENCES}: none of the cited licences {', '.join(sorted(by_licence))} is in the export"
        )
    findings = []
    for number, affected in sorted(by_licence.items()):
        licence = found.get(number)
        if licence is None or licence.revoked:
            findings.append(
                Finding(
                    f"{TITLE} TFDA 許可證 {number} 已註銷或不在清單中",
                    f"TFDA 未註銷藥品許可證開放資料中，{number} 已標示註銷或查無資料。\n\n"
                    f"受影響的卡片：\n{_cards_list(affected)}\n\n請確認後更新卡片的 tfda 欄位與 tfdaNote。",
                )
            )
            continue
        stale = [card for card in affected if licence.changed > card[1]["checkedAt"]]
        if stale:
            findings.append(
                Finding(
                    f"{TITLE} TFDA 許可證 {number} 於 {licence.changed} 異動",
                    f"{licence.name}（{number}）的許可證資料在 {licence.changed} 異動，晚於下列卡片的查核日。"
                    "異動不一定是適應症，請對照下方目前的適應症全文：\n\n"
                    f"> {licence.indication.replace(chr(10), chr(10) + '> ')}\n\n"
                    f"受影響的卡片：\n{_cards_list(stale)}\n\n確認後更新卡片的 tfdaNote 與查核日再關閉。",
                )
            )
    return findings


# --- run -----------------------------------------------------------------------------------------------------------


def run(
    cards: list[Card],
    get: Callable[[str], bytes],
    issues: Issues,
    apply: Apply | None = None,
    defer_source_failure: bool = False,
    today: Callable[[], date] = taipei_today,
) -> int:
    """Exit status: 1 when a source could not be fetched, unless a retry later the same day will try again
    (`defer_source_failure`), in which case a deferred warning is logged and the run succeeds. Without the flag, a run
    whose failed sources are all transient (SourceUnavailableError.transient) logs the warning without retryAt and
    succeeds too (ADR-0062). A rule PDF that could not be downloaded is a failed source as well, listed by its link; one
    that was downloaded but cannot be parsed is not (ADR-0063).

    No cards, or cards of which none cites an NHI chapter or a TFDA licence, is a configuration or data error (an
    empty database, a changed query or row format), not a source failure: the run fetches nothing and exits 1, with or
    without `defer_source_failure`. So is cards that cite chapters while no tfdaNote yields a licence although some
    tfdaNote has text: the note format, or LICENCE, has changed, and the TFDA side would silently check nothing.
    Chapter-citing cards whose tfdaNote is missing or blank everywhere still run. The same holds the other way: cards
    that cite licences while no source yields a chapter although some card has a source that is not blank (the link
    format, or RULE, has changed) stop the run; licence-citing cards whose sources are missing or blank everywhere
    still run. nhi_findings and tfda_findings themselves accept cards that cite nothing.

    When some card's tfdaNote does yield a licence, the cards whose tfdaNote has text (or is not a string at all, see
    _tfda_note) but yields none are left out of the TFDA comparison: the run goes on as usual, and one WARNING line on
    stderr gives their count and at most three of their topic keys, never the note itself. A tfdaNote that is missing,
    None or blank is not counted.

    Only the licences the cards cite must have a readable 異動日期 (licences()); `today` bounds the years read."""
    cites_chapter = any(RULE.search(s) for _, r in cards for s in _sources(r))
    cited = {number for _, r in cards for number in _cited_licences(r)}
    cites_licence = bool(cited)
    if not cites_chapter and not cites_licence:
        print(f"no card cites a NHI chapter or a TFDA licence ({len(cards)} cards loaded)", file=sys.stderr)
        return 1
    noted = sum(1 for _, r in cards if (_tfda_note(r) or "").strip())
    if cites_chapter and not cites_licence and noted:
        print(
            "cards cite NHI chapters but none of their tfdaNote text holds a TFDA licence number"
            f" ({noted} cards with a tfdaNote)",
            file=sys.stderr,
        )
        return 1
    sourced = sum(1 for _, r in cards if any(s.strip() for s in _sources(r)))
    if cites_licence and not cites_chapter and sourced:
        print(
            "cards cite TFDA licences but none of their sources holds an NHI chapter link"
            f" ({sourced} cards with sources)",
            file=sys.stderr,
        )
        return 1
    unread = [topic for topic, r in cards if (_tfda_note(r) or "").strip() and not _cited_licences(r)]
    if cites_licence and unread:
        print(
            f"WARNING: {len(unread)} of {len(cards)} cards have a tfdaNote that names no TFDA licence"
            f" (e.g. {', '.join(list(dict.fromkeys(unread))[:3])})",
            file=sys.stderr,
        )
    findings: list[Finding] = []
    failed: list[str] = []
    persistent = False  # some failed source is not transient
    applied: list[str] = []

    def counted(chapter: str, checked: str, current: tuple[str, str], affected: list[Card], text: str) -> None:
        assert apply is not None
        apply(chapter, checked, current, affected, text)
        applied.append(f"{chapter}{current[0]}")

    def unavailable(url: str, error: SourceUnavailableError) -> None:
        nonlocal persistent
        print(f"source unavailable: {error}", file=sys.stderr)
        if url not in failed:  # cards on two old versions of a chapter read the same new PDF twice
            failed.append(url)
        persistent = persistent or not error.transient

    def read(link: str) -> str:
        try:
            pdf = get(link)
        except SourceUnavailableError as error:
            unavailable(link, error)
            raise  # nhi_findings notes it in the finding
        return nhi_rules.pdf_text(pdf)

    for url, check in (
        (NHI_LIST, lambda data: nhi_findings(cards, rule_versions(data), read, counted if apply else None)),
        (TFDA_LICENCES, lambda data: tfda_findings(cards, licences(data, cited, today))),
    ):
        try:
            findings += check(get(url))
        except SourceUnavailableError as error:
            unavailable(url, error)
    existing = issues.existing_titles()
    new = [finding for finding in findings if finding.title not in existing]
    for finding in new:
        issues.create(finding)
    print(
        json.dumps(
            {
                "job": "regulatory-watch",
                "findings": len(findings),
                "opened": len(new),
                "autoUpdated": applied,
                "failedSources": failed,
            }
        )
    )
    if failed and defer_source_failure:
        # Cloud Logging reads `severity`; the job still succeeds, so the job-failure alert waits for the retry.
        print(
            json.dumps(
                {
                    "job": "regulatory-watch",
                    "severity": "WARNING",
                    "deferred": True,
                    "failedSources": failed,
                    "retryAt": RETRY_AT,
                }
            )
        )
        return 0
    if failed and not persistent:
        # No later run today; the next is tomorrow's 09:00. Only a failure that is not transient alerts (ADR-0062).
        print(json.dumps({"job": "regulatory-watch", "severity": "WARNING", "deferred": True, "failedSources": failed}))
        return 0
    return 1 if failed else 0


class GitHubIssues:
    """Issues through the gh CLI, as the other Paper Watch jobs do."""

    def __init__(self, repo: str, dry_run: bool) -> None:
        self.repo, self.dry_run = repo, dry_run

    def _gh(self, *args: str) -> str:
        return subprocess.run(["gh", *args, "--repo", self.repo], check=True, capture_output=True, text=True).stdout

    def existing_titles(self) -> set[str]:
        out = self._gh("issue", "list", "--state", "all", "--search", f'"{TITLE}" in:title', "--limit", "500",
                       "--json", "title")  # fmt: skip
        return {item["title"] for item in json.loads(out)}

    def create(self, finding: Finding) -> None:
        if self.dry_run:
            print(f"[dry run] {finding.title}")
            return
        self._gh("issue", "create", "--title", finding.title, "--body", finding.body)


def load_cards(url: str) -> list[Card]:
    import psycopg

    with psycopg.connect(url) as conn:
        rows = conn.execute(
            "select t.key, r from app.topics t, jsonb_array_elements(t.standard_of_care) c,"
            " jsonb_array_elements(coalesce(c->'regulatory', '[]')) r order by t.key"
        ).fetchall()
    return [(key, row) for key, row in rows]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get("GUTHUB_CONTENT_DATABASE_URL"))
    parser.add_argument(
        "--dry-run", action="store_true", help="list findings and card updates without opening issues or writing"
    )
    parser.add_argument(
        "--defer-source-failure",
        action="store_true",
        help=f"a retry runs later the same day ({RETRY_AT}): log an unreachable source as a deferred warning and"
        " exit 0 instead of 1",
    )
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or GUTHUB_CONTENT_DATABASE_URL is required")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo:
        parser.error("GITHUB_REPOSITORY is required")
    # A Scheduler retry can start while the first execution still runs, and 09:00 and 12:00 share the key (#571).
    with try_run_lock(args.database_url, REGULATORY_WATCH_LOCK) as acquired:
        if acquired is False:
            print(json.dumps({"job": "regulatory-watch", "skipped": "another regulatory-watch execution is running"}))
            return 0
        return run(
            load_cards(args.database_url),
            fetch,
            GitHubIssues(repo, args.dry_run),
            card_updater(args),
            defer_source_failure=args.defer_source_failure,
        )


def card_updater(args: argparse.Namespace) -> Apply:
    """Apply a new NHI chapter version to the cards (G14 #344, ADR-0037), then refresh the site's cache.

    Without ANTHROPIC_API_KEY only chapters that need no reading are applied; the rest become issues.
    """
    decide = None
    if os.environ.get("ANTHROPIC_API_KEY"):
        import anthropic

        decide = nhi_auto_update.anthropic_decider(anthropic.Anthropic())

    def apply(chapter: str, checked: str, current: tuple[str, str], affected: list[Card], text: str) -> None:
        today = taipei_today()
        updates, relevant = nhi_auto_update.plan(chapter, checked, current, text, affected, decide, today)
        summary = {"chapter": chapter, "version": current[0], "relevant": list(relevant),
                   "rows": [{"topic": t, **{k: r.get(k) for k in ("regimen", "nhi", "nhiClause", "nhiEffective")}}
                            for t, r in updates]}  # fmt: skip
        if args.dry_run:
            print(json.dumps({"dryRunUpdate": summary}, ensure_ascii=False))
            return
        import psycopg

        from revalidate_site import revalidate_site

        with psycopg.connect(args.database_url) as conn:
            nhi_auto_update.write(conn, updates)
            try:
                # News is a bonus: a failure here must not undo or hide the card update that already committed.
                summary["newsCandidate"] = nhi_auto_update.news_candidate(
                    conn, chapter, current, affected, updates, today
                )
            except Exception as error:
                summary["newsCandidateError"] = f"{type(error).__name__}: {error}"[:300]
        print(json.dumps({"autoUpdate": summary}, ensure_ascii=False))
        revalidate_site()

    return apply


if __name__ == "__main__":
    sys.exit(main())
