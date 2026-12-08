#!/usr/bin/env bash
# Read-only database catalog assertions after the migrations step (called by .github/workflows/deploy.yml, step
# "Assert database catalog after migrations"; runs for staging and production). The SQL is scripts/assert-db-catalog.sql:
#   (a) every app table with a hidden_at column: every view that reads it, directly or through other views, is safe
#       (its definition filters on "hidden_at IS NULL", or it only reads safe views), except the views on the explicit
#       schema-qualified allowlist in the SQL file;
#   (b) every allowlisted view exists, and the roles anon and authenticated have no SELECT on it;
#   (c) app.papers, app.news and app.news_events each have the display_title CHECK (null, or 1 to 30 characters), compared
#       as a whole definition.
# Known limit: the filter is a text match on pg_get_viewdef(), not a proof (for example "WHERE true OR hidden_at IS NULL"
# counts as filtered). A behavioural check on the CI database is a follow-up in #443.
#
# Needs: PROJECT, SUPABASE_REF, SUPABASE_POOLER (job-level env in deploy.yml, the same values the migrations step uses),
# gcloud authenticated as the deployer, and psql. The database password is read from the Secret Manager secret
# supabase-db-password (no new secret or variable) and handed to psql directly as PGPASSWORD, together with PGHOST,
# PGPORT, PGUSER, PGDATABASE and PGSSLMODE=require: it is never put into a URL and never percent-decoded. The password is
# masked with ::add-mask::. For the connection, psql is started from a subshell that sets the PG* variables with the
# builtin export and then exec's psql, so no external command (such as env) has the password in its argv. psql's own
# output is never printed: the log only gets true or false per check, plus the failing constraint, table, view or role
# names (the psql version is printed once, it is not a secret).
#
# The whole query runs in BEGIN READ ONLY ... ROLLBACK and reads only the catalog (no application row is selected).
# Exit 0 only when every check is true; exit 2 when psql is missing on the runner; every other failure exits 1. A missing check or filter, an empty result (no hidden_at table, no
# constraint, no output), a psql or connection error, or any output line the script does not understand exits 1.
# The step runs after the migrations, so a failure leaves the migrations applied and stops the deploy before the images.
#
# Structure: logic is in functions so that scripts/assert-db-catalog.test.sh can source this file and call
# catalog_assert_url with a test database URL. When executed (as deploy.yml does) the guard at the bottom reads the
# password from the secret. Command-line arguments are rejected.
set +ex
set -uo pipefail

# Startup hardening, best effort (same idea as scripts/revalidate-after-deploy.sh, #443). deploy.yml starts this file
# with bash --noprofile --norc -p, which makes bash ignore BASH_ENV, imported functions and SHELLOPTS; this block is the
# second layer, for a shell that was started without -p. A BASH_ENV file could otherwise pre-define one of the functions
# below (for example a catalog_assert_run that just returns 0) or shadow a builtin with a function (for example a
# builtin() that returns 1, which would blind the checks below), and the definitions here would fail silently because
# there is no set -e. What this does, in order:
#   1. set -o posix makes the special builtins (unset, readonly, trap, eval, set, ...) win over same-named functions;
#   2. drop the functions that shadow builtins this block uses, then refuse (exit 1, ::error::) if any readonly function
#      is already defined, then remove every other inherited function, so nothing from BASH_ENV or the environment is left;
#   3. switch alias expansion off, drop DEBUG/RETURN/ERR traps, switch the builtins used here back on;
#   4. refuse if any variable this script defines already exists;
#   5. leave posix mode, define the functions, and make them readonly right after their definition.
# It cannot defend against a shell that was tampered with before the first command of this file runs (for example a
# function named set, or enable -n enable).
set -o posix
unset -f builtin command declare compgen enable shopt printf echo read cd dirname pwd 2> /dev/null
catalog_startup_problem=""
if [ -n "$(declare -Fr 2> /dev/null)" ]; then
  catalog_startup_problem="a readonly function is already defined"
else
  for catalog_fn in $(compgen -A function); do
    unset -f "$catalog_fn" 2> /dev/null
  done
fi
eval 'shopt -u expand_aliases' 2> /dev/null || true
eval 'trap - DEBUG RETURN ERR' 2> /dev/null || true
for catalog_builtin in set unset declare enable readonly trap eval export local exit return shopt; do
  builtin enable "$catalog_builtin" 2> /dev/null || true
