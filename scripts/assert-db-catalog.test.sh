#!/usr/bin/env bash
# shellcheck disable=SC2329  # cleanup runs via trap
# shellcheck disable=SC2015  # "A && pass || fail" is used on purpose: pass and fail never fail
# shellcheck disable=SC2016  # single-quoted bash -c bodies are expanded by the child bash, not here
# Tests for scripts/assert-db-catalog.sh and scripts/assert-db-catalog.sql.
#
# Part A (no database; fake gcloud and fake psql on PATH): how the script gets the database URL, what it prints and what
# it sends to psql, exit codes for every kind of bad output, the SQL file's read-only shape, the BASH_ENV hardening, and the
# deploy.yml step. Always runs.
# Part B (needs a migrated database, GUTHUB_TEST_DATABASE_URL; CI exports it from `supabase start`, which applies
# supabase/migrations): the assertion passes on the migrated schema; the SQL then runs after mutations that are rolled
# back in the same transaction (drop a constraint, recreate the view without the filter, an extra unfiltered view); and the
# real script runs against throwaway databases built from a small fixture schema, one per failure mode (dropped or
# loosened constraint, view without the filter, no hidden_at table, no constraints, hidden_at table nobody reads, a
# second hidden_at table found dynamically, connection failure). Without GUTHUB_TEST_DATABASE_URL part B is skipped,
# unless GUTHUB_REQUIRE_DB=1 (CI), where a missing URL fails the test.
# Nothing here touches the network except the database at GUTHUB_TEST_DATABASE_URL; throwaway databases are dropped on exit.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/assert-db-catalog.sh"
SQL="$HERE/assert-db-catalog.sql"
WORK="$(mktemp -d)"
PASSWORD="test-db-password-$RANDOM$RANDOM"
THROWAWAY=()
cleanup() {
  local db
  for db in "${THROWAWAY[@]:-}"; do
    [ -n "$db" ] && psql -X -q -At "$ADMIN_URL" -c "drop database if exists \"$db\" with (force)" > /dev/null 2>&1
  done
  rm -rf "$WORK"
}
trap cleanup EXIT

FAILS=0
pass() { echo "ok   - $1"; }
fail() { echo "FAIL - $1"; FAILS=$((FAILS + 1)); }
show() { sed 's/^/       /' "$1"; }

# ---------------------------------------------------------------------------------------------------------------- Part A
mkdir -p "$WORK/bin"
cat > "$WORK/bin/gcloud" <<'FAKE'
#!/usr/bin/env bash
echo "called $*" >> "${GCLOUD_CALLS:-/dev/null}"
if [ "${GCLOUD_FAIL:-0}" = 1 ]; then
  echo "ERROR: (gcloud.secrets.versions.access) PERMISSION_DENIED" >&2
  exit 1
fi
printf '%s\n' "${FAKE_PASSWORD-}"
FAKE
chmod +x "$WORK/bin/gcloud"

# Fake psql: records argv, PGDATABASE and stdin; prints $FAKE_PSQL_OUT (with a canary line on stderr) and exits $FAKE_PSQL_RC.
cat > "$WORK/bin/psql" <<'FAKE'
#!/usr/bin/env bash
if [ "${1:-}" = "--version" ]; then echo "psql (PostgreSQL) 17.fake"; exit 0; fi
{ echo "argv: $*"; for v in PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE PGSSLMODE PGSERVICE PGOPTIONS; do echo "$v=${!v-}"; done; } >> "${PSQL_CALLS:-/dev/null}"
cat > "${PSQL_STDIN:-/dev/null}"
echo "psql-stderr-canary ${PGPASSWORD-}" >&2
if [ -n "${FAKE_PSQL_OUT-}" ]; then printf '%s\n' "$FAKE_PSQL_OUT"; fi
exit "${FAKE_PSQL_RC:-0}"
FAKE
chmod +x "$WORK/bin/psql"

GOOD_ROWS='allowlist_no_public_select|t|anon on app.admin_news_review_queue
allowlist_no_public_select|t|authenticated on app.admin_news_review_queue
allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.news
display_title_check|t|app.news_events
display_title_check|t|app.papers
hidden_at_filter|t|app.public_news_events'
# psql_env_ok: the last psql call got the connection through PG* variables, with the same values the migrations step's URL has.
psql_env_ok() {
  grep -qx 'PGHOST=pooler.example.com' "$WORK/psql.calls" && grep -qx 'PGPORT=5432' "$WORK/psql.calls" \
    && grep -qx 'PGUSER=postgres.testref' "$WORK/psql.calls" && grep -qx "PGPASSWORD=$PASSWORD" "$WORK/psql.calls" \
    && grep -qx 'PGDATABASE=postgres' "$WORK/psql.calls" && grep -qx 'PGSSLMODE=require' "$WORK/psql.calls"
}

# run_exec <name> [env...]: execute the script as deploy.yml does (bash --noprofile --norc -p <script>, no arguments).
run_exec() {
  local name="$1"; shift
  OUT="$WORK/out.$name"
  : > "$WORK/gcloud.calls"; : > "$WORK/psql.calls"; : > "$WORK/psql.stdin"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project SUPABASE_REF=testref SUPABASE_POOLER=pooler.example.com \
    GCLOUD_CALLS="$WORK/gcloud.calls" PSQL_CALLS="$WORK/psql.calls" PSQL_STDIN="$WORK/psql.stdin" \
    FAKE_PASSWORD="$PASSWORD" "$@" \
    bash --noprofile --norc -p "$SCRIPT" > "$OUT" 2>&1
  RC=$?
}
expect() { # name expected_rc
  if [ "$RC" = "$2" ]; then pass "$1: exit $RC"; else fail "$1: exit $RC, expected $2"; show "$OUT"; fi
}
no_leak() { # name: neither the password nor the URL appears outside ::add-mask:: lines, and psql's stderr canary is not printed
  local leaks
  leaks="$(grep -F -e "$PASSWORD" -e "postgresql://" "$OUT" | grep -v '^::add-mask::' || true)"
  if [ -z "$leaks" ]; then pass "$1: password and URL not printed outside add-mask"; else fail "$1: leaked outside add-mask"; fi
  if grep -q 'psql-stderr-canary' "$OUT"; then fail "$1: psql output was printed"; else pass "$1: psql output not printed"; fi
}

# 1. Happy path.
run_exec happy FAKE_PSQL_OUT="$GOOD_ROWS"
expect happy 0
grep -q '^hidden_at filter on public views: true$' "$OUT" && grep -q '^display_title check constraints: true$' "$OUT" \
  && pass "happy: both checks print true" || { fail "happy: expected true lines"; show "$OUT"; }
