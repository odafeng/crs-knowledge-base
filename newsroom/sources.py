"""Direct Newsroom Source Registry, SSRF-hardened HTTP collector, and deterministic deduplicator (N2 #287, ADR-0031).

Initial 6 direct sources (locked in ADR-0031):
1. tw-nhi-tfda         — Taiwan NHI & TFDA (reuses scripts/regulatory_watch.py findings + announcement feeds)
2. fda-oncology        — FDA drug and press-release feeds (strictly filtered to colorectal / anal cancer)
3. ascrs-escp          — ASCRS / ESCP clinical guidelines & society updates
4. clinicaltrials-gov  — ClinicalTrials.gov API v2 (distinguishes substantive milestones from routine edits)
5. tw-crs-society      — Taiwan Society of Colon and Rectal Surgeons (crs.org.tw)
6. eras-esge           — ERAS Society & ESGE (perioperative care, nutrition, and endoscopy)

Added for colorectal news the six missed (N16):
7.  onclive / cancernetwork / targetedonc — oncology trade news (FDA designations, approvals, trial readouts), kept only
    when the item names colorectal, colon, rectal or anal cancer. Secondary reporting: press_release evidence ceiling.
8.  prnewswire-health  — PR Newswire health releases, same colorectal filter. Company claims: press_release ceiling.
9.  journals-online-first — Crossref works registered in the last days for NEJM, Lancet, Lancet Oncol, Lancet
    Gastroenterol Hepatol, JCO, Nature Medicine, Annals of Oncology and JAMA Oncology, colorectal only, research only.
GlobeNewswire answers 403 to every automated request (RSS included), so it is not polled; its colorectal releases
reach the trade news above within hours.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import json
import logging
import re
import socket
import ssl
import time
import urllib.parse
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime
from html import escape, unescape
from typing import Any

from newsroom.xml_guard import safe_fromstring

logger = logging.getLogger(__name__)

MAX_RESPONSE_BYTES = 2 * 1024 * 1024  # 2 MiB hard response cap
MAX_REDIRECTS = 5
DEFAULT_TIMEOUT = 15.0
_TRACKING_PARAMS = frozenset({"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid"})
_CRC_RE = re.compile(
    r"\b(colorectal|colon cancer|rectal cancer|anal cancer|mcrc|crc|dmmr|msi-h|braf v600e|kras g12c)\b"
    r"|大腸直腸|結直腸|直腸癌|結腸癌|肛門癌",
    re.IGNORECASE,
)
_PERIO_RE = re.compile(r"\b(eras|enhanced recovery|prehabilitation|nutrition|anastomotic|stoma)\b", re.IGNORECASE)
_ENDO_RE = re.compile(r"\b(colonoscopy|esd|emr|eftr|polypectomy|endoscop)\b", re.IGNORECASE)
_NCT_RE = re.compile(r"\b(NCT\d{8})\b", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s<>\"']+)", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
# fda.gov answered 401 to most polls from Cloud Run while the bare "GutHub-Newsroom/1.0" agent was sent (N16). Send the
# agent string crawlers use, still naming GutHub and a contact URL, and a feed reader's Accept headers; a feed that is
# refused anyway is read from its archived copy (fetch_feed).
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; GutHub-Newsroom/1.0; +https://guthub.tw)",
    # HTML first: doi.org answers a feed-first Accept with Crossref metadata (406) instead of the article.
    "Accept": "text/html, application/xhtml+xml, application/rss+xml, application/xml;q=0.9, */*;q=0.8",
    "Accept-Language": "en-US,en;q=0.8,zh-TW;q=0.6",
}


class SSRFFetchError(ValueError):
    """Raised when a URL or any redirect target violates HTTPS or private-network SSRF rules."""


class ResponseTooLargeError(ValueError):
    """Raised when an upstream HTTP response exceeds max_bytes."""


class UpstreamHTTPError(RuntimeError):
    """Raised for a final 4xx answer (and 5xx outside the retried set), carrying the status."""

    def __init__(self, status: int, url: str) -> None:
        super().__init__(f"HTTP {status} from {url}")
        self.status = status


@dataclass(frozen=True)
class SourceDefinition:
    id: str
    name: str
    source_type: str  # regulatory | society | trial_registry | guideline | journal | intake_repo | news | press_release
    base_url: str
    terms_reviewed_at: str  # YYYY-MM-DD
    poll_interval_minutes: int
    trust_tier: str  # tier1 | tier2 | tier3
    enabled: bool = False
    default_domains: tuple[str, ...] = ()
    geography: str = "global"
    # More feeds read as the same source; the source fails only when every one of them fails.
    extra_urls: tuple[str, ...] = ()


INITIAL_SOURCES: tuple[SourceDefinition, ...] = (
    SourceDefinition(
        id="tw-nhi-tfda",
        name="台灣健保署與食藥署（NHI / TFDA）",
        source_type="regulatory",
        base_url="https://info.nhi.gov.tw/api/iode0000s01/Dataset?rId=A21030000I-E41001-001",
        terms_reviewed_at="2026-11-27",
        poll_interval_minutes=720,
        trust_tier="tier1",
        # Not polled here: the regulatory watch job writes a candidate when it applies a new rule version (N15).
        enabled=False,
        default_domains=("colorectal-oncology",),
        geography="taiwan",
    ),
    SourceDefinition(
        id="fda-oncology",
        name="US FDA Oncology Approvals",
        source_type="regulatory",
        base_url="https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/drugs/rss.xml",
        terms_reviewed_at="2026-12-04",
        poll_interval_minutes=360,
        trust_tier="tier1",
        enabled=True,
        default_domains=("colorectal-oncology",),
        geography="us",
        # Approvals such as Bacfenssi (2026-11-24) were announced as press releases, not in the drugs feed.
        extra_urls=("https://www.fda.gov/about-fda/contact-fda/stay-informed/rss-feeds/press-releases/rss.xml",),
    ),
    SourceDefinition(
        id="ascrs-escp",
        name="ASCRS News",
        source_type="society",
        # The guideline page moved (404 on 2026-12-01); the news page lists new guidelines and statements.
        base_url="https://fascrs.org/Web/Web/About/News/News.aspx?hkey=42b0d20c-5761-4127-8824-e5c4ca208603",
        terms_reviewed_at="2026-12-01",
        poll_interval_minutes=720,
        trust_tier="tier1",
        enabled=True,
        default_domains=("minimally-invasive-surgery", "colorectal-oncology"),
        geography="global",
    ),
    SourceDefinition(
        id="clinicaltrials-gov",
        name="ClinicalTrials.gov API v2 (CRS)",
        source_type="trial_registry",
        base_url="https://clinicaltrials.gov/api/v2/studies?query.cond=colorectal+cancer&sort=LastUpdatePostDate:desc&pageSize=20",
        terms_reviewed_at="2026-11-27",
        poll_interval_minutes=720,
        trust_tier="tier1",
        enabled=True,
        default_domains=("colorectal-oncology",),
        geography="global",
    ),
    SourceDefinition(
        id="tw-crs-society",
        name="中華民國大腸直腸外科醫學會（TSCRS）",
        source_type="society",
        # The list is drawn by script from data in a page-*.js file; parse_tscrs_news reads it.
        base_url="https://www.crs.org.tw/zh-tw/news/list",
        terms_reviewed_at="2026-12-01",
        poll_interval_minutes=720,
        trust_tier="tier1",
        enabled=True,
        default_domains=("colorectal-oncology", "minimally-invasive-surgery"),
        geography="taiwan",
    ),
    SourceDefinition(
        id="eras-esge",
        name="ERAS Society / ESGE Guidelines",
        source_type="guideline",
        base_url="https://erassociety.org/guidelines/",
        terms_reviewed_at="2026-11-27",
        poll_interval_minutes=1440,
        trust_tier="tier1",
        enabled=True,
        default_domains=("perioperative-care-nutrition", "endoscopy"),
        geography="eu",
    ),
    SourceDefinition(
        id="onclive",
        name="OncLive（腸胃道腫瘤新聞）",
        source_type="news",
        base_url="https://www.onclive.com/rss.xml",
        terms_reviewed_at="2026-12-04",
        poll_interval_minutes=360,
        trust_tier="tier2",
        enabled=True,
        default_domains=("colorectal-oncology",),
    ),
    SourceDefinition(
        id="cancernetwork",
        name="CancerNetwork（腸胃道腫瘤新聞）",
        source_type="news",
        base_url="https://www.cancernetwork.com/rss.xml",
        terms_reviewed_at="2026-12-04",
        poll_interval_minutes=360,
        trust_tier="tier2",
        enabled=True,
        default_domains=("colorectal-oncology",),
    ),
    SourceDefinition(
        id="targetedonc",
        name="Targeted Oncology（腸胃道腫瘤新聞）",
        source_type="news",
        base_url="https://www.targetedonc.com/rss.xml",
        terms_reviewed_at="2026-12-04",
        poll_interval_minutes=360,
        trust_tier="tier2",
        enabled=True,
        default_domains=("colorectal-oncology",),
    ),
    SourceDefinition(
        id="prnewswire-health",
        name="PR Newswire Health（腫瘤新聞稿）",
        source_type="press_release",
        base_url="https://www.prnewswire.com/rss/health-latest-news/health-latest-news-list.rss",
        terms_reviewed_at="2026-12-04",
        poll_interval_minutes=360,
        trust_tier="tier3",
        enabled=True,
        default_domains=("colorectal-oncology",),
    ),
    SourceDefinition(
        id="journals-online-first",
        name="期刊線上搶先刊（Crossref：NEJM、Lancet、Lancet Oncol、JCO、Nature Medicine 等）",
        source_type="journal",
        base_url="https://api.crossref.org/works",
        terms_reviewed_at="2026-12-04",
        poll_interval_minutes=360,
        trust_tier="tier1",
        enabled=True,
        default_domains=("colorectal-oncology",),
    ),
)

# Sources added after the first six. Their first poll keeps what is at most FRESH_DAYS old as news instead of
# baseline, so a source switched on the day of a story still carries it (N16).
FRESH_ON_FIRST_POLL = frozenset(
    {"onclive", "cancernetwork", "targetedonc", "prnewswire-health", "journals-online-first"}
)
FRESH_DAYS = 3


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    body: bytes
    content_type: str = ""
    etag: str | None = None
    last_modified: str | None = None
    not_modified: bool = False


@dataclass
class SourceHealth:
    """One source's poll. items_collected is what the parser kept after its keyword, stage and host filters (the
    summary's `parsed`); items_raw is how many items the fetched response held before any of them (#452): RSS items or
    Atom entries, HTML anchors, Crossref works, ClinicalTrials.gov studies, TSCRS list entries, regulatory findings.
    A failed poll has 0 for both; so does a not-modified answer, which reads the same as an empty feed.

    items_dropped is, per reason in DROP_REASONS, how many raw items the parser's filters dropped (#551), so a feed whose
    items were all filtered out tells content rules (not_crc, not_research, no_abstract) from broken items (invalid).
    Only the oncology news RSS parser and the Crossref parser count them. It is None for every other parser, for a
    failed poll and for a parser that raised."""

    source_id: str
    ok: bool
    items_collected: int = 0
    items_raw: int = 0
    items_dropped: dict[str, int] | None = None
    last_success_at: str | None = None
    last_error: str | None = None
    last_error_at: str | None = None
    # What kind of failure, never its text (#632): `status_<code>` or the exception's class name. Safe for the run
    # summary log, which carries no error text or URL.
    error_kind: str | None = None


_UPSTREAM_STATUS_RE = re.compile(r"^upstream HTTP (\d{3}) ")


def error_kind(exc: BaseException) -> str:
    """`status_<code>` for an HTTP answer that failed the fetch, else the exception's class name (e.g. TimeoutError,
    ValueError for a page whose structure changed). No message text, so no URL or upstream content leaks."""
    if isinstance(exc, UpstreamHTTPError):
        return f"status_{exc.status}"
    status = _UPSTREAM_STATUS_RE.match(str(exc)) if isinstance(exc, OSError) else None
    return f"status_{status.group(1)}" if status else type(exc).__name__


@dataclass(frozen=True)
class CandidateEvent:
    source_id: str
    title: str
    canonical_url: str
    event_type: str
    milestone_stage: str
    dedup_key: str
    published_at: str | None = None
    event_date: str | None = None
    effective_date: str | None = None
    external_id: str | None = None
    primary_domain_hint: str | None = None
    secondary_domain_hints: tuple[str, ...] = ()
    geography: str = "global"
    raw_metadata: dict[str, Any] = field(default_factory=dict)


# --- SSRF-hardened HTTP fetcher ------------------------------------------------------------------------------------

type Resolver = Callable[[str, int], list[str]]


def _is_forbidden_ip(raw_ip: str) -> bool:
    ip = ipaddress.ip_address(raw_ip)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified


def _default_resolve(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ips: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if addr not in ips:
            ips.append(addr)
    return ips


def validate_safe_url(url: str, *, resolver: Resolver = _default_resolve) -> tuple[urllib.parse.ParseResult, list[str]]:
    """Enforce HTTPS-only URLs and reject private, loopback, link-local, and cloud-metadata IPs."""
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise SSRFFetchError(f"only https:// URLs are allowed, got {parsed.scheme!r}")
    if not parsed.hostname:
        raise SSRFFetchError("URL missing hostname")
    if parsed.username or parsed.password:
        raise SSRFFetchError("URL credentials are forbidden")
    port = parsed.port or 443
    if port not in (443, 8443):
        raise SSRFFetchError(f"port {port} is not allowed")

    host = parsed.hostname
    try:
        ipaddress.ip_address(host)
        resolved = [host]
    except ValueError:
        try:
            resolved = resolver(host, port)
        except OSError as exc:
            raise SSRFFetchError(f"DNS resolution failed for {host!r}: {exc}") from exc

    if not resolved:
        raise SSRFFetchError(f"DNS returned no addresses for {host!r}")
    for ip_str in resolved:
        if _is_forbidden_ip(ip_str):
            raise SSRFFetchError(f"blocked private/metadata IP {ip_str} for host {host!r}")
    return parsed, resolved


def safe_fetch(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    max_bytes: int = MAX_RESPONSE_BYTES,
    max_redirects: int = MAX_REDIRECTS,
    etag: str | None = None,
    last_modified: str | None = None,
    retries: int = 2,
    resolver: Resolver = _default_resolve,
    opener: Callable[[urllib.parse.ParseResult, dict[str, str], float], tuple[int, dict[str, str], bytes]]
    | None = None,
) -> FetchResult:
    """Fetch an HTTPS resource with SSRF validation on every redirect hop, size caps, conditional GET, and retries."""
    current_url = url
    headers = dict(REQUEST_HEADERS)
    if etag:
        headers["If-None-Match"] = etag
    if last_modified:
        headers["If-Modified-Since"] = last_modified

    for hop in range(max_redirects + 1):
        parsed, _ = validate_safe_url(current_url, resolver=resolver)
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                if opener is not None:
                    status, resp_headers, raw = opener(parsed, headers, timeout)
                    if len(raw) > max_bytes:
                        raise ResponseTooLargeError(f"response exceeded {max_bytes} bytes limit")
                else:
                    status, resp_headers, raw = _https_request(parsed, headers, timeout, max_bytes)
                break
            except (SSRFFetchError, ResponseTooLargeError):
                raise
            except OSError as exc:
                last_exc = exc
                if attempt >= retries:
                    raise
                time.sleep(0.5 * (attempt + 1))
        else:  # pragma: no cover
            raise RuntimeError(f"fetch failed: {last_exc}")

        lower_headers = {k.lower(): v for k, v in resp_headers.items()}
        if status == 304:
            return FetchResult(
                url=current_url,
                status=304,
                body=b"",
                etag=lower_headers.get("etag"),
                last_modified=lower_headers.get("last-modified"),
                not_modified=True,
            )
        if status in (301, 302, 303, 307, 308):
            location = lower_headers.get("location")
            if not location:
                raise SSRFFetchError(f"redirect {status} missing Location header")
            if hop >= max_redirects:
                raise SSRFFetchError(f"exceeded max redirects ({max_redirects})")
            current_url = urllib.parse.urljoin(current_url, location)
            continue
        if status in (429, 500, 502, 503, 504):
            raise OSError(f"upstream HTTP {status} from {current_url}")
        if status >= 400:
            raise UpstreamHTTPError(status, current_url)
        return FetchResult(
            url=current_url,
            status=status,
            body=raw,
            content_type=lower_headers.get("content-type", ""),
            etag=lower_headers.get("etag"),
            last_modified=lower_headers.get("last-modified"),
        )
    raise SSRFFetchError(f"exceeded max redirects ({max_redirects})")


def _https_request(
    parsed: urllib.parse.ParseResult,
    headers: dict[str, str],
    timeout: float,
    max_bytes: int,
) -> tuple[int, dict[str, str], bytes]:
    host = parsed.hostname or ""
    port = parsed.port or 443
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    ctx = ssl.create_default_context()
    conn = http.client.HTTPSConnection(host, port=port, timeout=timeout, context=ctx)
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        resp_headers = dict(resp.getheaders())
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ResponseTooLargeError(f"response exceeded {max_bytes} bytes limit")
            chunks.append(chunk)
        return resp.status, resp_headers, b"".join(chunks)
    finally:
        conn.close()


# --- Deterministic event deduplication -----------------------------------------------------------------------------


def canonicalize_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    kept_query = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS
    ]
    kept_query.sort()
    path = re.sub(r"/{2,}", "/", parsed.path or "/")
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urllib.parse.urlunparse(
        (
            parsed.scheme.lower(),
            (parsed.hostname or "").lower() + (f":{parsed.port}" if parsed.port not in (None, 443) else ""),
            path,
            "",
            urllib.parse.urlencode(kept_query),
            "",
        )
    )


def make_dedup_key(
    *,
    canonical_url: str,
    event_type: str,
    milestone_stage: str = "announcement",
    doi: str | None = None,
    pmid: str | None = None,
    nct_id: str | None = None,
    external_id: str | None = None,
) -> str:
    """Deterministic dedup key preserving distinct trial milestones (recruitment vs results vs correction)."""
    if doi:
        anchor = f"doi:{doi.strip().lower()}"
    elif pmid:
        anchor = f"pmid:{pmid.strip()}"
    elif nct_id:
        anchor = f"nct:{nct_id.strip().upper()}"
    elif external_id:
        anchor = f"ext:{external_id.strip().lower()}"
    else:
        anchor = f"url:{canonicalize_url(canonical_url)}"
    basis = f"{anchor}|{event_type.strip().lower()}|{milestone_stage.strip().lower()}"
    return f"evt:{hashlib.sha256(basis.encode('utf-8')).hexdigest()[:32]}"


def deduplicate_events(events: list[CandidateEvent]) -> list[CandidateEvent]:
    """Keep the first occurrence of each deterministic dedup_key while preserving order."""
    seen: set[str] = set()
    out: list[CandidateEvent] = []
    for ev in events:
        if ev.dedup_key not in seen:
            seen.add(ev.dedup_key)
            out.append(ev)
    return out


# --- Direct source adapters (initial 6 sources) --------------------------------------------------------------------


_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.DOTALL)

# A parser given a tally writes tally["raw"]: the items its input held before any filter, title and link checks
# included (#452). The events it returns are unchanged.
type Tally = dict[str, int]
# The oncology news RSS parser and the Crossref parser also write tally["dropped_<reason>"] for each reason here, 0
# included: the raw items each filter dropped (#551). raw = kept + dropped holds before de-duplication; parsed counts
# the events after it, so raw = parsed + dropped holds exactly when the response held no duplicates.
DROP_REASONS = ("invalid", "not_crc", "not_research", "no_abstract")


def _count_raw(tally: Tally | None, raw: int) -> None:
    if tally is not None:
        tally["raw"] = raw
        tally.update({f"dropped_{reason}": 0 for reason in DROP_REASONS})


def _drop(tally: Tally | None, reason: str) -> None:
    if tally is not None:
        tally[f"dropped_{reason}"] += 1


def _strip_html(raw: str) -> str:
    # Some feeds (onclive.com) escape their CDATA, so the marker reaches the text and would swallow it as one tag.
    raw = _CDATA_RE.sub(lambda m: m.group(1), raw)
    return re.sub(r"\s+", " ", unescape(_TAG_RE.sub(" ", raw))).strip()


_MIN_PARSED_YEAR = 1990
_RFC822_YEAR_RE = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\s+(\d{1,4})\b",
    re.IGNORECASE,
)


def _valid_calendar_date(value: str) -> str | None:
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.year >= _MIN_PARSED_YEAR else None


def _parse_iso_date(raw: str | None, source_id: str | None = None) -> str | None:
    """Return the YYYY-MM-DD calendar date written in ``raw``, or None.

    RFC 822 dates (RSS pubDate, e.g. ``Mon, 19 Oct 2026 12:19:38 EDT``) keep the day in their own offset: no
    conversion to UTC, Asia/Taipei or the machine's zone (#455). A naive parse (unknown zone, ``-0000``) is not
    trusted. Years before ``_MIN_PARSED_YEAR`` (including ``0000``, which ``parsedate_to_datetime`` otherwise maps to
    2000) and non-4-digit RFC 822 years are rejected (#457 / #443). When ``source_id`` is given, an unparseable date is
    logged with only the id and the string's length.
    """
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    m = re.search(r"(\d{4}-\d{2}-\d{2})", text)
    if m:
        valid = _valid_calendar_date(m.group(1))
        if valid is not None:
            return valid
    year_m = _RFC822_YEAR_RE.search(text)
    if year_m and len(year_m.group(1)) == 4 and int(year_m.group(1)) >= _MIN_PARSED_YEAR:
        try:
            parsed = parsedate_to_datetime(text)
            if parsed.tzinfo is not None and parsed.year >= _MIN_PARSED_YEAR:
                return parsed.date().isoformat()
        except (TypeError, ValueError, IndexError, OverflowError):
            pass
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%Y/%m/%d"):
        try:
            parsed_date = datetime.strptime(text, fmt).date()
            if parsed_date.year >= _MIN_PARSED_YEAR:
                return parsed_date.isoformat()
        except ValueError:
            continue
    if source_id is not None:
        logger.warning("unparseable date from source %s (length %d); keeping the item undated", source_id, len(raw))
    return None


def _extract_identifiers(text: str) -> tuple[str | None, str | None]:
    doi_m = _DOI_RE.search(text)
    nct_m = _NCT_RE.search(text)
    return (doi_m.group(1).rstrip(".,;)") if doi_m else None, nct_m.group(1).upper() if nct_m else None)


def parse_regulatory_watch_findings(findings: list[Any], *, tally: Tally | None = None) -> list[CandidateEvent]:
    """Bridge existing G5 scripts/regulatory_watch.py findings into Newsroom CandidateEvents."""
    if tally is not None:
        tally["raw"] = len(findings)
    events: list[CandidateEvent] = []
    for f in findings:
        title = str(getattr(f, "title", "")).strip()
        body = str(getattr(f, "body", "")).strip()
        if not title:
            continue
        url_m = re.search(r"(https://[^\s)>\"]+)", body)
        url = url_m.group(1) if url_m else "https://info.nhi.gov.tw/"
        canon = canonicalize_url(url)
        stage = "nhi_clause_update" if "健保" in title else "tfda_licence_change"
        dedup_key = make_dedup_key(
            canonical_url=canon,
            event_type="regulatory",
            milestone_stage=stage,
            external_id=f"tw-reg:{title}",
        )
        events.append(
            CandidateEvent(
                source_id="tw-nhi-tfda",
                title=title,
                canonical_url=canon,
                event_type="regulatory",
                milestone_stage=stage,
                dedup_key=dedup_key,
                primary_domain_hint="colorectal-oncology",
                geography="taiwan",
                raw_metadata={"body_excerpt": body[:600]},
            )
        )
    return events


_FDA_HOST = "www.fda.gov"


def _https_fda_link(link: str) -> str | None:
    """Return an https link for an FDA feed item, or None to drop the item.

    Both FDA feeds list every item as http://www.fda.gov/... (#452), so plain http is upgraded, and https links are
    normalized, only for ``www.fda.gov`` with no userinfo and the scheme's default port (80 for http, 443 for https;
    #454 / #443). Any other scheme, host, port, or link with userinfo is dropped.
    """
    try:
        parts = urllib.parse.urlsplit(link)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    allowed_ports = (None, 80) if parts.scheme == "http" else (None, 443)
    if (
        parts.hostname != _FDA_HOST
        or parts.username is not None
        or parts.password is not None
        or port not in allowed_ports
    ):
        return None
    return urllib.parse.urlunsplit(("https", _FDA_HOST, parts.path, parts.query, ""))


def parse_fda_oncology_feed(xml_bytes: bytes, *, tally: Tally | None = None) -> list[CandidateEvent]:
    """Parse FDA Drug/Oncology RSS feed, keeping strictly colorectal/rectal/anal cancer approvals."""
    root = safe_fromstring(xml_bytes)
    items = root.findall(".//item")
    if tally is not None:
        tally["raw"] = len(items)
    events: list[CandidateEvent] = []
    for item in items:
        title = _strip_html(item.findtext("title") or "")
        link = _https_fda_link((item.findtext("link") or "").strip())
        desc = _strip_html(item.findtext("description") or "")
        if not title or link is None:
            continue
        if not _CRC_RE.search(f"{title} {desc}"):
            continue
        pub_date = _parse_iso_date(item.findtext("pubDate"), source_id="fda-oncology")
        canon = canonicalize_url(link)
        doi, nct = _extract_identifiers(f"{title} {desc}")
        stage = "safety" if "safety" in title.lower() or "warning" in title.lower() else "approval"
        ev_type = "safety" if stage == "safety" else "regulatory"
        events.append(
            CandidateEvent(
                source_id="fda-oncology",
                title=title,
                canonical_url=canon,
                event_type=ev_type,
                milestone_stage=stage,
                dedup_key=make_dedup_key(
                    canonical_url=canon, event_type=ev_type, milestone_stage=stage, doi=doi, nct_id=nct
                ),
                published_at=pub_date,
                event_date=pub_date,
                primary_domain_hint="colorectal-oncology",
                geography="us",
                raw_metadata={"summary": desc[:500]},
            )
        )
    return events


def parse_clinicaltrials_v2(
    json_bytes: bytes,
    *,
    previous_states: dict[str, dict[str, Any]] | None = None,
    tally: Tally | None = None,
) -> list[CandidateEvent]:
    """Parse ClinicalTrials.gov API v2 studies, ignoring routine administrative/contact edits."""
    data = json.loads(json_bytes.decode("utf-8"))
    studies = data.get("studies") or []
    if tally is not None:
        tally["raw"] = len(studies)
    prev_map = previous_states or {}
    events: list[CandidateEvent] = []

    for study in studies:
        proto = study.get("protocolSection") or {}
        ident = proto.get("identificationModule") or {}
        status_mod = proto.get("statusModule") or {}
        nct_id = str(ident.get("nctId") or "").strip().upper()
        title = str(ident.get("briefTitle") or ident.get("officialTitle") or "").strip()
        overall_status = str(status_mod.get("overallStatus") or "").strip().upper()
        has_results = bool(study.get("hasResults"))
        last_update = _parse_iso_date(
            (status_mod.get("lastUpdatePostDateStruct") or {}).get("date"), source_id="clinicaltrials-gov"
        )
        results_posted = _parse_iso_date(
            (status_mod.get("resultsFirstPostDateStruct") or {}).get("date"), source_id="clinicaltrials-gov"
        )

        if not nct_id or not title:
            continue

        prev = prev_map.get(nct_id)
        # Routine administrative update (contact/location/date tweak without status or results change): skip!
        if (
            prev is not None
            and prev.get("overallStatus") == overall_status
            and bool(prev.get("hasResults")) == has_results
        ):
            continue

        if has_results:
            stage = "primary_results"
        elif overall_status in ("TERMINATED", "SUSPENDED", "WITHDRAWN"):
            stage = f"status_{overall_status.lower()}"
        elif overall_status == "COMPLETED":
            stage = "completed"
        elif overall_status == "RECRUITING" and prev is None:
            stage = "recruitment"
        else:
            # Skip non-substantive statuses like NOT_YET_RECRUITING or routine ACTIVE_NOT_RECRUITING pings.
            continue

        canon = f"https://clinicaltrials.gov/study/{nct_id}"
        events.append(
            CandidateEvent(
                source_id="clinicaltrials-gov",
                title=f"{nct_id}: {title}",
                canonical_url=canon,
                event_type="trial",
                milestone_stage=stage,
                dedup_key=make_dedup_key(
                    canonical_url=canon,
                    event_type="trial",
                    milestone_stage=stage,
                    nct_id=nct_id,
                ),
                published_at=results_posted or last_update,
                event_date=results_posted or last_update,
                external_id=nct_id,
                primary_domain_hint="colorectal-oncology",
                geography="global",
                raw_metadata={"nctId": nct_id, "overallStatus": overall_status, "hasResults": has_results},
            )
        )
    return events


_CTGOV_STUDY_RE = re.compile(
    r"^https://(?:www\.)?clinicaltrials\.gov/(?:study|ct2/show)/(NCT\d{8})(?:[/?#].*)?$", re.IGNORECASE
)
# What a draft needs first: the prompt keeps only the opening 12000 characters. The trial's identity, status,
# design and summary run about 4000; posted results follow (the API lists primary measures first), ahead of
# the planned outcomes, which alone can run 60000. Contacts and sites are left out.
_CTGOV_MODULES = (
    ("protocolSection", "identificationModule"),
    ("protocolSection", "statusModule"),
    ("protocolSection", "designModule"),
    ("protocolSection", "conditionsModule"),
    ("protocolSection", "descriptionModule"),
    ("resultsSection", "outcomeMeasuresModule"),
    ("protocolSection", "armsInterventionsModule"),
    ("protocolSection", "outcomesModule"),
    ("resultsSection", "participantFlowModule"),
    ("resultsSection", "adverseEventsModule"),
)


def ctgov_api_url(url: str) -> str | None:
    """The API v2 URL for a ClinicalTrials.gov study page, else None (#333).

    The study page is a JavaScript shell with no trial text, so the backend cannot verify anything from it.
    """
    match = _CTGOV_STUDY_RE.match(url.strip())
    return f"https://clinicaltrials.gov/api/v2/studies/{match.group(1).upper()}" if match else None


def _flatten_lines(node: Any, label: str, lines: list[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            _flatten_lines(value, key, lines)
    elif isinstance(node, list):
        for item in node:
            _flatten_lines(item, label, lines)
    elif node is not None and str(node).strip():
        lines.append(f"{label}: {node}")


def ctgov_plain_text(json_bytes: bytes) -> str:
    """One "field: value" line per value of an API v2 study, key modules first."""
    study = json.loads(json_bytes.decode("utf-8"))
    lines: list[str] = []
    for section, module in _CTGOV_MODULES:
        _flatten_lines((study.get(section) or {}).get(module), module, lines)
    return "\n".join(lines)


# Some sites (fda.gov) answer 401/403 to cloud egress IPs while serving the same page to anyone else (N14 #339,
# ADR-0036). The latest Wayback capture of the exact URL stands in; "id_" asks for the page as captured, no toolbar.
BLOCKED_STATUSES = frozenset({401, 403})
WAYBACK_LATEST = "https://web.archive.org/web/29991231235959id_/"


def fetch_archived_copy(url: str, *, fetch: Callable[[str], FetchResult] = safe_fetch) -> bytes:
    return _gunzip_capped(fetch(WAYBACK_LATEST + url).body)


def fetch_primary_source(url: str, *, fetch: Callable[[str], FetchResult] = safe_fetch) -> bytes:
    """Fetch a candidate's primary source; a ClinicalTrials.gov study page is read through its API instead.

    A source that refuses the request (401/403) is read from its latest Wayback Machine capture.

    The trial text is HTML-escaped so the tag stripping applied to every source cannot eat "p<0.05 ... >65".
    """
    api = ctgov_api_url(url)
    if api is not None:
        return escape(ctgov_plain_text(fetch(api).body), quote=False).encode("utf-8")
    try:
        return fetch(url).body
    except UpstreamHTTPError as exc:
        if exc.status not in BLOCKED_STATUSES:
            raise
        try:
            return fetch_archived_copy(url, fetch=fetch)
        except ResponseTooLargeError:
            raise
        except Exception as archive_exc:
            raise RuntimeError(f"{exc}; no archived copy: {archive_exc}") from archive_exc


def _gunzip_capped(body: bytes, max_bytes: int = MAX_RESPONSE_BYTES) -> bytes:
    """Wayback's raw mode replays the original gzip body even when it was not asked for."""
    if body[:2] != b"\x1f\x8b":
        return body
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(body, max_bytes)
    if d.unconsumed_tail:
        raise ResponseTooLargeError(f"archived copy exceeded {max_bytes} bytes once decompressed")
    return out


def parse_society_rss_or_html(
    body: bytes,
    *,
    source_id: str,
    base_url: str,
    geography: str,
    default_domain: str,
    tally: Tally | None = None,
) -> list[CandidateEvent]:
    """Parse RSS/Atom XML or anchor-list HTML for ASCRS/ESCP, TSCRS (crs.org.tw), and ERAS/ESGE.

    The raw count of an HTML page is every anchor with an href, navigation and mailto links included."""
    text = body.decode("utf-8", errors="replace").strip()
    events: list[CandidateEvent] = []

    if text.startswith("<?xml") or "<rss" in text[:400].lower() or "<feed" in text[:400].lower():
        root = safe_fromstring(body)
        items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        if tally is not None:
            tally["raw"] = len(items)
        for item in items:
            title = _strip_html(item.findtext("title") or item.findtext("{http://www.w3.org/2005/Atom}title") or "")
            link = (item.findtext("link") or "").strip()
            if not link:
                link_el = item.find("{http://www.w3.org/2005/Atom}link")
                link = (link_el.get("href") or "").strip() if link_el is not None else ""
            pub = _parse_iso_date(
                item.findtext("pubDate")
                or item.findtext("{http://www.w3.org/2005/Atom}updated")
                or item.findtext("{http://www.w3.org/2005/Atom}published"),
                source_id=source_id,
            )
            if not title or not link:
                continue
            full_url = urllib.parse.urljoin(base_url, link)
            if not full_url.startswith("https://"):
                continue
            canon = canonicalize_url(full_url)
            domain = _infer_specialty_hint(title, default_domain)
            ev_type = "guideline" if "guideline" in title.lower() or "指引" in title else "society"
            events.append(
                CandidateEvent(
                    source_id=source_id,
                    title=title,
                    canonical_url=canon,
                    event_type=ev_type,
                    milestone_stage="announcement",
                    dedup_key=make_dedup_key(canonical_url=canon, event_type=ev_type),
                    published_at=pub,
                    event_date=pub,
                    primary_domain_hint=domain,
                    geography=geography,
                )
            )
        return events

    # Minimal anchor extraction for society news/guidelines HTML pages (e.g., crs.org.tw / erassociety.org).
    anchors = list(re.finditer(r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', text, re.IGNORECASE | re.DOTALL))
    if tally is not None:
        tally["raw"] = len(anchors)
    for m in anchors:
        href, label = m.group(1).strip(), _strip_html(m.group(2))
        if len(label) < 8 or href.startswith("#") or href.startswith("mailto:"):
            continue
        full_url = urllib.parse.urljoin(base_url, href)
        if not full_url.startswith("https://"):
            continue
        if not re.search(
            r"guideline|consensus|news|notice|annual|會議|指引|公告|eras|esge|ascrs|escp|大腸",
            f"{href} {label}",
            re.IGNORECASE,
        ):
            continue
        canon = canonicalize_url(full_url)
        domain = _infer_specialty_hint(label, default_domain)
        ev_type = "guideline" if re.search(r"guideline|consensus|指引", label, re.IGNORECASE) else "society"
        events.append(
            CandidateEvent(
                source_id=source_id,
                title=label,
                canonical_url=canon,
                event_type=ev_type,
                milestone_stage="announcement",
                dedup_key=make_dedup_key(canonical_url=canon, event_type=ev_type),
                primary_domain_hint=domain,
                geography=geography,
            )
        )
    return deduplicate_events(events)


_TSCRS_SCRIPT_RE = re.compile(r'<script[^>]*\bsrc="([^"]*/data/compress/page-[0-9a-f]+\.js)"')
_TSCRS_DATA_MARK = "listArr=reactive("
_TSCRS_RELEVANT_RE = re.compile(
    r"大腸|直腸|結腸|肛|痔|瘻管|內視鏡|機械手臂|達文西|指引|共識|colorectal|colon|rectal|anal|robotic|guideline|consensus",
    re.IGNORECASE,
)
# Relayed government notices (3) and job posts (5) are never colorectal news.
_TSCRS_SKIPPED_CATEGORIES = frozenset({"3", "5"})


def parse_tscrs_news(
    list_html: bytes, *, base_url: str, fetch: Callable[[str], FetchResult], tally: Tally | None = None
) -> list[CandidateEvent]:
    """TSCRS (crs.org.tw) news. The list page draws its items with Vue from an array kept in one of its page-*.js
    files, so the page itself has no item links; that array is read instead."""
    html = list_html.decode("utf-8", errors="replace")
    # The page sets <base href="/zh-tw/">, so its "../data/..." script paths resolve against that, not the page URL.
    base = m.group(1) if (m := re.search(r'<base\b[^>]*\bhref="([^"]+)"', html)) else ""
    script_base = urllib.parse.urljoin(base_url, base)
    items: list[Any] | None = None
    for src in _TSCRS_SCRIPT_RE.findall(html):
        script = fetch(urllib.parse.urljoin(script_base, src)).body.decode("utf-8", errors="replace")
        start = script.find(_TSCRS_DATA_MARK)
        if start >= 0:
            items, _ = json.JSONDecoder().raw_decode(script, start + len(_TSCRS_DATA_MARK))
            break
    if not isinstance(items, list):
        raise ValueError("TSCRS news data not found in the list page scripts")
    if tally is not None:
        tally["raw"] = sum(isinstance(item, dict) for item in items)
    events: list[CandidateEvent] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = unescape(str(item.get("name") or item.get("title") or "")).strip()
        path = str(item.get("thisUrl") or "")
        if not title or not path.startswith("/") or str(item.get("cat_id")) in _TSCRS_SKIPPED_CATEGORIES:
            continue
        if not _TSCRS_RELEVANT_RE.search(title):
            continue
        canon = canonicalize_url(urllib.parse.urljoin(base_url, path))
        date = _parse_iso_date(str(item.get("public_date") or item.get("date") or ""), source_id="tw-crs-society")
        ev_type = "guideline" if re.search(r"指引|共識|guideline|consensus", title, re.IGNORECASE) else "society"
        events.append(
            CandidateEvent(
                source_id="tw-crs-society",
                title=title,
                canonical_url=canon,
                event_type=ev_type,
                milestone_stage="announcement",
                dedup_key=make_dedup_key(canonical_url=canon, event_type=ev_type),
                published_at=date,
                event_date=date,
                primary_domain_hint=_infer_specialty_hint(title, "colorectal-oncology"),
                geography="taiwan",
            )
        )
    return events


# --- Oncology news, press releases and journal online-first (N16) ---------------------------------------------------

_REGULATORY_NEWS_RE = re.compile(
    r"\b(FDA|EMA|CHMP|European Commission|NMPA|PMDA|approv\w*|fast track|breakthrough therapy|priority review"
    r"|orphan drug|accelerated approval|sNDA|sBLA|BLA|NDA|510\(k\)|de novo|clearance|label update)\b",
    re.IGNORECASE,
)
_TRIAL_NEWS_RE = re.compile(
    r"\b(phase\s*(?:[1-4]|i{1,3}v?|ib|ii/iii|1b|2b)|trial|randomi[sz]ed|results?)\b", re.IGNORECASE
)
_SAFETY_RE = re.compile(r"\b(boxed warning|safety communication|recall|clinical hold)\b", re.IGNORECASE)
_US_RE = re.compile(r"\b(FDA|U\.S\.|US)\b")
_EU_RE = re.compile(r"\b(EMA|CHMP|European Commission|EU)\b")
_RSS_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"


def _news_event_type(text: str) -> str:
    if _SAFETY_RE.search(text):
        return "safety"
    if _REGULATORY_NEWS_RE.search(text):
        return "regulatory"
    if _TRIAL_NEWS_RE.search(text):
        return "trial"
    return "clinical"


def _news_geography(text: str) -> str:
    if _US_RE.search(text):
        return "us"
    if _EU_RE.search(text):
        return "eu"
    return "global"


_OTHER_CANCER_RE = re.compile(
    r"\b(endometri\w*|breast|lung|nsclc|sclc|prostat\w*|ovarian|cervical|bladder|urothelial|renal|melanoma|"
    r"gastric|esophag\w*|pancrea\w*|hepato\w*|liver|biliary|cholangio\w*|head and neck|thyroid|glioma|"
    r"leukemia|lymphoma|myeloma|sarcoma|solid tumou?rs?)\b",
    re.IGNORECASE,
)


_CRC_NAMED_RE = re.compile(
    r"\b(colorectal|colon|rectal|rectum|anal|mcrc|crc)\b|大腸直腸|結直腸|直腸癌|結腸癌|肛門癌", re.IGNORECASE
)


def _crc_news(title: str, summary: str) -> bool:
    """Colorectal named outright in the title, or a CRC term with no other cancer named in the title.

    dMMR/MSI-H also lead endometrial and pan-tumour stories, so those markers alone do not admit a title that
    names another cancer."""
    if _CRC_NAMED_RE.search(title):
        return True
    if _OTHER_CANCER_RE.search(title):
        return False
    return bool(_CRC_RE.search(f"{title} {summary}"))


def parse_oncology_news_feed(
    xml_bytes: bytes, *, source_id: str, evidence_status: str, tally: Tally | None = None
) -> list[CandidateEvent]:
    """Oncology trade news or press-release RSS, kept only when the title or summary names colorectal cancer.

    Both report what someone else announced, so every item starts at the press_release evidence ceiling and the
    event gate re-checks the draft against the article it re-fetches."""
    root = safe_fromstring(xml_bytes)
    items = root.findall(".//item")
    _count_raw(tally, len(items))
    events: list[CandidateEvent] = []
    for item in items:
        title = _strip_html(item.findtext("title") or "")
        link = (item.findtext("link") or "").strip()
        summary = _strip_html(item.findtext("description") or "")[:2000]
        if not title or not link.startswith("https://"):
            _drop(tally, "invalid")
            continue
        if not _crc_news(title, summary):
            # An item with no body (an empty description) is broken, not off topic: it counts as invalid, never
            # not_crc, so a feed of empty items still alerts (#551, Quincy's condition 1). It is dropped either way;
            # only the reason differs. One with a colorectal title and no description is still kept.
            _drop(tally, "not_crc" if summary else "invalid")
            continue
        pub = _parse_iso_date(
            item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date"), source_id=source_id
        )
        canon = canonicalize_url(link)
        ev_type = _news_event_type(title)
        doi, nct = _extract_identifiers(f"{title} {summary}")
        events.append(
            CandidateEvent(
                source_id=source_id,
                title=title,
                canonical_url=canon,
                event_type=ev_type,
                milestone_stage="announcement",
                # Keyed by URL: a DOI or NCT number named in a news story must not merge it with the paper or trial.
                dedup_key=make_dedup_key(canonical_url=canon, event_type=ev_type),
                published_at=pub,
                event_date=pub,
                primary_domain_hint=_infer_specialty_hint(title, "colorectal-oncology"),
                geography=_news_geography(title),
                raw_metadata={
                    "summary": summary[:500],
                    "evidence_status": evidence_status,
                    **({"doi": doi} if doi else {}),
                    **({"nctId": nct} if nct else {}),
                },
            )
        )
    return deduplicate_events(events)


# Journals read through Crossref (print and electronic ISSN of each; Crossref matches either).
ONLINE_FIRST_JOURNALS: dict[str, tuple[str, ...]] = {
    "New England Journal of Medicine": ("0028-4793", "1533-4406"),
    "The Lancet": ("0140-6736", "1474-547X"),
    "The Lancet Oncology": ("1470-2045", "1474-5488"),
    "The Lancet Gastroenterology & Hepatology": ("2468-1253",),
    "Journal of Clinical Oncology": ("0732-183X", "1527-7755"),
    "Nature Medicine": ("1078-8956", "1546-170X"),
    "Annals of Oncology": ("0923-7534", "1569-8041"),
    "JAMA Oncology": ("2374-2437", "2374-2445"),
}
ONLINE_FIRST_DAYS = 3
CROSSREF_MAILTO = "contact@guthub.tw"
# Letters, replies, corrections and the like are registered as journal articles too; none of them is a new result.
_NOT_RESEARCH_RE = re.compile(
    r"(author'?s'?\s+reply|authors[’']\s+reply|^re:|\breply\b|correction|erratum|corrigendum|retraction|expression of"
    r" concern|in brief|^comment|correspondence|editorial|letter)",
    re.IGNORECASE,
)
_RESEARCH_TITLE_RE = re.compile(
    r"\b(trial|phase|randomi[sz]ed|cohort|meta-analysis|guideline|consensus|study|analysis|registry)\b", re.IGNORECASE
)


def crossref_url(today: datetime | None = None, *, days: int = ONLINE_FIRST_DAYS) -> str:
    """Works the journals above registered in the last `days` days, newest first."""
    from datetime import timedelta

    since = ((today or datetime.now(UTC)) - timedelta(days=days)).date().isoformat()
    issns = [issn for group in ONLINE_FIRST_JOURNALS.values() for issn in group]
    query = {
        "filter": ",".join([*(f"issn:{i}" for i in issns), f"from-created-date:{since}", "type:journal-article"]),
        "rows": "200",
        "select": "DOI,title,created,container-title,abstract,URL",
        "sort": "created",
        "order": "desc",
        "mailto": CROSSREF_MAILTO,
    }
    return f"https://api.crossref.org/works?{urllib.parse.urlencode(query)}"


# ESMO prints its congress abstracts in Annals of Oncology supplements, titled by poster number ("192P ...", "193eP ...",
# "LBA25 ..."); ASCO's sit in JCO supplements with "_suppl." in the DOI. Crossref types both as journal articles.
_ESMO_ABSTRACT_RE = re.compile(r"^(?:LBA\d{1,4}|\d{1,4}(?:e?P|e?TiP|MO|O|PD|RF))(?:_PR)?\s")


def is_congress_abstract(doi: str, title: str, journal: str) -> bool:
    return "_suppl." in doi or (journal == "Annals of Oncology" and bool(_ESMO_ABSTRACT_RE.match(title)))


def parse_crossref_works(
    json_bytes: bytes, *, source_id: str = "journals-online-first", tally: Tally | None = None
) -> list[CandidateEvent]:
    """Colorectal research papers among the works Crossref lists; the DOI link is what the draft re-fetches."""
    data = json.loads(json_bytes.decode("utf-8"))
    items = (data.get("message") or {}).get("items") or []
    _count_raw(tally, len(items))
    events: list[CandidateEvent] = []
    for work in items:
        doi = str(work.get("DOI") or "").strip().lower()
        title = _strip_html(" ".join(work.get("title") or []))
        abstract = _strip_html(str(work.get("abstract") or ""))
        journal = _strip_html(" ".join(work.get("container-title") or []))
        # The title is the only text a work needs (#551, Quincy's condition 1): a work without one is invalid. A
        # missing abstract is not: most works Crossref lists have none, and the no_abstract rule below covers it.
        if not doi or not title:
            _drop(tally, "invalid")
            continue
        if _NOT_RESEARCH_RE.search(title):
            _drop(tally, "not_research")
            continue
        if not _CRC_RE.search(f"{title} {abstract}"):
            _drop(tally, "not_crc")
            continue
        # Without an abstract only a title that reads like research is kept; correspondence carries neither.
        if not abstract and not _RESEARCH_TITLE_RE.search(title):
            _drop(tally, "no_abstract")
            continue
        created = _parse_iso_date(str((work.get("created") or {}).get("date-time") or ""), source_id=source_id)
        canon = f"https://doi.org/{doi}"
        ev_type = "trial" if re.search(r"\b(trial|phase|randomi[sz]ed)\b", title, re.IGNORECASE) else "clinical"
        events.append(
            CandidateEvent(
                source_id=source_id,
                title=f"{title}（{journal}）" if journal else title,
                canonical_url=canon,
                event_type=ev_type,
                milestone_stage="publication",
                dedup_key=make_dedup_key(
                    canonical_url=canon, event_type=ev_type, milestone_stage="publication", doi=doi
                ),
                published_at=created,
                event_date=created,
                external_id=f"doi:{doi}",
                primary_domain_hint=_infer_specialty_hint(title, "colorectal-oncology"),
                geography="global",
                raw_metadata={
                    "doi": doi,
                    "journal": journal,
                    "evidence_status": "conference" if is_congress_abstract(doi, title, journal) else "peer_reviewed",
                },
            )
        )
    return deduplicate_events(events)


def fetch_feed(url: str, fetch: Callable[[str], FetchResult]) -> bytes:
    """A feed's body; one that refuses the request (401/403) is read from its latest archived copy instead."""
    try:
        return fetch(url).body
    except UpstreamHTTPError as exc:
        if exc.status not in BLOCKED_STATUSES:
            raise
        try:
            return fetch_archived_copy(url, fetch=fetch)
        except ResponseTooLargeError:
            raise
        except Exception as archive_exc:
            raise RuntimeError(f"{exc}; no archived copy: {archive_exc}") from archive_exc


def _fda_items(
    src: SourceDefinition, fetch: Callable[[str], FetchResult], tally: Tally | None = None
) -> list[CandidateEvent]:
    """Every FDA feed of the source; it fails only when all of them fail, with each one's reason.

    The raw count adds up the items of the feeds that were read; a failed feed adds none."""
    items: list[CandidateEvent] = []
    errors: list[str] = []
    raw = 0
    for url in (src.base_url, *src.extra_urls):
        feed: Tally = {}
        try:
            items.extend(parse_fda_oncology_feed(fetch_feed(url, fetch), tally=feed))
            raw += feed.get("raw", 0)
        except Exception as exc:
            errors.append(str(exc))
    if tally is not None:
        tally["raw"] = raw
    if len(errors) == 1 + len(src.extra_urls):
        raise RuntimeError("; ".join(errors))
    return deduplicate_events(items)


def _infer_specialty_hint(text: str, default_domain: str) -> str:
    if _ENDO_RE.search(text):
        return "endoscopy"
    if _PERIO_RE.search(text):
        return "perioperative-care-nutrition"
    return default_domain


def _ctgov_newsworthy(ev: CandidateEvent) -> bool:
    """Polled without a memory of earlier states, every recently edited study looks new. Keep the milestones that are
    news on their own, posted results and early stops, of studies named after a colorectal condition (N15)."""
    stage_ok = ev.milestone_stage == "primary_results" or ev.milestone_stage.startswith("status_")
    return stage_ok and bool(_CRC_RE.search(ev.title))


# Evidence status a direct-source event starts with; the event gate caps the risk it may publish at (ADR-0031).
EVIDENCE_BY_TYPE = {"trial": "registry", "regulatory": "approved", "safety": "approved", "guideline": "guideline"}


# --- Fault-isolated collector runner -------------------------------------------------------------------------------


def collect_sources(
    sources: tuple[SourceDefinition, ...] = INITIAL_SOURCES,
    *,
    fetcher: Callable[[str], FetchResult] | None = None,
    regulatory_findings_fn: Callable[[], list[Any]] | None = None,
) -> tuple[list[CandidateEvent], list[SourceHealth]]:
    """Run all enabled sources with per-source fault isolation and health reporting."""
    fetch_fn = fetcher or (lambda url: safe_fetch(url))
    all_events: list[CandidateEvent] = []
    health_reports: list[SourceHealth] = []
    now_iso = datetime.now(UTC).isoformat()

    for src in sources:
        if not src.enabled:
            continue
        # The parser writes the response's item count before any filter here (#452); nothing read leaves it empty.
        tally: Tally = {}
        try:
            if src.id == "tw-nhi-tfda":
                items = parse_regulatory_watch_findings(
                    regulatory_findings_fn() if regulatory_findings_fn else [], tally=tally
                )
            elif src.id == "fda-oncology":
                items = _fda_items(src, fetch_fn, tally)
            elif src.source_type in ("news", "press_release"):
                items = parse_oncology_news_feed(
                    fetch_fn(src.base_url).body, source_id=src.id, evidence_status="press_release", tally=tally
                )
            elif src.id == "journals-online-first":
                items = parse_crossref_works(fetch_fn(crossref_url()).body, source_id=src.id, tally=tally)
            else:
                res = fetch_fn(src.base_url)
                if res.not_modified:
                    items = []
                elif src.id == "clinicaltrials-gov":
                    items = [ev for ev in parse_clinicaltrials_v2(res.body, tally=tally) if _ctgov_newsworthy(ev)]
                elif src.id == "tw-crs-society":
                    items = parse_tscrs_news(res.body, base_url=src.base_url, fetch=fetch_fn, tally=tally)
                else:
                    default_domain = src.default_domains[0] if src.default_domains else "colorectal-oncology"
                    items = parse_society_rss_or_html(
                        res.body,
                        source_id=src.id,
                        base_url=src.base_url,
                        geography=src.geography,
                        default_domain=default_domain,
                        tally=tally,
                    )
            all_events.extend(items)
            dropped = {r: tally[f"dropped_{r}"] for r in DROP_REASONS if f"dropped_{r}" in tally}
            health_reports.append(
                SourceHealth(
                    source_id=src.id,
                    ok=True,
                    items_collected=len(items),
                    items_raw=tally.get("raw", 0),
                    items_dropped=dropped or None,
                    last_success_at=now_iso,
                )
            )
        except Exception as exc:
            # A parser that counted its items and then raised read nothing usable: raw is 0 like parsed.
            health_reports.append(
                SourceHealth(
                    source_id=src.id,
                    ok=False,
                    items_collected=0,
                    items_raw=0,
                    last_error=str(exc)[:500],
                    last_error_at=now_iso,
                    error_kind=error_kind(exc),
                )
            )

    return deduplicate_events(all_events), health_reports


def sync_source_registry(conn: Any, sources: tuple[SourceDefinition, ...] = INITIAL_SOURCES) -> int:
    """Seed/update app.news_source_registry metadata without overwriting enabled flags set by the maintainer."""
    count = 0
    with conn.transaction(), conn.cursor() as cur:
        for src in sources:
            cur.execute(
                "insert into app.news_source_registry"
                " (id, name, source_type, base_url, terms_reviewed_at, poll_interval_minutes, trust_tier, enabled)"
                " values (%s, %s, %s, %s, %s, %s, %s, %s)"
                " on conflict (id) do update set"
                " name = excluded.name, source_type = excluded.source_type, base_url = excluded.base_url,"
                " terms_reviewed_at = excluded.terms_reviewed_at, poll_interval_minutes = excluded.poll_interval_minutes,"
                " trust_tier = excluded.trust_tier, updated_at = now()",
                (
                    src.id,
                    src.name,
                    src.source_type,
                    src.base_url,
                    src.terms_reviewed_at,
                    src.poll_interval_minutes,
                    src.trust_tier,
                    src.enabled,
                ),
            )
            count += 1
    return count
