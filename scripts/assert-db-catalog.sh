#!/usr/bin/env bash
# Read-only database catalog assertions after the migrations step (called by .github/workflows/deploy.yml, step
# "Assert database catalog after migrations"; runs for staging and production). The SQL is scripts/assert-db-catalog.sql:
#   (a) every app table with a hidden_at column has every non-admin view over it filtering on "hidden_at IS NULL";
#   (b) app.papers, app.news and app.news_events each have the display_title CHECK (null, or 1 to 30 characters).
#
# Needs: PROJECT, SUPABASE_REF, SUPABASE_POOLER (job-level env in deploy.yml, the same values the migrations step uses),
# gcloud authenticated as the deployer, and psql. The database URL is built exactly as in the migrations step, from the
# Secret Manager secret supabase-db-password (no new secret or variable). The password and the URL are masked with
# ::add-mask::, the URL is split into PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE/PGSSLMODE environment variables for psql
# (psql does not expand a URI in PGDATABASE, and a URI argument would show the password in argv; neither the URL nor the
# password is ever in argv, a file or the log), and psql's own output is never printed: the log only gets true or false per check, plus the failing constraint, table
# or view names.
#
# The whole query runs in BEGIN READ ONLY ... ROLLBACK and reads only the catalog (no application row is selected).
# Exit 0 only when both checks are true. A missing check or filter, an empty result (no hidden_at table, no
# constraint, no output), a psql or connection error, or any output line the script does not understand exits 1.
# The step runs after the migrations, so a failure leaves the migrations applied and stops the deploy before the images.
#
# Structure: logic is in functions so that scripts/assert-db-catalog.test.sh can source this file and call
# catalog_assert_main with a test database URL. When executed (as deploy.yml does) the guard at the bottom builds the
# URL from the secret. Command-line arguments are rejected.
set +ex
set -uo pipefail

# Startup hardening, best effort (same idea as scripts/revalidate-after-deploy.sh, #443). deploy.yml starts this file
# with bash --noprofile --norc -p, which makes bash ignore BASH_ENV, imported functions and SHELLOPTS; this block is the
# second layer, for a shell that was started without -p. A BASH_ENV file could otherwise pre-define one of the functions
# below (for example a catalog_assert_main that just returns 0) or shadow a builtin with a function (for example a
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
for catalog_var in CATALOG_SQL_FILE CATALOG_DB_URL CATALOG_PG_HOST CATALOG_PG_PASSWORD; do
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
  esac
}
readonly -f catalog_label

# catalog_pg_unescape <string>: percent-decode like libpq does for a URI (%41 -> A).
catalog_pg_unescape() {
  local s="$1"
  s="${s//\\/\\\\}"
  printf '%b' "${s//\%/\\x}"
}
readonly -f catalog_pg_unescape

# catalog_parse_url <url>: split postgresql://user:password@host:port/dbname?sslmode=x into CATALOG_PG_HOST, _PORT, _USER,
# _PASSWORD, _DATABASE and _SSLMODE. The last "@" separates user info from the host, so a "@" in a password is fine. No
# IPv6 literals and no query parameter other than sslmode (others are ignored). Returns 1 without printing the value when
# the URL does not have the expected shape.
CATALOG_PG_HOST="" CATALOG_PG_PORT="" CATALOG_PG_USER="" CATALOG_PG_PASSWORD="" CATALOG_PG_DATABASE="" CATALOG_PG_SSLMODE=""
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
  CATALOG_PG_SSLMODE=""
  case "&$query&" in *'&sslmode='*) CATALOG_PG_SSLMODE="${query#*sslmode=}"; CATALOG_PG_SSLMODE="${CATALOG_PG_SSLMODE%%&*}" ;; esac
  [ -n "$CATALOG_PG_HOST" ] && [ -n "$CATALOG_PG_USER" ] && [ -n "$CATALOG_PG_DATABASE" ] && [ -n "$CATALOG_PG_PORT" ] || return 1
  case "$CATALOG_PG_PORT" in *[!0-9]*) return 1 ;; esac
  return 0
}
readonly -f catalog_parse_url