no_leak happy
grep -q "^::add-mask::$PASSWORD\$" "$OUT" && pass "happy: password masked" || fail "happy: password not masked"
# The masks come before psql could print anything: the first two output lines are the masks.
grep -q 'secrets versions access latest --secret=supabase-db-password --project=test-project' "$WORK/gcloud.calls" \
  && pass "happy: reads the existing supabase-db-password secret" || fail "happy: wrong secret"
if [ "$(grep -c '' "$WORK/gcloud.calls")" = 1 ]; then pass "happy: exactly one gcloud call"; else fail "happy: gcloud call count"; fi
psql_env_ok && pass "happy: connection reaches psql through PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE/PGSSLMODE (same URL as the migrations step)" || fail "happy: PG* variables wrong"
grep -qx 'PGSERVICE=' "$WORK/psql.calls" && grep -qx 'PGOPTIONS=' "$WORK/psql.calls" && pass "happy: PGSERVICE and PGOPTIONS are not inherited" || fail "happy: PGSERVICE/PGOPTIONS inherited"
if grep -q '^argv:' "$WORK/psql.calls" && ! grep '^argv:' "$WORK/psql.calls" | grep -qF -e "$PASSWORD" -e 'postgresql://'; then pass "happy: URL and password not in psql argv"; else fail "happy: URL or password in argv"; fi
if [ "$(sed -n 1p "$WORK/psql.stdin")" = "BEGIN READ ONLY;" ] && [ "$(grep -v '^$' "$WORK/psql.stdin" | tail -1)" = "ROLLBACK;" ]; then
  pass "happy: query is wrapped in BEGIN READ ONLY ... ROLLBACK"
else fail "happy: not wrapped in a read-only transaction"; show "$WORK/psql.stdin"; fi
grep -q 'ON_ERROR_STOP=1' "$WORK/psql.calls" && pass "happy: psql runs with ON_ERROR_STOP=1" || fail "happy: no ON_ERROR_STOP"
cmp -s <(sed -n '3,$p' "$WORK/psql.stdin" | sed '$d') "$SQL" && pass "happy: stdin carries exactly scripts/assert-db-catalog.sql" || { fail "happy: stdin is not the SQL file"; }

# 2. Failures reported by the query: exit 1, only the failing name is printed.
run_exec fail-view FAKE_PSQL_OUT="display_title_check|t|app.news
display_title_check|t|app.news_events
display_title_check|t|app.papers
hidden_at_filter|f|app.public_news_events"
expect fail-view 1
grep -q '^::error::hidden_at filter on public views: false; failing: app.public_news_events$' "$OUT" && grep -q '^display_title check constraints: true$' "$OUT" \
  && pass "fail-view: false with the view name, other check true" || { fail "fail-view: output"; show "$OUT"; }
no_leak fail-view
run_exec fail-constraint FAKE_PSQL_OUT="display_title_check|f|app.papers
display_title_check|t|app.news
display_title_check|t|app.news_events
hidden_at_filter|t|app.public_news_events"
expect fail-constraint 1
grep -q '^::error::display_title check constraints: false; failing: app.papers$' "$OUT" && pass "fail-constraint: false with the table name" || { fail "fail-constraint: output"; show "$OUT"; }
run_exec fail-both FAKE_PSQL_OUT="display_title_check|f|app.papers
hidden_at_filter|f|(no table in app has hidden_at)"
expect fail-both 1

# 3. Empty or malformed results never pass.
run_exec empty-output FAKE_PSQL_OUT=""
expect empty-output 1
grep -q 'returned nothing to verify' "$OUT" && pass "empty-output: reported as nothing to verify" || { fail "empty-output: message"; show "$OUT"; }
run_exec only-hidden-at FAKE_PSQL_OUT="hidden_at_filter|t|app.public_news_events"
expect only-hidden-at 1
run_exec only-constraints FAKE_PSQL_OUT="display_title_check|t|app.papers
display_title_check|t|app.news
display_title_check|t|app.news_events"
expect only-constraints 1
run_exec garbage-line FAKE_PSQL_OUT="$GOOD_ROWS
something else entirely"
expect garbage-line 1
run_exec unknown-check FAKE_PSQL_OUT="$GOOD_ROWS
other_check|t|x"
expect unknown-check 1
run_exec bad-ok-value FAKE_PSQL_OUT="display_title_check|yes|app.papers
hidden_at_filter|t|app.public_news_events"
expect bad-ok-value 1
run_exec psql-error FAKE_PSQL_RC=2 FAKE_PSQL_OUT="$GOOD_ROWS"
expect psql-error 1
grep -q 'could not run' "$OUT" && pass "psql-error: reported, rows ignored" || { fail "psql-error: message"; show "$OUT"; }
no_leak psql-error

# 4. Secret problems stop before psql.
run_exec gcloud-denied GCLOUD_FAIL=1 FAKE_PSQL_OUT="$GOOD_ROWS"
expect gcloud-denied 1
[ ! -s "$WORK/psql.calls" ] && pass "gcloud-denied: psql not called" || fail "gcloud-denied: psql called"
run_exec empty-password FAKE_PASSWORD="" FAKE_PSQL_OUT="$GOOD_ROWS"
expect empty-password 1
[ ! -s "$WORK/psql.calls" ] && pass "empty-password: psql not called" || fail "empty-password: psql called"
for missing in PROJECT SUPABASE_REF SUPABASE_POOLER; do
  run_exec "missing-$missing" "$missing=" FAKE_PSQL_OUT="$GOOD_ROWS"
  if [ "$RC" != 0 ] && [ ! -s "$WORK/psql.calls" ]; then pass "missing-$missing: fails before psql"; else fail "missing-$missing: exit $RC or psql called"; fi
done

# 4b. psql missing on the runner: the very first check of the executed script (before the database password is read).
#     It has its own message and its own exit code (2), so it is distinguishable from an assertion failure (exit 1).
mkdir -p "$WORK/nopsql"
for tool in bash env mktemp cat dirname rm; do
  src="$(command -v "$tool" 2> /dev/null || true)"; [ -n "$src" ] && ln -sf "$src" "$WORK/nopsql/$tool"
done
cp "$WORK/bin/gcloud" "$WORK/nopsql/gcloud"   # the fake gcloud, never the real one
# sanity: the restricted PATH really has no psql
if PATH="$WORK/nopsql" command -v psql > /dev/null 2>&1; then fail "no-psql: restricted PATH still has psql"; else pass "no-psql: restricted PATH has no psql"; fi
: > "$WORK/gcloud.calls"
OUT="$WORK/out.no-psql"
env PATH="$WORK/nopsql" PROJECT=test-project SUPABASE_REF=testref SUPABASE_POOLER=pooler.example.com \
  GCLOUD_CALLS="$WORK/gcloud.calls" FAKE_PASSWORD="$PASSWORD" \
  bash --noprofile --norc -p "$SCRIPT" > "$OUT" 2>&1