done
unset catalog_builtin catalog_fn
for catalog_var in CATALOG_SQL_FILE CATALOG_PG_HOST CATALOG_PG_PORT CATALOG_PG_USER CATALOG_PG_PASSWORD CATALOG_PG_DATABASE CATALOG_PG_SSLMODE; do
  if builtin declare -p "$catalog_var" > /dev/null 2>&1; then
    catalog_startup_problem="variable $catalog_var is already defined"
  fi
done
if [ -n "$catalog_startup_problem" ]; then
  echo "::error::Refusing to run: $catalog_startup_problem before this script defined it (for example via BASH_ENV)."
  exit 1
fi
unset catalog_var catalog_startup_problem
set +o posix

CATALOG_SQL_FILE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/assert-db-catalog.sql"
readonly CATALOG_SQL_FILE

# catalog_label <check_name>: the log label of a check.
catalog_label() {
  case "$1" in
    hidden_at_filter) echo "hidden_at filter on public views" ;;
    display_title_check) echo "display_title check constraints" ;;
    allowlist_view_exists) echo "allowlisted views exist" ;;
    allowlist_no_public_select) echo "anon/authenticated have no SELECT on allowlisted views" ;;
  esac
}
readonly -f catalog_label

# CATALOG_PG_*: the connection handed to psql. The deploy entry point sets them from the secret and the deploy
# environment. The tests can also set them by calling catalog_assert_url with a database URL.
CATALOG_PG_HOST="" CATALOG_PG_PORT="" CATALOG_PG_USER="" CATALOG_PG_PASSWORD="" CATALOG_PG_DATABASE="" CATALOG_PG_SSLMODE=""

# catalog_pg_unescape <string>: percent-decode like libpq does for a URI (%41 -> A). Only used for a test-supplied URL.
catalog_pg_unescape() {
  local s="$1"
  s="${s//\\/\\\\}"
  printf '%b' "${s//\%/\\x}"
}
readonly -f catalog_pg_unescape

# catalog_parse_url <url>: split postgresql://user:password@host:port/dbname?sslmode=x into the CATALOG_PG_* variables.
# Used by the tests only (they start local databases from a URL); the deploy path never builds or parses a URL, so the
# password is never percent-decoded there. The last "@" separates user info from the host, so a "@" in a password is
# fine. No IPv6 literals; query parameters other than sslmode are ignored. sslmode defaults to require. Returns 1
# without printing the value when the URL does not have the expected shape.
catalog_parse_url() {
  local url="$1" rest userinfo hostpath hostport path query
  case "$url" in
    postgresql://*) rest="${url#postgresql://}" ;;
    postgres://*) rest="${url#postgres://}" ;;
    *) return 1 ;;
  esac
  case "$rest" in *@*/*) ;; *) return 1 ;; esac
  userinfo="${rest%@*}"
  hostpath="${rest##*@}"
  case "$userinfo" in *:*) ;; *) return 1 ;; esac
  hostport="${hostpath%%/*}"
  path="${hostpath#*/}"
  query=""
  case "$path" in *\?*) query="${path#*\?}"; path="${path%%\?*}" ;; esac
  case "$hostport" in *:*) CATALOG_PG_HOST="${hostport%:*}"; CATALOG_PG_PORT="${hostport##*:}" ;; *) CATALOG_PG_HOST="$hostport"; CATALOG_PG_PORT=5432 ;; esac
  CATALOG_PG_USER="$(catalog_pg_unescape "${userinfo%%:*}")"
  CATALOG_PG_PASSWORD="$(catalog_pg_unescape "${userinfo#*:}")"
  CATALOG_PG_DATABASE="$(catalog_pg_unescape "$path")"
  CATALOG_PG_SSLMODE="require"
  case "&$query&" in *'&sslmode='*) CATALOG_PG_SSLMODE="${query#*sslmode=}"; CATALOG_PG_SSLMODE="${CATALOG_PG_SSLMODE%%&*}" ;; esac
  [ -n "$CATALOG_PG_HOST" ] && [ -n "$CATALOG_PG_USER" ] && [ -n "$CATALOG_PG_DATABASE" ] && [ -n "$CATALOG_PG_PORT" ] || return 1
  case "$CATALOG_PG_PORT" in *[!0-9]*) return 1 ;; esac
  return 0
}
readonly -f catalog_parse_url

