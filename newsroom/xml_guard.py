"""Refuse XML that declares a DTD before it reaches the parser (#530).

xml.etree reports an external entity as undefined and expat refuses large entity amplification, but an expansion of
under 100x is let through: a 1.9 MB feed could grow to about 188 million characters and run the job out of memory.
None of the feeds the newsroom polls, nor PubMed's efetch answer, needs an internal DTD subset, so a body that
declares one is refused here rather than handed to a parser hardened after the fact.

The check reads only the prolog, the part before the root element. A DTD may appear only there, and an RSS item's
description or CDATA that quotes "<!DOCTYPE html>" is ordinary text further on that this check never reaches.
An entity declaration ("<!ENTITY", any letter case) is refused wherever it stands in the body: it has no place in a
feed, and one too far on to matter is still not worth arguing about. Where the efetch readers allow a DOCTYPE, only
PubMed's own, in its dated format, passes; any other fails with NOT_ALLOWLISTED, a fixed text that quotes nothing.

Kept in newsroom/ (stdlib only) so both sides of the worker image import it: the newsroom runs as
`python -m newsroom.pipeline` from /app, and scripts/ puts the repository root on sys.path, as publish.py does.
"""

import re
import xml.etree.ElementTree as ET

REFUSED = "XML refused: it declares a DTD"
NOT_ALLOWLISTED = "XML refused: the DTD is not on the NCBI allowlist"

# PubMed's efetch opens with this declaration, e.g.
#   <!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN"
#     "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">
# NCBI renames the DTD with its release date, so the format is fixed and only the dates vary: a fixed public-ID
# prefix, a fixed host and path, then digits of a fixed length (YYMMDD in the file name, a four-digit year, a day of
# one or two digits and an English month name in the public ID). The pattern is anchored at the "<!DOCTYPE" and at the
# closing ">", so an internal subset ("[ <!ENTITY ...> ]") never matches, and its classes are explicit ASCII ranges, so no other script's
# digits or letters stand in for these. The older www.ncbi.nlm.nih.gov/corehtml location is accepted too.
# Leaving the allowed declaration in place is safe: it names only an external DTD, which neither xml.etree nor expat
# fetches (expat reads an external subset only through a handler that ElementTree does not install). It is never
# stripped or rewritten, so nothing a regex drops can hide a declaration.
_MONTH = "(?:January|February|March|April|May|June|July|August|September|October|November|December)"
_NCBI_DOCTYPE = re.compile(
    r"<!DOCTYPE[ \t\r\n]+(?:PubmedArticleSet|PubmedBookArticleSet)[ \t\r\n]+PUBLIC[ \t\r\n]+"
    r'"-//NLM//DTD PubMedArticle, (?:0?[1-9]|[12][0-9]|3[01])(?:st|nd|rd|th) ' + _MONTH + r' [0-9]{4}//EN"[ \t\r\n]+'
    r'"(?:https://dtd\.nlm\.nih\.gov/ncbi/pubmed/out/pubmed_[0-9]{6}\.dtd'
    r'|https?://www\.ncbi\.nlm\.nih\.gov/corehtml/query/DTD/pubmed_[0-9]{6}\.dtd)"[ \t\r\n]*>',
)


def ncbi_doctype_end(text: str, pos: int) -> int | None:
    """Where PubMed's own DOCTYPE, starting at text[pos], ends, or None when what is there is not on the allowlist.

    The one place that decides what the efetch readers allow: swap it to change the allowlist."""
    match = _NCBI_DOCTYPE.match(text, pos)
    return match.end() if match else None


_XML_SPACE = " \t\r\n"
_DECLARATION_BYTES = (b"<!doctype", b"<!entity")


class UnsafeXMLError(ValueError):
    """The body declares a DTD. The message is fixed and repeats nothing from the body."""

    def __init__(self, message: str = REFUSED) -> None:
        super().__init__(message)