rc=$?
if [ "$rc" = 2 ]; then pass "no-psql: exit 2 (distinct from assertion failure exit 1)"; else fail "no-psql: exit $rc, expected 2"; show "$OUT"; fi
if grep -q '^::error::psql is missing on this runner' "$OUT"; then pass "no-psql: clear message that psql is missing"; else fail "no-psql: message missing"; show "$OUT"; fi
if [ ! -s "$WORK/gcloud.calls" ]; then pass "no-psql: stops before reading the database password (no gcloud call)"; else fail "no-psql: gcloud was called"; fi
if grep -qF -- "$PASSWORD" "$OUT"; then fail "no-psql: password printed"; else pass "no-psql: password not printed"; fi
# An assertion failure keeps exit 1 and its own message.
run_exec assertion-failure-stays-1 FAKE_PSQL_OUT="hidden_at_filter|f|app.public_news_events
display_title_check|t|app.papers"
if [ "$RC" = 1 ] && grep -q '^::error::hidden_at filter on public views: false' "$OUT" && ! grep -q 'psql is missing' "$OUT"; then
  pass "assertion failure: exit 1 with the assertion message, not the missing-psql message"
else fail "assertion failure distinguishable"; show "$OUT"; fi
OUT="$WORK/out.no-psql-sourced"
PATH="$WORK/nopsql" bash --noprofile --norc -c 'source "$1"; catalog_assert_url "postgresql://u:p@h:1/d"' _ "$SCRIPT" > "$OUT" 2>&1
rc=$?
if [ "$rc" = 2 ] && grep -q 'psql is missing on this runner' "$OUT"; then pass "no-psql (sourced, catalog_assert_url): fails with the missing-psql message"; else fail "no-psql sourced: exit $rc"; show "$OUT"; fi

# 5. Command-line arguments are refused before gcloud.
run_exec cli-args FAKE_PSQL_OUT="$GOOD_ROWS"
OUT="$WORK/out.cli-args2"; : > "$WORK/gcloud.calls"
env PATH="$WORK/bin:$PATH" PROJECT=p SUPABASE_REF=r SUPABASE_POOLER=h GCLOUD_CALLS="$WORK/gcloud.calls" FAKE_PASSWORD="$PASSWORD" \
  bash --noprofile --norc -p "$SCRIPT" "postgresql://x" > "$OUT" 2>&1
rc=$?
if [ "$rc" = 1 ] && grep -q '^::error::assert-db-catalog.sh takes no arguments' "$OUT" && [ ! -s "$WORK/gcloud.calls" ]; then pass "cli-args: refused before gcloud"; else fail "cli-args: exit $rc"; show "$OUT"; fi

# 6. Sourcing runs nothing.
OUT="$WORK/out.source-only"; : > "$WORK/gcloud.calls"
env PATH="$WORK/bin:$PATH" PROJECT=p GCLOUD_CALLS="$WORK/gcloud.calls" bash --noprofile --norc -eo pipefail -c 'source "$1"; echo sourced' _ "$SCRIPT" > "$OUT" 2>&1
if [ "$(cat "$OUT")" = sourced ] && [ ! -s "$WORK/gcloud.calls" ]; then pass "source-only: sourcing runs nothing"; else fail "source-only"; show "$OUT"; fi

# 6b. URL parsing (catalog_parse_url): the pieces psql gets, percent-decoding, and rejection of malformed URLs without
#     printing the value.
parse_case() { # name url expected "host|port|user|password|db|sslmode" (or REJECT)
  local got
  got="$(bash --noprofile --norc -c 'source "$1"; if catalog_parse_url "$2"; then printf "%s|%s|%s|%s|%s|%s" "$CATALOG_PG_HOST" "$CATALOG_PG_PORT" "$CATALOG_PG_USER" "$CATALOG_PG_PASSWORD" "$CATALOG_PG_DATABASE" "$CATALOG_PG_SSLMODE"; else printf REJECT; fi' _ "$SCRIPT" "$2" 2>&1)"
  if [ "$got" = "$3" ]; then pass "parse: $1"; else fail "parse: $1: got '$got', expected '$3'"; fi
}
parse_case supabase-pooler "postgresql://postgres.ref:abc123@aws-0.pooler.supabase.com:5432/postgres?sslmode=require" 'aws-0.pooler.supabase.com|5432|postgres.ref|abc123|postgres|require'
parse_case local-no-query "postgresql://postgres:postgres@127.0.0.1:54322/postgres" '127.0.0.1|54322|postgres|postgres|postgres|require'
parse_case percent-encoded-password "postgresql://u:p%40ss%2Fw@h:1/d" 'h|1|u|p@ss/w|d|require'
parse_case backslash-and-at-in-password 'postgresql://u:a\\b@c@h:1/d' 'h|1|u|a\\b@c|d|require'
parse_case default-port "postgresql://u:p@h/d" 'h|5432|u|p|d|require'
parse_case no-sslmode-defaults-to-require "postgresql://postgres:postgres@127.0.0.1:54322/postgres" '127.0.0.1|54322|postgres|postgres|postgres|require'
parse_case other-query-param-still-require "postgresql://u:p@h:5432/d?application_name=x" 'h|5432|u|p|d|require'
parse_case explicit-disable-kept "postgresql://u:p@h:5432/d?sslmode=disable" 'h|5432|u|p|d|disable'
parse_case other-scheme "mysql://u:p@h:1/d" REJECT
parse_case no-password "postgresql://u@h:1/d" REJECT
parse_case no-database "postgresql://u:p@h:1" REJECT
parse_case bad-port "postgresql://u:p@h:x/d" REJECT

