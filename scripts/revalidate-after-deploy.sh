#!/usr/bin/env bash
# Purge the web's 1-hour fetch cache after a deploy applied migrations (called by .github/workflows/deploy.yml,
# step "Revalidate the site after migrations"). POSTs {"tags":["guthub-content"]} to <SITE_ORIGIN>/api/revalidate/.
#
# Needs: PROJECT (Google Cloud project), DEPLOY_ENVIRONMENT (inputs.environment), SITE_ORIGIN_EXPLICIT (vars.LINE_SITE_ORIGIN, no fallback), and gcloud already authenticated as the
# deployer, which can read the revalidate-secret secret. The secret only lives in an environment variable and reaches
# curl on stdin; it is never put on the command line, in a file, or in the log (except the ::add-mask:: directive).
#
# Exit 0 only on HTTP 2xx. Anything else (3xx such as the 308 Next.js answers without a trailing slash, 4xx, 5xx,
# connection errors, an empty secret, gcloud failing) exits 1 and fails the deploy run. Migrations are not rolled back.
set +x
set -uo pipefail

# Guard: only the production deploy, and only when the site origin is configured explicitly (vars.LINE_SITE_ORIGIN),
# never the 'https://guthub.tw' fallback in deploy.yml. Otherwise skip without reading the secret or calling the site.
if [ "${DEPLOY_ENVIRONMENT:-}" != "production" ]; then
  echo "::notice::Post-deploy revalidate skipped: deploy environment is '${DEPLOY_ENVIRONMENT:-}' (only production)."
  exit 0
fi
if [ -z "${SITE_ORIGIN_EXPLICIT:-}" ]; then
  echo "::notice::Post-deploy revalidate skipped: LINE_SITE_ORIGIN is not set for this environment (the https://guthub.tw fallback is not used)."
  exit 0
fi

GUTHUB_REVALIDATE_SECRET="$(gcloud secrets versions access latest --secret=revalidate-secret --project="${PROJECT:?PROJECT is not set}")" || {
  echo "::error::Could not read revalidate-secret from Secret Manager. Migrations are applied; rerun this deploy later or POST to /api/revalidate/ by hand."
  exit 1
}
if [ -z "$GUTHUB_REVALIDATE_SECRET" ]; then
  echo "::error::revalidate-secret is empty"
  exit 1
fi
echo "::add-mask::$GUTHUB_REVALIDATE_SECRET"
export GUTHUB_REVALIDATE_SECRET

# Trailing slash: Next.js trailingSlash answers 308 on POST without it.
URL="$SITE_ORIGIN_EXPLICIT"
URL="${URL%/}/api/revalidate/"

STATUS="$(printf 'Authorization: Bearer %s\n' "$GUTHUB_REVALIDATE_SECRET" | curl -sS -f -o /dev/null \
  -w '%{http_code}' -H @- -X POST -H 'Content-Type: application/json' \
  --data '{"tags":["guthub-content"]}' --max-time 30 "$URL")" || STATUS="${STATUS:-000}"

case "$STATUS" in
  2??)
    echo "Revalidated guthub-content at $URL (HTTP $STATUS)"
    ;;
  *)
    echo "::error::Revalidating $URL failed (HTTP $STATUS). Migrations are applied; rerun this deploy or POST to $URL by hand."
    exit 1
    ;;
esac
