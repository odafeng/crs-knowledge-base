# ADR-0063: Regulatory watch fetches only two https hosts, caps downloads, and counts a rule PDF it cannot download

## Status
Proposed (2026-12-26). Adds to ADR-0057 and ADR-0062, whose texts are not edited. It changes one behaviour they left alone: a rule PDF that could not be downloaded was not a failed source.

## Context
`fetch()` in `scripts/regulatory_watch.py` requested any URL it was given, followed any redirect urllib allows, and read the whole reply into memory. Two of its URLs are constants. The third kind, the rule PDF links, comes out of the NHI drug list, so whatever that CSV says was requested from inside our Cloud Run job, `file://` and `http://` included (#493). The container has 1 GiB of memory, and the NHI list alone is about 97 MB.

When a rule PDF failed to download, `nhi_findings` wrote a note in the issue it opened and the run exited 0 with an empty `failedSources`. A PDF that kept failing never alerted.

## Decision
- `fetch()` accepts only `https` URLs whose host, lowercased, is exactly `info.nhi.gov.tw` or `data.fda.gov.tw`. A URL with a user part (`user@host`) is refused even on those hosts.
- A redirect gets the same check before it is requested. The module has its own urllib opener with a redirect handler for this; it does not install it globally, so other urllib callers in the process are unaffected. Allowed redirects are followed as before, but their own body is no longer read.
- A rule PDF may be 50 MB (`MAX_PDF_BYTES`), the NHI list and the TFDA export 256 MB each (`MAX_EXPORT_BYTES`). `fetch()` picks the limit from the URL: the two constants get the higher one and everything else gets the PDF limit. `Content-Length` is checked first, then at most one byte more than the limit is read, so a missing or false header does not matter.
- Each of these refusals raises `SourceUnavailableError` with `transient=False` at once, with no retry and no wait. What is retried otherwise, and what counts as transient, stays as in ADR-0062.
- A reply shorter than its `Content-Length` still raises `http.client.IncompleteRead` and crashes the run, as ADR-0062 describes. `read(n)` does not raise it by itself, so `fetch()` does.
- A rule PDF that `fetch()` could not download goes into `failedSources` under its link, once per link, and keeps its `transient` flag. The 09:00 run defers it; the noon run exits 1 unless every failed source is transient. The issue for the new version is still opened with the same note. A PDF that was downloaded but cannot be parsed (`nhi_rules.RuleError`) is only noted in the issue, as before.

## Consequences
- If NHI or TFDA moves to another host, or redirects through one, the source fails and the noon run alerts until someone edits `ALLOWED_HOSTS`. The same goes for a rule PDF over 50 MB and an export over 256 MB.
- A new chapter version whose PDF answers 404 alerts every noon until the PDF is back or the cards have been moved to that version by hand. The issue is opened only once.
- `failedSources` can now hold a PDF link as well as the two source URLs. Anyone filtering logs on exact values has to allow for that.
- The issue for a new version can be opened at 09:00 and the chapter applied automatically at noon, once the PDF answers. Nobody closes that issue automatically. This was already so; the noon retry of a PDF is now visible in the logs.
- The limit covers the download only. A TFDA zip is unpacked in memory without a limit of its own, and 256 MB of CSV takes more than that once decoded, so a hostile or broken reply from an allowed host could still exhaust the container.
- The host check does not look at the port or at the address the name resolves to.
- A truncated PDF still crashes the whole run instead of being listed in `failedSources`.