# catalog_assert_main <database url>: run the assertions against that database.
catalog_assert_main() {
  local db_url="${1:-}" out rc check ok name
  local checks="hidden_at_filter display_title_check" c
  local rows_hidden_at_filter=0 rows_display_title_check=0 failed_hidden_at_filter="" failed_display_title_check=""
  local bad=0 verdict=0

  if [ -z "$db_url" ]; then
    echo "::error::No database URL for the catalog assertion."
    return 1
  fi
  if [ ! -r "$CATALOG_SQL_FILE" ]; then
    echo "::error::Catalog assertion SQL is missing: scripts/assert-db-catalog.sql"
    return 1
  fi
  if ! command -v psql >/dev/null 2>&1; then
    echo "::error::psql is not installed on this runner."
    return 1
  fi

  if ! catalog_parse_url "$db_url"; then
    echo "::error::The database URL is not postgresql://user:password@host[:port]/dbname[?sslmode=...] (value not printed)."
    return 1
  fi
  rc=0
  out="$({
    printf 'BEGIN READ ONLY;\n'
    printf "SET LOCAL statement_timeout = '30s';\n"
    cat "$CATALOG_SQL_FILE"
    printf 'ROLLBACK;\n'
  } | env -u PGSERVICE -u PGSERVICEFILE -u PGOPTIONS -u PGPASSFILE -u PGSSLROOTCERT \
    PGHOST="$CATALOG_PG_HOST" PGPORT="$CATALOG_PG_PORT" PGUSER="$CATALOG_PG_USER" PGPASSWORD="$CATALOG_PG_PASSWORD" \
    PGDATABASE="$CATALOG_PG_DATABASE" PGSSLMODE="${CATALOG_PG_SSLMODE:-prefer}" PGCONNECT_TIMEOUT=20 PGAPPNAME=deploy-catalog-assert \
    psql -X -q -A -t -v ON_ERROR_STOP=1 -f - 2>/dev/null)" || rc=$?
  if [ "$rc" -ne 0 ]; then
    echo "::error::Catalog assertion could not run (psql exit $rc: connection failed or the query was rejected). psql output is not printed; rerun the deploy or run scripts/assert-db-catalog.sql by hand in a read-only transaction."
    return 1
  fi

  while IFS='|' read -r check ok name; do
    [ -z "$check$ok$name" ] && continue
    case "$check:$ok" in
      hidden_at_filter:t) rows_hidden_at_filter=$((rows_hidden_at_filter + 1)) ;;
      hidden_at_filter:f)
        rows_hidden_at_filter=$((rows_hidden_at_filter + 1))
        failed_hidden_at_filter="$failed_hidden_at_filter ${name:-?}"
        ;;
      display_title_check:t) rows_display_title_check=$((rows_display_title_check + 1)) ;;
      display_title_check:f)
        rows_display_title_check=$((rows_display_title_check + 1))
        failed_display_title_check="$failed_display_title_check ${name:-?}"
        ;;
      *) bad=$((bad + 1)) ;;
    esac
  done <<< "$out"

  if [ "$bad" -gt 0 ]; then
    echo "::error::Catalog assertion returned $bad output line(s) the script does not understand (not printed); failing."
    return 1
  fi

  for c in $checks; do
    local rows_var="rows_$c" failed_var="failed_$c" rows failed
    rows="${!rows_var}"
    failed="${!failed_var}"
    if [ "$rows" -eq 0 ]; then
      echo "::error::$(catalog_label "$c"): false (the query returned nothing to verify)"
      verdict=1
    elif [ -n "$failed" ]; then
      echo "::error::$(catalog_label "$c"): false; failing:$failed"
      verdict=1
    else
      echo "$(catalog_label "$c"): true"
    fi
  done
  return "$verdict"
}
readonly -f catalog_assert_main

# catalog_db_url: set CATALOG_DB_URL (same format and secret as the migrations step in deploy.yml). It is a global, not
# command-substitution output, so the ::add-mask:: lines reach the log before anything uses the value. The password and
# the URL are masked first. Returns 1 (CATALOG_DB_URL stays empty) when the secret cannot be read.
CATALOG_DB_URL=""
catalog_db_url() {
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
  CATALOG_DB_URL="postgresql://postgres.${SUPABASE_REF:?SUPABASE_REF is not set}:${password}@${SUPABASE_POOLER:?SUPABASE_POOLER is not set}:5432/postgres?sslmode=require"
  echo "::add-mask::$CATALOG_DB_URL"
}
readonly -f catalog_db_url

# Entry point when executed. Command-line arguments are rejected.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  if [ "$#" -gt 0 ]; then
    echo "::error::assert-db-catalog.sh takes no arguments; the database comes from the deploy environment."
    exit 1
  fi
  catalog_db_url || exit 1
  catalog_assert_main "$CATALOG_DB_URL"
  exit $?
fi
