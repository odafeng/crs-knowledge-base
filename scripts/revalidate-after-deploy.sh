#!/usr/bin/env bash
# Purge the web's 1-hour fetch cache after a deploy applied migrations (called by .github/workflows/deploy.yml,
# step "Revalidate the site after migrations"). POSTs {"tags":["guthub-content"]} to <DEPLOY_REVALIDATE_ORIGIN>/api/revalidate/.
#
# Needs: PROJECT (Google Cloud project), DEPLOY_ENVIRONMENT (inputs.environment), DEPLOY_REVALIDATE_ORIGIN (vars.DEPLOY_REVALIDATE_ORIGIN, no fallback), and gcloud already authenticated as the
# deployer, which can read the revalidate-secret secret. The origin must be on a fixed allowlist (see below). The secret only lives in an environment variable and reaches
# curl on stdin; it is never put on the command line, in a file, or in the log (except the ::add-mask:: directive).
#
# Exit 0 only on HTTP 2xx. Anything else (3xx such as the 308 Next.js answers without a trailing slash, 4xx, 5xx,
# connection errors, an empty secret, gcloud failing) exits 1 and fails the deploy run. Migrations are not rolled back.
set +x
set -uo pipefail

# Origin allowlist: the Bearer secret is only ever sent to one of these exact origins, fixed here in the script.
# REVALIDATE_ALLOWED_ORIGINS (space separated) is a test-only override for scripts/revalidate-after-deploy.test.sh, whose
# stubs listen on https://127.0.0.1:<port>. deploy.yml never sets it (the test checks the step's env and deploy.yml).
# An empty value falls back to the built-in list.
ALLOWED_ORIGINS="${REVALIDATE_ALLOWED_ORIGINS:-https://guthub.tw https://www.guthub.tw}"

# Guard, second layer (the step's if: in deploy.yml already limits the step to production). Anything other than
# production is skipped. In production, a missing DEPLOY_REVALIDATE_ORIGIN (vars.DEPLOY_REVALIDATE_ORIGIN, no fallback)
# or one that is not exactly an allowed origin fails the step. The only normalisation is dropping one trailing slash, so
# http://, userinfo (https://a@guthub.tw), a port, a path, a query and look-alike hosts are all rejected. All of this
# happens before the secret is read or any network call is made; the rejected value is not echoed (it could carry userinfo).
if [ "${DEPLOY_ENVIRONMENT:-}" != "production" ]; then
  echo "::notice::Post-deploy revalidate skipped: deploy environment is '${DEPLOY_ENVIRONMENT:-}' (only production)."
  exit 0
fi
if [ -z "${DEPLOY_REVALIDATE_ORIGIN:-}" ]; then
  echo "::error::DEPLOY_REVALIDATE_ORIGIN is not set for the production environment. Set it to https://guthub.tw before enabling DEPLOY_REVALIDATE_ENABLED."
  exit 1
fi
ORIGIN="${DEPLOY_REVALIDATE_ORIGIN%/}"
ORIGIN_OK=0
for allowed in $ALLOWED_ORIGINS; do
  if [ "$ORIGIN" = "$allowed" ]; then ORIGIN_OK=1; fi
done
if [ "$ORIGIN_OK" != 1 ]; then
  echo "::error::DEPLOY_REVALIDATE_ORIGIN is not an allowed origin (must be exactly one of: $ALLOWED_ORIGINS; no http, userinfo, port or path)."
  exit 1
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

# Trailing slash: Next.js trailingSlash answers 308 on POST without it.
URL="$ORIGIN/api/revalidate/"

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