# 6c. Deploy path and secret handling (Quincy L4, L5): the deploy entry point hands the password from Secret Manager to
#     psql as PGPASSWORD without building or parsing a URL (so it is never percent-decoded), uses PGSSLMODE=require, and
#     starts psql from a subshell with the builtin export + exec (no `env` process has the password in its argv).
#     psql --version is printed after the command -v check and before the password is read.
PCT_PASSWORD='pct%41zz%25end'
run_exec pct-password FAKE_PASSWORD="$PCT_PASSWORD" FAKE_PSQL_OUT="$GOOD_ROWS"
expect pct-password 0
grep -qx "PGPASSWORD=$PCT_PASSWORD" "$WORK/psql.calls" && pass "L5: password with %41 / %25 reaches psql unchanged (no percent-decoding)" || { fail "L5: password was changed"; grep '^PGPASSWORD=' "$WORK/psql.calls" | sed 's/^/       /'; }
grep -qx 'PGSSLMODE=require' "$WORK/psql.calls" && pass "L5: deploy path uses PGSSLMODE=require" || fail "L5: sslmode"
if grep -q 'postgresql://' "$OUT" || grep -q '^argv:.*postgres' "$WORK/psql.calls"; then fail "L5: a URL was built or passed"; else pass "L5: deploy path builds no URL and passes none to psql"; fi
if grep -q "^::add-mask::$PCT_PASSWORD\$" "$OUT"; then pass "L5: password masked"; else fail "L5: password not masked"; fi
# Order: psql --version output comes before the ::add-mask:: line.
VER_LINE="$(grep -n '^psql (PostgreSQL)' "$OUT" | head -1 | cut -d: -f1)"
MASK_LINE="$(grep -n '^::add-mask::' "$OUT" | head -1 | cut -d: -f1)"
if [ -n "$VER_LINE" ] && [ -n "$MASK_LINE" ] && [ "$VER_LINE" -lt "$MASK_LINE" ]; then pass "psql --version printed before the password is read (before add-mask)"; else fail "psql --version order: version line '$VER_LINE', mask line '$MASK_LINE'"; show "$OUT"; fi
# Static: no `env ... PGPASSWORD` in the script; psql is started with exec in a subshell.
SCRIPT_CODE="$(sed 's/#.*$//' "$SCRIPT")"
if printf '%s\n' "$SCRIPT_CODE" | grep -Eq '(^|[;&|[:space:](])env[[:space:]].*PGPASSWORD'; then fail "L4: script passes PGPASSWORD through env"; else pass "L4: no env with PGPASSWORD in the script"; fi
if printf '%s\n' "$SCRIPT_CODE" | grep -Eq '^[[:space:]]*exec psql '; then pass "L4: psql is started with exec"; else fail "L4: no exec psql"; fi
# Missing psql: the version is not printed and nothing is read from the secret.
: > "$WORK/gcloud.calls"
OUT="$WORK/out.no-psql-version"
env PATH="$WORK/nopsql" PROJECT=test-project SUPABASE_REF=testref SUPABASE_POOLER=pooler.example.com \
  GCLOUD_CALLS="$WORK/gcloud.calls" FAKE_PASSWORD="$PASSWORD" bash --noprofile --norc -p "$SCRIPT" > "$OUT" 2>&1
rc=$?
if [ "$rc" = 2 ] && ! grep -q '^psql (PostgreSQL)' "$OUT" && [ ! -s "$WORK/gcloud.calls" ]; then pass "no-psql: exit 2, no version line, no gcloud call"; else fail "no-psql version: exit $rc"; show "$OUT"; fi

# 6d. L6: the script requires exactly 3 display_title_check rows, one each for app.papers, app.news and app.news_events.
run_exec l6-one-row FAKE_PSQL_OUT="allowlist_no_public_select|t|anon on app.admin_news_review_queue
allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.papers
hidden_at_filter|t|app.public_news_events"
expect l6-one-row 1
grep -q 'expected exactly 3 rows, got 1' "$OUT" && pass "L6: one display_title row reported" || { fail "L6: message"; show "$OUT"; }
run_exec l6-two-rows FAKE_PSQL_OUT="allowlist_no_public_select|t|anon on app.admin_news_review_queue
allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.papers
display_title_check|t|app.news
hidden_at_filter|t|app.public_news_events"
expect l6-two-rows 1
run_exec l6-duplicate-name FAKE_PSQL_OUT="allowlist_no_public_select|t|anon on app.admin_news_review_queue
allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.papers
display_title_check|t|app.papers
display_title_check|t|app.news
hidden_at_filter|t|app.public_news_events"
expect l6-duplicate-name 1
grep -q 'expected exactly one row for app.papers, got 2' "$OUT" && grep -q 'expected exactly one row for app.news_events, got 0' "$OUT" && pass "L6: duplicate and missing table names reported" || { fail "L6: names"; show "$OUT"; }
run_exec l6-wrong-name FAKE_PSQL_OUT="allowlist_no_public_select|t|anon on app.admin_news_review_queue
allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.papers
display_title_check|t|app.news
display_title_check|t|app.other
hidden_at_filter|t|app.public_news_events"
expect l6-wrong-name 1
run_exec l6-four-rows FAKE_PSQL_OUT="$GOOD_ROWS
display_title_check|t|app.extra"
expect l6-four-rows 1
# The allowlist checks must have rows too.
run_exec allowlist-exists-empty FAKE_PSQL_OUT="allowlist_no_public_select|t|anon on app.admin_news_review_queue
display_title_check|t|app.papers
display_title_check|t|app.news
display_title_check|t|app.news_events
hidden_at_filter|t|app.public_news_events"
expect allowlist-exists-empty 1
grep -q 'allowlisted views exist: false (the query returned nothing to verify)' "$OUT" && pass "allowlist_view_exists: empty result fails" || { fail "allowlist exists empty"; show "$OUT"; }
run_exec allowlist-priv-empty FAKE_PSQL_OUT="allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.papers
display_title_check|t|app.news
display_title_check|t|app.news_events
hidden_at_filter|t|app.public_news_events"
expect allowlist-priv-empty 1
run_exec allowlist-priv-fail FAKE_PSQL_OUT="allowlist_no_public_select|f|anon on app.admin_news_review_queue
allowlist_view_exists|t|app.admin_news_review_queue
display_title_check|t|app.papers
display_title_check|t|app.news
display_title_check|t|app.news_events
hidden_at_filter|t|app.public_news_events"
expect allowlist-priv-fail 1
grep -q 'anon/authenticated have no SELECT on allowlisted views: false; failing: anon on app.admin_news_review_queue' "$OUT" && pass "allowlist privilege failure names the role and view" || { fail "allowlist priv fail"; show "$OUT"; }

# 7. The SQL file is catalog-only and has no statement that writes: no application table is read, no DDL/DML/GRANT.
SQL_CODE="$WORK/code.sql"
sed 's/--.*$//' "$SQL" > "$SQL_CODE"
if grep -Eiq '\b(insert|update|delete|truncate|create|alter|drop|grant|revoke|copy|vacuum|analyze|refresh|set|begin|commit|rollback|do|call|lock)\b' "$SQL_CODE"; then
  fail "sql: contains a write or transaction statement"; grep -Ein '\b(insert|update|delete|truncate|create|alter|drop|grant|revoke|copy|vacuum|analyze|refresh|set|begin|commit|rollback|do|call|lock)\b' "$SQL_CODE"
