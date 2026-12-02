"""Allowlisted arguments for starting the Paper Watch Cloud Run job from GitHub.

paper-review.yml is the only caller. It passes the workflow inputs as environment
variables and posts this script's JSON as the jobs.run body. The Cloud Run API can
override container args and env, not the entrypoint, so the body carries args only:
``--review`` with numeric PMIDs, or ``--review-doi`` with DOI strings, plus one
known topic. Anything else is refused before the request is sent.
"""

import json
import os
import re
import sys

from config import load_queries
from topics import TOPIC_LABELS

MAX_ITEMS = 20
_PMID = re.compile(r"^[1-9][0-9]{0,8}$")
# Lowercased Crossref DOI. Slashes are the only path separator; ".." and "//" are rejected below.
_DOI = re.compile(r"^10\.\d{4,9}/[-._()a-z0-9/]+$")
_SPLIT = re.compile(r"[\s,]+")


class DispatchError(ValueError):
    """The workflow inputs are not an allowlisted Paper Watch review."""


def _tokens(raw: str) -> list[str]:
    return [part for part in _SPLIT.split(raw.strip()) if part]


def topic_keys() -> dict[str, str]:
    """Every spelling the maintainer may type, mapped to the canonical topic key.

    Accepted: the queries.json key (``mCRC-RAS-wt``), its ``subtopic`` (``mcrc-ras-wt``),
    the GitHub label (``topic:ras-wt``), and that label's slug (``ras-wt``).
    """
    allowed: dict[str, str] = {}
    for key, cfg in load_queries().items():
        if not isinstance(cfg, dict) or "pubmed_query" not in cfg:
            continue
        allowed[key] = key
        subtopic = cfg.get("subtopic")
        if isinstance(subtopic, str) and subtopic:
            allowed.setdefault(subtopic, key)
    for topic, label in TOPIC_LABELS.items():
        allowed[label] = topic.value
        allowed.setdefault(label.removeprefix("topic:"), topic.value)
    return allowed


def canonical_topic(topic: str) -> str:
    key = topic_keys().get(topic.strip())
    if not key:
        raise DispatchError(f"未知的 topic：{topic.strip()!r}")
    return key


def canonical_doi(doi: str) -> str:
    text = doi.strip().lower()
    if ".." in text or "//" in text or not _DOI.fullmatch(text):
        raise DispatchError(f"不是允許的 DOI：{doi.strip()!r}")
    return text


def review_args(pmids: str = "", dois: str = "", topic: str = "") -> list[str]:
    """The exact argv for ``worker/run.py``. Raises DispatchError when the input is not allowlisted."""
    pmid_list = _tokens(pmids)
    doi_list = _tokens(dois)
    if pmid_list and doi_list:
        raise DispatchError("PMID 與 DOI 請分開送，一次一種")
    if not pmid_list and not doi_list:
        raise DispatchError("需要至少一個 PMID 或 DOI")
    key = canonical_topic(topic)
    if pmid_list:
        if len(pmid_list) > MAX_ITEMS:
            raise DispatchError(f"一次最多 {MAX_ITEMS} 個 PMID")
        bad = [p for p in pmid_list if not _PMID.fullmatch(p)]
        if bad:
            raise DispatchError(f"PMID 只能是數字：{', '.join(bad)}")
        ordered = list(dict.fromkeys(pmid_list))
        return ["--review", *ordered, "--topic", key]
    if len(doi_list) > MAX_ITEMS:
        raise DispatchError(f"一次最多 {MAX_ITEMS} 個 DOI")
    ordered_dois = list(dict.fromkeys(canonical_doi(d) for d in doi_list))
    return ["--review-doi", *ordered_dois, "--topic", key]


def run_request(pmids: str = "", dois: str = "", topic: str = "") -> dict:
    """jobs.run body. Args only: no env, command, task count, or timeout."""
    return {"overrides": {"containerOverrides": [{"args": review_args(pmids, dois, topic)}]}}


def main() -> int:
    try:
        body = run_request(
            os.environ.get("REVIEW_PMIDS", ""),
            os.environ.get("REVIEW_DOIS", ""),
            os.environ.get("REVIEW_TOPIC", ""),
        )
    except DispatchError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    json.dump(body, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