# catalog_read_secret: set CATALOG_PG_* for the deploy connection (deploy entry point). The password comes from the
# existing Secret Manager secret supabase-db-password and goes straight into CATALOG_PG_PASSWORD (no URL, no decoding).
# The password is masked first. Returns 1 when the secret cannot be read.
catalog_read_secret() {
  local password
  password="$(gcloud secrets versions access latest --secret=supabase-db-password --project="${PROJECT:?PROJECT is not set}")" || {
    echo "::error::Could not read supabase-db-password from Secret Manager."
    return 1
  }
  if [ -z "$password" ]; then
    echo "::error::supabase-db-password is empty"
    return 1
  fi
  echo "::add-mask::$password"
  CATALOG_PG_PASSWORD="$password"
  CATALOG_PG_HOST="${SUPABASE_POOLER:?SUPABASE_POOLER is not set}"
  CATALOG_PG_PORT=5432
  CATALOG_PG_USER="postgres.${SUPABASE_REF:?SUPABASE_REF is not set}"
  CATALOG_PG_DATABASE=postgres
  CATALOG_PG_SSLMODE=require
}
readonly -f catalog_read_secret

# catalog_psql_available: true when psql is on PATH.
catalog_psql_available() {
  command -v psql > /dev/null 2>&1
}
readonly -f catalog_psql_available

# catalog_psql_missing_error: the message for a runner without psql (exit code 2, distinct from an assertion failure).
catalog_psql_missing_error() {
  echo "::error::psql is missing on this runner (not found on PATH); the catalog assertion cannot run. Nothing was read from the database. Install the PostgreSQL client on the runner; this is not an assertion failure."
}
readonly -f catalog_psql_missing_error