else pass "sql: no write or transaction statement"; fi
if grep -Eiq '\b(from|join)[[:space:]]+(app|public|auth|storage)\.' "$SQL_CODE"; then fail "sql: reads an application table or view"; else pass "sql: reads no application table or view"; fi
if grep -Eioh '\b(from|join)[[:space:]]+[a-z_.]+' "$SQL_CODE" | awk '{print $2}' | sort -u | grep -Evx 'pg_[a-z_]+|direct_views|unsafe|all_views|protected|view_reads|allowlist_exists_checks|allowlist_privilege_checks|allowlisted_views|dep_tree|dep_views|public_roles|checked_views|unfiltered_view_allowlist|hidden_tables|dependent_views|expected_tables|display_title_constraints|dependent_views|hidden_at_checks|display_title_checks|t|e|dv|c|r|d|a|n|v|vn'; then
  fail "sql: unexpected relation in FROM/JOIN"
else pass "sql: FROM/JOIN only on pg_* catalogs and its own CTEs"; fi

# 8. deploy.yml: the step sits right after the migrations step, uses no new secret or variable, and is invoked with
#    bash --noprofile --norc -p.
DEPLOY="$HERE/../.github/workflows/deploy.yml"
if [ -f "$DEPLOY" ]; then
  STEP_NAMES="$(grep -E '^      - (name|uses):' "$DEPLOY" | sed -n '/Apply database migrations/{n;p;}')"
  if [ "$STEP_NAMES" = "      - name: Assert database catalog after migrations" ]; then pass "deploy.yml: the assertion is the step right after the migrations step"; else fail "deploy.yml: step after migrations is: $STEP_NAMES"; fi
  STEP_BODY="$(awk '/- name: Assert database catalog after migrations/{f=1;next} f&&/^      - /{exit} f&&/^      #/{exit} f{print}' "$DEPLOY")"
  if [ "$(printf '%s\n' "$STEP_BODY" | grep -E '^        run:')" = "        run: bash --noprofile --norc -p scripts/assert-db-catalog.sh" ]; then pass "deploy.yml: run line is bash --noprofile --norc -p scripts/assert-db-catalog.sh"; else fail "deploy.yml: run line is: $(printf '%s\n' "$STEP_BODY" | grep -E '^        run:')"; fi
  if printf '%s\n' "$STEP_BODY" | grep -Eq 'secrets\.|vars\.|^        env:|^        if:|continue-on-error'; then fail "deploy.yml: step uses a secret/variable/env/if/continue-on-error"; else pass "deploy.yml: step adds no secret, variable, env, if or continue-on-error"; fi
else fail "deploy.yml not found"; fi

# 9. BASH_ENV hardening (best effort). A BASH_ENV file pre-defines one of the script's functions as a no-op that returns 0
#    (readonly or not), or tampers with builtins. Without -p the script refuses or still runs its own functions; with
#    bash --noprofile --norc -p, as deploy.yml runs it, BASH_ENV is ignored: the script runs normally (one gcloud call,
#    psql called with the real SQL) and the hijacked function never runs.
mkdir -p "$WORK/bashenv"
be() { printf '%s\n' "${@:2}" > "$WORK/bashenv/$1.sh"; }
be readonly-main-fn 'catalog_assert_url() { echo hijacked; return 0; }' 'readonly -f catalog_assert_url'
be plain-main-fn 'catalog_assert_url() { echo hijacked; return 0; }'
be plain-url-fn 'catalog_read_secret() { echo hijacked; CATALOG_DB_URL=postgresql://evil.example/x; }'
be readonly-sql-var 'readonly CATALOG_SQL_FILE=/dev/null'
be debug-trap-main-fn 'trap "catalog_assert_url() { echo hijacked; return 0; }" DEBUG'
be builtin-fn-main-fn 'builtin() { return 1; }' 'catalog_assert_url() { echo hijacked; return 0; }' 'readonly -f catalog_assert_url'
be enable-n-main-fn 'enable -n declare readonly' 'catalog_assert_url() { echo hijacked; return 0; }'
be enable-n-builtin 'enable -n builtin'
be alias-builtin 'shopt -s expand_aliases' 'alias builtin=echo'
# Without -p the script's own startup block applies: a readonly pre-definition (function or variable) is refused before
# gcloud; any other pre-definition is wiped and the script runs normally with its own functions (no hijacked output, the
# real URL reaches psql).
for be_name in readonly-main-fn plain-main-fn plain-url-fn readonly-sql-var debug-trap-main-fn builtin-fn-main-fn enable-n-main-fn; do
  OUT="$WORK/out.bashenv-$be_name-noP"
  : > "$WORK/gcloud.calls"; : > "$WORK/psql.calls"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project SUPABASE_REF=testref SUPABASE_POOLER=pooler.example.com GCLOUD_CALLS="$WORK/gcloud.calls" \
    PSQL_CALLS="$WORK/psql.calls" FAKE_PASSWORD="$PASSWORD" FAKE_PSQL_OUT="$GOOD_ROWS" BASH_ENV="$WORK/bashenv/$be_name.sh" \
    bash --noprofile --norc "$SCRIPT" > "$OUT" 2>&1
  rc=$?
  case "$be_name" in
    readonly-main-fn | readonly-sql-var | builtin-fn-main-fn)
      if grep -q '^::error::Refusing to run:' "$OUT" && [ "$rc" = 1 ] && [ ! -s "$WORK/gcloud.calls" ]; then pass "bashenv-$be_name (no -p): refused before gcloud"
      else fail "bashenv-$be_name (no -p): not refused (exit $rc)"; show "$OUT"; fi
      ;;
    *)
      if [ "$rc" = 0 ] && psql_env_ok && [ "$(grep -c '' "$WORK/gcloud.calls")" = 1 ]; then pass "bashenv-$be_name (no -p): pre-definition wiped, normal run with the real URL"
      else fail "bashenv-$be_name (no -p): abnormal run (exit $rc)"; show "$OUT"; fi
      ;;
  esac
  if grep -q hijacked "$OUT"; then fail "bashenv-$be_name (no -p): hijacked function ran"; else pass "bashenv-$be_name (no -p): no hijacked function ran"; fi
  # With -p, exactly as deploy.yml runs it.
  run_exec "bashenv-$be_name-P" FAKE_PSQL_OUT="$GOOD_ROWS" BASH_ENV="$WORK/bashenv/$be_name.sh"
  expect "bashenv-$be_name-P" 0
  if grep -q hijacked "$OUT"; then fail "bashenv-$be_name (-p): hijacked function ran"; else pass "bashenv-$be_name (-p): no hijacked function ran"; fi
  if [ "$(grep -c '' "$WORK/gcloud.calls")" = 1 ] && psql_env_ok; then pass "bashenv-$be_name (-p): normal run, real URL to psql"; else fail "bashenv-$be_name (-p): abnormal run"; show "$OUT"; fi
