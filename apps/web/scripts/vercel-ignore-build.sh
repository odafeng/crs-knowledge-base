#!/bin/sh
# Vercel Ignored Build Step for the web app (apps/web).
#
# Vercel runs this from the project's Root Directory (apps/web for both guthub and guthub-prod)
# through "ignoreCommand" in apps/web/vercel.json. Exit codes are Vercel's convention, not the Unix one:
#   exit 1 -> continue and build
#   exit 0 -> skip the build (deployment ends as "Canceled by Ignored Build Step")
#
# Rule: build only when something the web build uses changed between the last successful
# deployment on this branch ($VERCEL_GIT_PREVIOUS_SHA) and HEAD. Backend, docs/ADR and
# migration-only pushes are skipped.
#
# Fail open (build) whenever the comparison cannot be made: no previous SHA, a previous SHA that is
# not 7-40 hex characters, previous SHA not in the shallow clone and not fetchable, or git diff
# failing.
#
# Existing dashboard behaviour: guthub-prod cancels every preview deployment ("Only build
# production"). ignoreCommand in vercel.json overrides the dashboard command, so that rule is
# kept here and only for guthub-prod; the staging project guthub keeps its PR previews.

set -u

BUILD=1
SKIP=0

say() {
  printf 'vercel-ignore-build: %s\n' "$*"
}

# Paths (relative to the repository root) whose changes require a new web build.
#   apps/web                      the Next.js app, its package.json/.nvmrc and package-lock.json
#   contracts/openapi.yaml        source of apps/web/src/lib/api.generated.ts
#   contracts/taxonomy.json       source of apps/web/src/lib/taxonomy.generated.ts
#   contracts/search-terms.json   copied into apps/web/src/lib/search-terms.ts
#   apps/web/vercel.json            this configuration itself (both projects' Root Directory is apps/web)
WATCH_PATHS="apps/web contracts/openapi.yaml contracts/taxonomy.json contracts/search-terms.json apps/web/vercel.json"

# 1. guthub-prod: keep skipping preview deployments.
# VERCEL_PROJECT_NAME needs system environment variables to be exposed; when it is absent, fall
# back to VERCEL_PROJECT_ID (the guthub-prod project id, not a secret). Production deployments
# (VERCEL_ENV=production) are never skipped here.
GUTHUB_PROD_PROJECT_ID="prj_s11e4DO9oDypv6QDphBZ2bnXwMb4"
project="${VERCEL_PROJECT_NAME:-}"
is_guthub_prod=0
if [ -n "$project" ]; then
  [ "$project" = "guthub-prod" ] && is_guthub_prod=1
elif [ "${VERCEL_PROJECT_ID:-}" = "$GUTHUB_PROD_PROJECT_ID" ]; then
  is_guthub_prod=1
fi
if [ "$is_guthub_prod" = "1" ] && [ "${VERCEL_ENV:-}" = "preview" ]; then
  say "guthub-prod preview deployment; skipping (production-only project)."
  exit $SKIP
fi

# 2. Work from the repository root, wherever Vercel's Root Directory is.
repo_root=$(git rev-parse --show-toplevel 2>/dev/null) || {
  say "not inside a git repository; building."
  exit $BUILD
}
cd "$repo_root" || {
  say "cannot enter repository root; building."
  exit $BUILD
}

is_commit() {
  git cat-file -e "$1^{commit}" 2>/dev/null
}

# 3. Base commit: the last successful deployment on this branch. There is no HEAD^ fallback:
# VERCEL_GIT_PREVIOUS_SHA is empty on a branch's first deployment, and one push can carry several
# commits, so HEAD^..HEAD could miss earlier web changes. No known base -> build.
base="${VERCEL_GIT_PREVIOUS_SHA:-}"
if [ -z "$base" ]; then
  say "no previous deployment SHA; building."
  exit $BUILD
fi
# Accept only a hex object name of 7-40 characters before $base reaches any git command, so an
# option-like value, whitespace, a newline or a rev expression can never be passed to git.
# case matches the whole string (newlines included), unlike line-based grep; the explicit
# character list avoids locale-dependent ranges.
case "$base" in
  *[!0123456789abcdefABCDEF]*) base_ok=0 ;;
  *) base_ok=1 ;;
esac
if [ "$base_ok" != "1" ] || [ "${#base}" -lt 7 ] || [ "${#base}" -gt 40 ]; then
  say "previous deployment SHA has invalid format; building."
  exit $BUILD
fi
if ! is_commit "$base"; then
  # Vercel clones with --depth=10; try to fetch the missing base commit.
  say "previous deployment $base not in clone; fetching."
  git fetch --quiet --no-tags --depth=100 origin "$base" >/dev/null 2>&1 ||
    git fetch --quiet --no-tags --deepen=100 origin >/dev/null 2>&1 || true
fi
if ! is_commit "$base"; then
  say "previous deployment $base unreachable; building."
  exit $BUILD
fi

# 4. Compare.
# shellcheck disable=SC2086 # WATCH_PATHS is a deliberate space-separated list without globs.
git diff --quiet --end-of-options "$base" HEAD -- $WATCH_PATHS
case $? in
  0)
    say "no web changes between $base and HEAD; skipping."
    exit $SKIP
    ;;
  1)
    say "web changes between $base and HEAD; building."
    exit $BUILD
    ;;
  *)
    say "git diff failed; building."
    exit $BUILD
    ;;
esac
