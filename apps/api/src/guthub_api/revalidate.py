"""Ask the site to drop its cached copy of some pages (K3 #253), after a write the pages show (Q2 #397).

The web route (apps/web/src/lib/revalidate.ts) takes `{"tags": [...], "paths": [...]}` with the shared secret as a
Bearer token. Revalidation is a courtesy: the write is already committed when this runs, and a page left stale
refreshes within its cache TTL. So nothing here raises, and the log says what failed (not configured, an HTTP status,
or the exception's type) but never the secret.
"""

import json
import logging
import urllib.error
import urllib.request

from pydantic import SecretStr

logger = logging.getLogger("guthub_api.revalidate")

TIMEOUT = 5


def revalidate_site(url: str | None, secret: SecretStr | None, *, tags: list[str], paths: list[str]) -> bool:
    """POST one revalidation request. True on a 2xx answer; False, with a log line, otherwise."""
    target = (url or "").strip()
    token = secret.get_secret_value().strip() if secret is not None else ""
    if not target or not token:
        logger.info("revalidation skipped: not configured")
        return False
    # The site sets trailingSlash and answers a POST without one with a 308, which urllib does not follow.
    if "?" not in target and not target.endswith("/"):
        target += "/"
    request = urllib.request.Request(
        target,
        data=json.dumps({"tags": tags, "paths": paths}).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
    except Exception as exc:  # a timeout, a refused connection, a bad URL: logged, never raised
        logger.warning("revalidation failed", extra={"error": type(exc).__name__})
        return False
    if 200 <= status < 300:
        return True
    logger.warning("revalidation failed", extra={"status": status})
    return False