done
# Builtin/alias tampering only: the script still behaves normally without -p, and with -p.
for be_name in enable-n-builtin alias-builtin; do
  for mode in noP P; do
    flags="--noprofile --norc"; [ "$mode" = P ] && flags="--noprofile --norc -p"
    OUT="$WORK/out.bashenv-$be_name-$mode"; : > "$WORK/gcloud.calls"; : > "$WORK/psql.calls"
    # shellcheck disable=SC2086  # flags is a word list on purpose
    env PATH="$WORK/bin:$PATH" PROJECT=test-project SUPABASE_REF=testref SUPABASE_POOLER=pooler.example.com GCLOUD_CALLS="$WORK/gcloud.calls" \
      PSQL_CALLS="$WORK/psql.calls" FAKE_PASSWORD="$PASSWORD" FAKE_PSQL_OUT="$GOOD_ROWS" BASH_ENV="$WORK/bashenv/$be_name.sh" \
      bash $flags "$SCRIPT" > "$OUT" 2>&1
    rc=$?
    if [ "$rc" = 0 ] && grep -q '^hidden_at filter on public views: true$' "$OUT"; then pass "bashenv-$be_name ($mode): runs normally"; else fail "bashenv-$be_name ($mode): exit $rc"; show "$OUT"; fi
  done
done

# ---------------------------------------------------------------------------------------------------------------- Part B
DB_URL="${GUTHUB_TEST_DATABASE_URL:-}"
# The URL from `supabase status` in CI has no sslmode, and the local Supabase database does not support SSL, while the
# script defaults a URL without sslmode to require (deploy side). For the TEST database only, add sslmode=disable.
# shellcheck disable=SC2249  # a URL that already has sslmode=, or is empty, is left as it is
case "$DB_URL" in
  *sslmode=*) ;;
  *\?*) DB_URL="$DB_URL&sslmode=disable" ;;
  ?*) DB_URL="$DB_URL?sslmode=disable" ;;
esac
ADMIN_URL="$DB_URL"
if [ -z "$DB_URL" ]; then
  if [ "${GUTHUB_REQUIRE_DB:-}" = 1 ]; then
    fail "GUTHUB_TEST_DATABASE_URL is not set but GUTHUB_REQUIRE_DB=1"
  else
    echo "skip - part B (database cases): GUTHUB_TEST_DATABASE_URL is not set"
  fi
elif ! command -v psql > /dev/null 2>&1; then
  fail "psql is not installed"