def _encoding(data: bytes) -> tuple[str, int] | None:
    """The codec and BOM length of a body, by its first four bytes (XML 1.0 Appendix F), or None when unknown.

    A body that is not UTF-16 or UTF-32 is read as latin-1: every encoding expat accepts writes '<', '!', '?', '-'
    and XML white space as their ASCII bytes, and latin-1 maps each byte to one character without failing."""
    head = data[:4]
    if head.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return "utf-32", 0
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16", 0
    if head.startswith(b"\xef\xbb\xbf"):
        return "latin-1", 3
    if len(head) == 4:
        if head[:3] == b"\x00\x00\x00" and head[3]:
            return "utf-32-be", 0
        if head[0] and head[1:] == b"\x00\x00\x00":
            return "utf-32-le", 0
        if head[0] == 0 and head[2] == 0 and head[1] and head[3]:
            return "utf-16-be", 0
        if head[1] == 0 and head[3] == 0 and head[0] and head[2]:
            return "utf-16-le", 0
    first = data.lstrip(b" \t\r\n")[:1]
    return ("latin-1", 0) if first == b"<" else None


def _declares_dtd(text: str, *, allow_ncbi_dtd: bool) -> str | None:
    """The error message for a DTD declared in the prolog, or None when there is none.

    Walk the prolog: white space, the XML declaration and other processing instructions, and comments.

    Any other markup that opens with "<!" (DOCTYPE, ENTITY, ELEMENT, ATTLIST, in any letter case) declares a DTD,
    except PubMed's own DOCTYPE when it is allowed, once. The walk stops at the root element, or at anything it does
    not recognise: expat reads in order, so it fails on that before it could reach a declaration further on."""
    i = 1 if text.startswith("﻿") else 0
    n = len(text)
    doctype_seen = False
    while True:
        while i < n and text[i] in _XML_SPACE:
            i += 1
        if text.startswith("<?", i):
            end = text.find("?>", i + 2)
            if end < 0:
                return None
            i = end + 2
        elif text.startswith("<!--", i):
            end = text.find("-->", i + 4)
            if end < 0:
                return None
            i = end + 3
        elif text.startswith("<!", i):
            if not allow_ncbi_dtd:
                return REFUSED
            end = None if doctype_seen else ncbi_doctype_end(text, i)
            if end is None:
                return NOT_ALLOWLISTED
            doctype_seen = True
            i = end
        else:
            return None


def reject_dtd(data: bytes | str, *, allow_ncbi_dtd: bool = False) -> None:
    """Raise UnsafeXMLError when the body declares a DTD; return quietly otherwise, garbage included.

    allow_ncbi_dtd lets PubMed's efetch DOCTYPE (ncbi_doctype_end) through and nothing else. A body whose encoding cannot
    be told, or that does not decode, is refused when its bytes name "<!DOCTYPE" or "<!ENTITY" anywhere, NUL bytes
    removed or not; anything else is left to the parser, which reports the bad encoding itself."""
    if isinstance(data, str):
        text = data
    else:
        found = _encoding(data)
        try:
            text = data[found[1] :].decode(found[0]) if found else None
        except UnicodeDecodeError:
            text = None
        if text is None:
            lowered = data.lower()
            squeezed = lowered.replace(b"\x00", b"")
            if any(marker in body for marker in _DECLARATION_BYTES for body in (lowered, squeezed)):
                raise UnsafeXMLError
            return
    message = _declares_dtd(text, allow_ncbi_dtd=allow_ncbi_dtd)
    if message is None and "<!entity" in text.lower():
        message = REFUSED  # an entity declaration anywhere in the body, whatever surrounds it, is refused
    if message is not None:
        raise UnsafeXMLError(message)


def safe_fromstring(data: bytes | str, *, allow_ncbi_dtd: bool = False) -> ET.Element:
    """ET.fromstring, after reject_dtd. Only PubMed's efetch readers pass allow_ncbi_dtd=True."""
    reject_dtd(data, allow_ncbi_dtd=allow_ncbi_dtd)
    return ET.fromstring(data)