# catalog_assert_run: run the assertions with the CATALOG_PG_* connection.
catalog_assert_run() {
  local out rc check ok name
  local checks="hidden_at_filter allowlist_view_exists allowlist_no_public_select display_title_check" c
  local bad=0 verdict=0 dt_shape_bad=0
  local -a dt_names=()

  if [ ! -r "$CATALOG_SQL_FILE" ]; then
    echo "::error::Catalog assertion SQL is missing: scripts/assert-db-catalog.sql"
    return 1
  fi
  if ! catalog_psql_available; then
    catalog_psql_missing_error
    return 2
  fi
  if [ -z "$CATALOG_PG_HOST" ] || [ -z "$CATALOG_PG_USER" ] || [ -z "$CATALOG_PG_DATABASE" ]; then
    echo "::error::No database connection for the catalog assertion."
    return 1
  fi

  rc=0
  out="$({
    printf 'BEGIN READ ONLY;\n'
    printf "SET LOCAL statement_timeout = '30s';\n"
    cat "$CATALOG_SQL_FILE"
    printf 'ROLLBACK;\n'
  } | (
    unset PGSERVICE PGSERVICEFILE PGOPTIONS PGPASSFILE PGSSLROOTCERT
    export PGHOST="$CATALOG_PG_HOST" PGPORT="$CATALOG_PG_PORT" PGUSER="$CATALOG_PG_USER" PGPASSWORD="$CATALOG_PG_PASSWORD" PGDATABASE="$CATALOG_PG_DATABASE" PGSSLMODE="${CATALOG_PG_SSLMODE:-require}" PGCONNECT_TIMEOUT=20 PGAPPNAME=deploy-catalog-assert
    exec psql -X -q -A -t -v ON_ERROR_STOP=1 -f -
  ) 2>/dev/null)" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "::error::Catalog assertion could not run (psql exit $rc: connection failed or the query was rejected). psql output is not printed; rerun the deploy or run scripts/assert-db-catalog.sql by hand in a read-only transaction."
    return 1
  fi

  local rows_hidden_at_filter=0 rows_allowlist_view_exists=0 rows_allowlist_no_public_select=0 rows_display_title_check=0
  local failed_hidden_at_filter="" failed_allowlist_view_exists="" failed_allowlist_no_public_select="" failed_display_title_check=""

  while IFS='|' read -r check ok name; do
    [ -z "$check$ok$name" ] && continue
    case "$check:$ok" in
      hidden_at_filter:t) rows_hidden_at_filter=$((rows_hidden_at_filter + 1)) ;;
      hidden_at_filter:f)
        rows_hidden_at_filter=$((rows_hidden_at_filter + 1))
        failed_hidden_at_filter="$failed_hidden_at_filter ${name:-?}"
        ;;
      allowlist_view_exists:t) rows_allowlist_view_exists=$((rows_allowlist_view_exists + 1)) ;;
      allowlist_view_exists:f)
        rows_allowlist_view_exists=$((rows_allowlist_view_exists + 1))
        failed_allowlist_view_exists="$failed_allowlist_view_exists ${name:-?}"
        ;;
      allowlist_no_public_select:t) rows_allowlist_no_public_select=$((rows_allowlist_no_public_select + 1)) ;;
      allowlist_no_public_select:f)
        rows_allowlist_no_public_select=$((rows_allowlist_no_public_select + 1))
        failed_allowlist_no_public_select="$failed_allowlist_no_public_select ${name:-?}"
        ;;
      display_title_check:t)
        rows_display_title_check=$((rows_display_title_check + 1))
        dt_names+=("$name")
        ;;
      display_title_check:f)
        rows_display_title_check=$((rows_display_title_check + 1))
        dt_names+=("$name")
        failed_display_title_check="$failed_display_title_check ${name:-?}"
        ;;
      *) bad=$((bad + 1)) ;;
    esac
  done <<< "$out"

  if [ "$bad" -gt 0 ]; then
    echo "::error::Catalog assertion returned $bad output line(s) the script does not understand (not printed); failing."
    return 1
  fi

  # L6: display_title_check must have exactly 3 rows, one each for app.papers, app.news and app.news_events.
  if [ "$rows_display_title_check" -ne 3 ]; then
    echo "::error::display_title check constraints: false (expected exactly 3 rows, got $rows_display_title_check)"
    verdict=1
    dt_shape_bad=1
  else
    local want seen
    for want in app.papers app.news app.news_events; do
      seen=0
      for name in ${dt_names[@]+"${dt_names[@]}"}; do
        [ "$name" = "$want" ] && seen=$((seen + 1))
      done
      if [ "$seen" -ne 1 ]; then
        echo "::error::display_title check constraints: false (expected exactly one row for $want, got $seen)"
        verdict=1
        dt_shape_bad=1
      fi
    done
  fi

  for c in $checks; do
    local rows_var="rows_$c" failed_var="failed_$c" rows failed
    rows="${!rows_var}"
    failed="${!failed_var}"
    if [ "$rows" -eq 0 ]; then
      if [ "$c" = display_title_check ]; then
        continue  # already reported above (0 rows)
      fi
      echo "::error::$(catalog_label "$c"): false (the query returned nothing to verify)"
      verdict=1
    elif [ -n "$failed" ]; then
      echo "::error::$(catalog_label "$c"): false; failing:$failed"
      verdict=1
    elif [ "$c" = display_title_check ] && [ "$dt_shape_bad" -ne 0 ]; then
      :  # already reported above (wrong row count or names)
    else
      echo "$(catalog_label "$c"): true"
    fi
  done
  return "$verdict"
}
readonly -f catalog_assert_run

# catalog_assert_url <database url>: test entry. Parses the URL (test databases only) and runs the assertions.
catalog_assert_url() {
  if ! catalog_parse_url "${1:-}"; then
    echo "::error::The database URL is not postgresql://user:password@host[:port]/dbname[?sslmode=...] (value not printed)."
    return 1
  fi
  catalog_assert_run
}
readonly -f catalog_assert_url

# Entry point when executed. Command-line arguments are rejected.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  if [ "$#" -gt 0 ]; then
    echo "::error::assert-db-catalog.sh takes no arguments; the database comes from the deploy environment."
    exit 1
  fi
  # First check after the startup block and the argument check: psql must exist on the runner. This is a runner/setup
  # problem, not a failed assertion, so it has its own message and its own exit code (2). It runs before the database
  # password is read.
  if ! catalog_psql_available; then
    catalog_psql_missing_error
    exit 2
  fi
  psql --version
  catalog_read_secret || exit 1
  catalog_assert_run
  exit $?
fi