else
  PSQL=(psql -X -q -A -t -v ON_ERROR_STOP=1)
  export PGOPTIONS="-c client_min_messages=warning"

  # run_script <url>: run the real script (no fakes) against a database, as deploy.yml would after building the URL.
  run_script() {
    OUT="$WORK/out.$1.db"
    bash --noprofile --norc -c 'source "$1"; catalog_assert_url "$2"' _ "$SCRIPT" "$2" > "$OUT" 2>&1
    RC=$?
  }

  # PostgreSQL major version: the local database that the positive and negative cases run on must be the major version
  # in supabase/config.toml (major_version), which is what `supabase start` starts in CI and what staging/production use.
  CONFIG_MAJOR="$(sed -n 's/^major_version[[:space:]]*=[[:space:]]*\([0-9][0-9]*\).*/\1/p' "$HERE/../supabase/config.toml" | head -1)"
  SERVER_MAJOR="$("${PSQL[@]}" "$DB_URL" -c "select current_setting('server_version_num')::int / 10000" 2>/dev/null | tr -d '[:space:]')"
  if [ -n "$CONFIG_MAJOR" ] && [ "$CONFIG_MAJOR" = "$SERVER_MAJOR" ]; then
    pass "postgres major version $SERVER_MAJOR matches supabase/config.toml major_version"
  else
    fail "postgres major version '$SERVER_MAJOR' does not match supabase/config.toml major_version '$CONFIG_MAJOR'"
  fi

  # L3 normalization, "::text" cast: a varchar display_title makes pg_get_constraintdef print char_length((display_title)::text).
  # The column type cannot be altered under the views, so this runs in a throwaway database with a fixture schema.
  # B1. The migrated schema passes.
  run_script migrated "$DB_URL"
  if [ "$RC" = 0 ] && grep -q '^hidden_at filter on public views: true$' "$OUT" && grep -q '^display_title check constraints: true$' "$OUT"; then
    pass "migrated schema: both checks true"
  else fail "migrated schema: both checks should be true"; show "$OUT"; fi

  # B2. Same SQL on the real schema after a mutation that is rolled back in the same transaction.
  mutate() { # name mutation_sql expected_failing_name
    local out
    out="$({ echo 'BEGIN;'; echo "$2"; cat "$SQL"; echo 'ROLLBACK;'; } | "${PSQL[@]}" "$DB_URL" -f - 2>&1)"
    if printf '%s\n' "$out" | grep -qF -- "|f|$3"; then pass "real schema, $1: reported |f|$3"; else fail "real schema, $1: expected |f|$3"; printf '%s\n' "$out" | sed 's/^/       /'; fi
  }
  mutate drop-papers-constraint 'alter table app.papers drop constraint papers_display_title_check;' 'app.papers'
  mutate drop-news-events-constraint 'alter table app.news_events drop constraint news_events_display_title_check;' 'app.news_events'
  mutate loosen-news-constraint 'alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (display_title is null or char_length(display_title) between 1 and 300);' 'app.news'
  mutate view-without-filter 'drop view app.public_news_events cascade; create view app.public_news_events as select e.id from app.news_events e;' 'app.public_news_events'
  mutate extra-unfiltered-view 'create view app.public_news_events_all as select e.id from app.news_events e;' 'app.public_news_events_all'
  mutate unlisted-admin-foo 'create view app.admin_foo as select id, hidden_at from app.news_events;' 'app.admin_foo'
  # And the unmutated schema has no failing row at all.
  out="$({ echo 'BEGIN READ ONLY;'; cat "$SQL"; echo 'ROLLBACK;'; } | "${PSQL[@]}" "$DB_URL" -f - 2>&1)"
  if [ -n "$out" ] && ! printf '%s\n' "$out" | grep -q '|f|' && printf '%s\n' "$out" | grep -q '^hidden_at_filter|t|app.public_news_events$'; then
    pass "real schema: no failing row; public_news_events filters hidden_at"
  else fail "real schema: unexpected rows"; printf '%s\n' "$out" | sed 's/^/       /'; fi
  # papers and news have no hidden_at column, so they must not appear in the hidden_at check.
  if printf '%s\n' "$out" | grep '^hidden_at_filter' | grep -Eq 'public_papers|public_news$'; then fail "real schema: papers/news listed under hidden_at_filter"; else pass "real schema: papers/news are not required to have hidden_at"; fi
  # The read-only wrapper really is read-only: a write inside it is rejected.
  if { echo 'BEGIN READ ONLY;'; echo 'create temp table x(a int);'; echo 'ROLLBACK;'; } | "${PSQL[@]}" "$DB_URL" -f - > /dev/null 2>&1; then
    fail "BEGIN READ ONLY accepted a write"
  else pass "BEGIN READ ONLY rejects a write"; fi

  # B3. Throwaway databases from a small fixture schema.
  base="${DB_URL%%\?*}"
  query="${DB_URL#"$base"}"
  make_db() { # name -> sets NEW_URL; fixture schema loaded
    local name="catalog_assert_${1}_$$"
    THROWAWAY+=("$name")
    "${PSQL[@]}" "$ADMIN_URL" -c "create database \"$name\"" > /dev/null || { fail "create database $name"; return 1; }
    NEW_URL="${base%/*}/$name$query"
    "${PSQL[@]}" "$NEW_URL" > /dev/null <<'SQLFIX'
create schema app;
create table app.papers (id int primary key, withdrawn_at timestamptz, display_title text,
  constraint papers_display_title_check check (display_title is null or char_length(display_title) between 1 and 30));
create table app.news (id int primary key, withdrawn_at timestamptz, display_title text,
  constraint news_display_title_check check (display_title is null or char_length(display_title) between 1 and 30));
create table app.news_events (id int primary key, hidden_at timestamptz, display_title text,
  constraint news_events_display_title_check check (display_title is null or char_length(display_title) between 1 and 30));
create view app.public_papers as select id, display_title from app.papers where withdrawn_at is null;
create view app.public_news as select id, display_title from app.news where withdrawn_at is null;
create view app.public_news_events as select id, display_title from app.news_events where hidden_at is null;
create view app.admin_news_review_queue as select id, hidden_at from app.news_events;
SQLFIX
  }
  fixture_case() { # name expected_rc mutation_sql expected_output_pattern
    make_db "$1" || return
    if [ -n "$3" ]; then "${PSQL[@]}" "$NEW_URL" -c "$3" > /dev/null || { fail "$1: mutation failed"; return; }; fi
    run_script "$1" "$NEW_URL"
    expect "fixture $1" "$2"
    if [ -n "$4" ]; then
      if grep -q -- "$4" "$OUT"; then pass "fixture $1: output matches '$4'"; else fail "fixture $1: output lacks '$4'"; show "$OUT"; fi
    fi
    if grep -q "postgresql://" "$OUT"; then fail "fixture $1: URL printed"; fi
  }
  fixture_case baseline 0 "" '^hidden_at filter on public views: true$'
  make_db varchar_text_cast && {
    "${PSQL[@]}" "$NEW_URL" -c "drop view app.public_papers; alter table app.papers drop constraint papers_display_title_check; alter table app.papers alter column display_title type varchar(60); alter table app.papers add constraint papers_display_title_check check (display_title is null or char_length(display_title) between 1 and 30)" > /dev/null || fail "l3-varchar-text-cast: setup failed"
    CAST_DEF="$("${PSQL[@]}" "$NEW_URL" -c "select pg_get_constraintdef(oid) from pg_constraint where conname = 'papers_display_title_check'")"
    case "$CAST_DEF" in *'::text'*) pass "l3-varchar-text-cast: pg_get_constraintdef prints a ::text cast" ;; *) fail "l3-varchar-text-cast: no ::text cast in: $CAST_DEF" ;; esac
    run_script varchar_text_cast "$NEW_URL"
    expect "fixture l3-varchar-text-cast" 0
  }
  fixture_case drop-constraint 1 'alter table app.papers drop constraint papers_display_title_check' '^::error::display_title check constraints: false; failing: app.papers$'
  fixture_case loosened-constraint 1 'alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (display_title is null or char_length(display_title) between 1 and 31)' 'failing: app.news$'
  fixture_case min-zero-constraint 1 'alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (display_title is null or char_length(display_title) between 0 and 30)' 'failing: app.news$'
  fixture_case no-constraints 1 'alter table app.papers drop constraint papers_display_title_check; alter table app.news drop constraint news_display_title_check; alter table app.news_events drop constraint news_events_display_title_check' 'app.news_events'
  fixture_case view-without-filter 1 'create or replace view app.public_news_events as select id, display_title from app.news_events' '^::error::hidden_at filter on public views: false; failing: app.public_news_events$'
  fixture_case inverted-filter 1 'create or replace view app.public_news_events as select id, display_title from app.news_events where hidden_at is not null' 'failing: app.public_news_events$'
  fixture_case filter-only-in-name 1 'create or replace view app.public_news_events as select id, display_title from app.news_events where display_title <> $$hidden_at_is_null$$' 'failing: app.public_news_events$'
  fixture_case extra-unfiltered-view 1 'create view app.public_news_events_feed as select id from app.news_events' 'failing: app.public_news_events_feed$'
  fixture_case extra-filtered-view 0 'create view app.public_news_events_feed as select id from app.news_events where hidden_at is null' '^hidden_at filter on public views: true$'
  fixture_case no-hidden-at-table 1 'drop view app.admin_news_review_queue; drop view app.public_news_events; alter table app.news_events drop column hidden_at; create view app.public_news_events as select id, display_title from app.news_events' 'no table in app has hidden_at'
  fixture_case hidden-table-nobody-reads 1 'drop view app.public_news_events' 'app.news_events (no view reads it)'
  fixture_case admin-view-only 1 'drop view app.public_news_events' 'app.news_events (no view reads it)'
  fixture_case second-table-unfiltered 1 'create table app.forum_posts (id int primary key, hidden_at timestamptz); create view app.public_forum_posts as select id from app.forum_posts' 'failing: app.public_forum_posts$'
  fixture_case second-table-filtered 0 'create table app.forum_posts (id int primary key, hidden_at timestamptz); create view app.public_forum_posts as select id from app.forum_posts where hidden_at is null' '^hidden_at filter on public views: true$'
  fixture_case other-schema-view 1 'create view public.leak as select id from app.news_events' 'failing: public.leak$'
  fixture_case no-app-schema 1 'drop schema app cascade' 'false'

  # Allowlist (Paul, 2026-12-08): default deny, no admin_* naming convention. Only fully qualified views listed in the
  # unfiltered_view_allowlist of scripts/assert-db-catalog.sql are exempt. The fixture has app.admin_news_review_queue.
  fixture_case allowlisted-view-passes 0 "" '^hidden_at filter on public views: true$'
  fixture_case unlisted-admin-foo-fails 1 'create view app.admin_foo as select id, hidden_at from app.news_events' '^::error::hidden_at filter on public views: false; failing: app.admin_foo$'
  fixture_case unlisted-admin-foo-filtered-passes 0 'create view app.admin_foo as select id, hidden_at from app.news_events where hidden_at is null' '^hidden_at filter on public views: true$'
  fixture_case allowlisted-view-removed 1 'drop view app.admin_news_review_queue' '^::error::allowlisted views exist: false; failing: app.admin_news_review_queue$'
  fixture_case only-allowlisted-view-reads-table 1 'drop view app.public_news_events' 'app.news_events (no view reads it)'
  # M1 (Quincy pre-review of d536f6d): allowlist matched on the schema-qualified name; a stale allowlist entry fails; anon
  # and authenticated must have no SELECT on an allowlisted view; a hidden_at table that only an allowlisted view reads
  # still fails.
  fixture_case m1-anon-select-on-allowlisted 1 'grant select on app.admin_news_review_queue to anon' '^::error::anon/authenticated have no SELECT on allowlisted views: false; failing: anon on app.admin_news_review_queue$'
  fixture_case m1-authenticated-select-on-allowlisted 1 'grant select on app.admin_news_review_queue to authenticated' 'failing: authenticated on app.admin_news_review_queue$'
  # N2 (Quincy re-review of a455196): a column-level GRANT SELECT is not seen by has_table_privilege; has_any_column_privilege sees it.
  fixture_case n2-anon-column-select-on-allowlisted 1 'grant select (id) on app.admin_news_review_queue to anon' '^::error::anon/authenticated have no SELECT on allowlisted views: false; failing: anon on app.admin_news_review_queue$'
  fixture_case n2-authenticated-column-select-on-allowlisted 1 'grant select (id) on app.admin_news_review_queue to authenticated' 'failing: authenticated on app.admin_news_review_queue$'
  fixture_case n2-anon-all-columns-select-on-allowlisted 1 'grant select (id, hidden_at) on app.admin_news_review_queue to anon' 'failing: anon on app.admin_news_review_queue$'
  fixture_case m1-anon-select-on-public-view 0 'grant select on app.public_news_events to anon' '^hidden_at filter on public views: true$'
  fixture_case m1-allowlisted-view-replaced-by-table 1 'drop view app.admin_news_review_queue; create table app.admin_news_review_queue (id int)' 'allowlisted views exist: false'
  # L1: views over views. A non-allowlisted view that reads the allowlisted (unfiltered) view, directly or through
  # another view, fails; a view over a filtered view passes.
  fixture_case l1-view-over-allowlisted 1 'create view app.public_review_copy as select id from app.admin_news_review_queue' '^::error::hidden_at filter on public views: false; failing: app.public_review_copy$'
  fixture_case l1-view-over-view-over-allowlisted 1 'create view app.public_review_copy as select id from app.admin_news_review_queue; create view app.public_review_copy2 as select id from app.public_review_copy' 'app.public_review_copy2'
  fixture_case l1-other-schema-view-over-allowlisted 1 'create view public.leak2 as select id from app.admin_news_review_queue' 'failing: public.leak2$'
  fixture_case l1-view-over-unfiltered-direct-view 1 'create view app.direct_unf as select id from app.news_events; create view app.top_unf as select id from app.direct_unf' 'app.top_unf'
  fixture_case l1-three-levels-over-unfiltered 1 'create view app.direct_unf as select id from app.news_events; create view app.top_unf as select id from app.direct_unf; create view app.top3 as select id from app.top_unf' 'app.top3'
  fixture_case l1-direct-union-with-filtered 1 'create view app.direct_union_filtered as select id from app.news_events union all select id from app.public_news_events' 'app.direct_union_filtered'
  fixture_case l1-two-levels-over-filtered 0 'create view app.mid as select id from app.public_news_events; create view app.top as select id from app.mid' '^hidden_at filter on public views: true$'
  fixture_case l1-view-over-filtered-view 0 'create view app.public_news_events_copy as select id from app.public_news_events' '^hidden_at filter on public views: true$'
  # L3: the display_title CHECK is compared as a whole (whitespace and parentheses removed) and must be on display_title
  # only. Loosened forms that contain the three substrings must fail.
  fixture_case l3-or-true-same-column 1 'alter table app.papers drop constraint papers_display_title_check; alter table app.papers add constraint papers_display_title_check check (display_title is null or char_length(display_title) >= 1 or char_length(display_title) <= 30)' 'failing: app.papers$'
  fixture_case l3-or-other-column 1 'alter table app.news add column headline text; alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (display_title is null or (char_length(display_title) between 1 and 30) or headline is not null)' 'failing: app.news$'
  fixture_case l3-not-valid 1 'alter table app.papers drop constraint papers_display_title_check; alter table app.papers add constraint papers_display_title_check check (display_title is null or char_length(display_title) between 1 and 30) not valid' 'failing: app.papers$'
  fixture_case l3-upper-40 1 'alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (display_title is null or char_length(display_title) between 1 and 40)' 'failing: app.news$'
  # L3 normalization (Quincy follow-up, Paul approved): "::text" casts and redundant parentheses/whitespace are removed
  # before the exact comparison, so a PG-formatted variant still passes; a 31-char limit, a wrong column, a missing null
  # branch and a cast to another type fail.
  fixture_case l3-pg-formatted-variant-passes 0 'alter table app.papers drop constraint papers_display_title_check; alter table app.papers add constraint papers_display_title_check check ((display_title is null) or ((char_length(display_title) >= 1) and (char_length(display_title) <= 30)))' '^display_title check constraints: true$'
  fixture_case l3-upper-31 1 'alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (display_title is null or char_length(display_title) between 1 and 31)' 'failing: app.news$'
  fixture_case l3-wrong-column 1 'alter table app.news add column headline text; alter table app.news drop constraint news_display_title_check; alter table app.news add constraint news_display_title_check check (headline is null or char_length(headline) between 1 and 30)' 'failing: app.news$'
  fixture_case l3-missing-null-branch 1 'alter table app.papers drop constraint papers_display_title_check; alter table app.papers add constraint papers_display_title_check check (char_length(display_title) between 1 and 30)' 'failing: app.papers$'
  fixture_case same-name-other-schema 1 'create view public.admin_news_review_queue as select id, hidden_at from app.news_events' 'failing: public.admin_news_review_queue$'

  # B4. A connection that cannot be made fails with exit 1 and prints nothing about the URL.
  run_script bad-connection "postgresql://nobody:secret-$RANDOM@127.0.0.1:1/none?sslmode=disable"
  expect bad-connection 1
  if grep -q 'secret-' "$OUT"; then fail "bad-connection: password printed"; else pass "bad-connection: password not printed"; fi
fi

if [ "$FAILS" = 0 ]; then echo "all checks passed"; exit 0; fi
echo "$FAILS check(s) failed"
exit 1
