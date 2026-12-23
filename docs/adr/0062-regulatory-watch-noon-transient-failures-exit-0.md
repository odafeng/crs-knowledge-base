# ADR-0062: A noon regulatory-watch run whose failed sources are all transient exits 0

## Status
Proposed (2026-12-23). Supersedes one rule of ADR-0057: that a run without `--defer-source-failure` exits 1 whenever a source failed. ADR-0057 is otherwise unchanged and its text is not edited.

## Context
ADR-0057 moved the alert for an unreachable source from the 09:00 run to the 12:00 run (`regulatory-watch-retry`, no flag). That run kept exiting 1 because the NHI drug list (`info.nhi.gov.tw`) closed the connection without a response (`http.client.RemoteDisconnected`) on all three attempts, and each failure fired the "GutHub Cloud Run job failed" alert (#602). The TFDA export answered.

`fetch()` caught every `OSError`, `urllib.error.HTTPError` included, and raised a `SourceUnavailableError` that carried only a message. The same exception is raised for replies that were fetched but cannot be read: not UTF-8, no rule column, not the TFDA export, an unreadable `異動日期` on a cited licence, none of the cited chapters or licences present. `run()` could not tell a dropped connection from a changed export format, so it treated them the same way.

The product manager chose on 2026-12-23 to let the noon run succeed when every failed source failed in a way that may pass by itself, and to keep exit 1 for everything else.

## Decision
- **`SourceUnavailableError` has a `transient` attribute, `False` by default.** Only `fetch()` sets it, from the `OSError` it gave up on. Every `SourceUnavailableError` raised while reading a reply keeps the default. The classification is by exception type and HTTP status code, never by message text.
- **Transient:** HTTP 5xx (500 to 599); `TimeoutError` (`socket.timeout` is the same class); `ConnectionError` and its subclasses, which covers `ConnectionResetError`, `http.client.RemoteDisconnected` (a `ConnectionResetError`), `ConnectionRefusedError`, `ConnectionAbortedError` and `BrokenPipeError`; `socket.gaierror` (DNS). `urlopen` wraps errors raised while connecting in a `urllib.error.URLError`; when its `reason` is an `OSError`, the reason is classified instead.
- **Not transient:** HTTP 4xx (403 and 404 included), and every other `OSError`: an SSL error (certificate or protocol), a `URLError` whose reason is text, an `OSError` with only an errno such as `ENETUNREACH`. Nobody has classified these, so they alert.
- **Retries are unchanged.** `fetch()` still tries `ATTEMPTS = 3` times with waits of 30 and 60 seconds, and retries exactly the errors it retried before (every `OSError`). The classification only applies to the error it finally gives up on.
- **Without the flag**, a run in which at least one source failed and every failed source is transient prints the result line as before (`failedSources` included), then one more line, and exits 0:
  `{"job": "regulatory-watch", "severity": "WARNING", "deferred": true, "failedSources": [...]}`
  It is the 09:00 line without `retryAt`: no later run that day will try again; the next is the following 09:00. If any failed source is not transient, the run prints only the result line and exits 1, as before.
- **With `--defer-source-failure` nothing changes.** Any failed source, transient or not, gives the WARNING line with `"retryAt": "12:00 Asia/Taipei"` and exit 0.
- **Other failures still exit non-zero**, flag or not: no card citing anything and the other configuration or data errors of ADR-0057 (exit 1 before fetching), programming errors, database errors, a failing `gh`. They never become a `SourceUnavailableError`. Neither do the `http.client.HTTPException` errors that are not `OSError` (`IncompleteRead`, `BadStatusLine`); as before, `fetch()` does not catch them and they crash the run.
- **Not changed:** the run lock (#571), the schedules, Cloud Scheduler, `.github/workflows/`, `tools/setup_monitoring.py`. No migration.

## Consequences
- A day on which NHI or TFDA drops the connection, times out or answers 5xx at both 09:00 and 12:00 no longer alerts. The day's check of that source is skipped and the only trace is two WARNING lines.
- That includes an outage that never ends. NHI started closing the connection on 2026-12-10; if it is blocking us for good, the coverage watch now goes quiet: no alert, no issues for new chapter versions, only a WARNING line twice a day. `JOB_ALERT` counts failed executions and reads no logs, so nothing pages on those lines. Catching a long run of transient failures would need a log-based alert or state kept across days; neither is part of this change.
- A source that answers 500 permanently (a broken endpoint, not an overloaded one) is silent in the same way.
- A 4xx that is really temporary (a 429, or a 403 from a firewall that lifts later) still alerts at noon. We accept that page.
- An SSL error alerts even when it was a passing glitch, such as a server that drops the TLS connection (`SSLEOFError`). If that turns out to be common it can be moved to the transient list.
- One transient source and one non-transient source exit 1, so the alert still fires and the non-transient one is the reason to look. The stderr lines (`source unavailable: ...`) name both, and they do not say which one was transient.
- Manual runs without the flag also exit 0 on transient failures. Whoever runs the script by hand has to read `failedSources` or the WARNING line, not just the exit status.
- ADR-0057's consequence "a source that answered at 09:00 and is down at 12:00 alerts" no longer holds when the noon failure is transient: that run now exits 0.
- `deferred: true` now appears at noon too. Morning and noon lines differ only in `retryAt`; anyone filtering logs on `deferred` sees both.
- A `SourceUnavailableError` raised anywhere but `fetch()` is not transient unless the code says so. A new source or reader added later inherits that default, so its failures alert until someone decides otherwise.
