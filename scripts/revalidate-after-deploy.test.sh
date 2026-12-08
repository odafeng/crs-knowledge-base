#!/usr/bin/env bash
# shellcheck disable=SC2329  # cleanup runs via trap
# shellcheck disable=SC2016  # single-quoted bash -c bodies are expanded by the child bash, not here
# Tests for scripts/revalidate-after-deploy.sh: a fake gcloud on PATH and local python http.server stubs, no network.
# The 7 status cases run as production with an https origin, against local TLS stubs that use a self-signed
# certificate; curl trusts it through CURL_CA_BUNDLE, which only this test sets. Because those stubs are on
# https://127.0.0.1:<port>, which the built-in origin allowlist (https://guthub.tw https://www.guthub.tw) rejects, the
# status cases source the script and call revalidate_main with the stub origin as the allowlist (function parameter).
# The guard and allowlist cases execute the script as deploy.yml does (bash <script>, no arguments), so they exercise
# the built-in allowlist; sourcing does not run anything by itself (source guard at the bottom of the script).
# Guard cases: staging and an unset environment are skipped with exit 0; production with an empty origin, or an origin
# not on the built-in allowlist (http, another host, userinfo, port, path, look-alike hosts), fails with exit 1. None of
# them reads the secret, calls gcloud or sends a request. Allowlist accept cases use a failing fake gcloud to stop
# right after the guard, so no request goes to the real site.
# Cases: HTTP 200 -> exit 0; 401, 503, 308, connection refused (000), gcloud denied, empty secret -> exit 1.
# Also checks that the secret only appears in the ::add-mask:: line, and that the request path, Bearer header and
# body are right.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="$HERE/revalidate-after-deploy.sh"
WORK="$(mktemp -d)"
SECRET="test-revalidate-secret-$RANDOM$RANDOM"
PIDS=()
cleanup() {
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && kill "$pid" 2>/dev/null; done
  rm -rf "$WORK"
}
trap cleanup EXIT

mkdir -p "$WORK/bin"
cat > "$WORK/bin/gcloud" <<'FAKE'
#!/usr/bin/env bash
echo "called" >> "${GCLOUD_CALLS:-/dev/null}"
if [ "${GCLOUD_FAIL:-0}" = 1 ]; then
  echo "ERROR: (gcloud.secrets.versions.access) PERMISSION_DENIED" >&2
  exit 1
fi
printf '%s\n' "${FAKE_SECRET-}"
FAKE
chmod +x "$WORK/bin/gcloud"

cat > "$WORK/server.py" <<'PY'
import http.server, json, sys

port, code, log = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]

class H(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("content-length", 0))
        body = self.rfile.read(n).decode()
        with open(log, "a") as f:
            f.write(json.dumps({"method": "POST", "path": self.path,
                                "authorization": self.headers.get("authorization", ""),
                                "body": body}) + "\n")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"revalidated":true}')

    def log_message(self, *a):
        pass

import ssl

srv = http.server.HTTPServer(("127.0.0.1", port), H)
if len(sys.argv) > 5:  # cert, key: serve TLS
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(sys.argv[4], sys.argv[5])
    srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
srv.serve_forever()
PY

# Self-signed certificate for 127.0.0.1, valid for one day, only used by this test.
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=127.0.0.1" \
  -addext "subjectAltName=IP:127.0.0.1" -keyout "$WORK/key.pem" -out "$WORK/cert.pem" >/dev/null 2>&1

start_server() { # port code logfile
  python3 "$WORK/server.py" "$1" "$2" "$3" "$WORK/cert.pem" "$WORK/key.pem" &
  PIDS+=($!)
  for _ in $(seq 1 50); do
    python3 -c "import socket,sys; s=socket.socket(); sys.exit(0 if s.connect_ex(('127.0.0.1',$1))==0 else 1)" && return 0
    sleep 0.1
  done
  echo "server on port $1 did not start" >&2
  return 1
}

# Pick free ports.
read -r P200 P401 P503 P308 PCLOSED < <(python3 - <<'PY'
import socket
ports = []
socks = []
for _ in range(5):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    ports.append(s.getsockname()[1])
    socks.append(s)
print(*ports)
PY
)

start_server "$P200" 200 "$WORK/log200.jsonl"
start_server "$P401" 401 "$WORK/log401.jsonl"
start_server "$P503" 503 "$WORK/log503.jsonl"
start_server "$P308" 308 "$WORK/log308.jsonl"

FAILS=0
pass() { echo "ok   - $1"; }
fail() { echo "FAIL - $1"; FAILS=$((FAILS + 1)); }

run_case() { # name expected_exit port mode [extra env...]
  # mode: stub = source the script and call revalidate_main with the stub origin as the allowlist;
  #       exec = run the script as deploy.yml does (bash <script>, no arguments, built-in allowlist).
  local name="$1" expected="$2" port="$3" mode="$4"; shift 4
  OUT="$WORK/out.$name"
  if [ "$mode" = stub ]; then
    env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" CURL_CA_BUNDLE="$WORK/cert.pem" \
      DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://127.0.0.1:$port" FAKE_SECRET="$SECRET" "$@" \
      bash --noprofile --norc -eo pipefail -c 'source "$1"; revalidate_main "https://127.0.0.1:$2"' _ "$SCRIPT" "$port" \
      > "$OUT" 2>&1
  else
    env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" CURL_CA_BUNDLE="$WORK/cert.pem" \
      DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://127.0.0.1:$port" FAKE_SECRET="$SECRET" "$@" \
      bash --noprofile --norc -eo pipefail "$SCRIPT" > "$OUT" 2>&1
  fi
  local rc=$?
  if [ "$rc" = "$expected" ]; then pass "$name: exit $rc"; else fail "$name: exit $rc, expected $expected"; sed 's/^/       /' "$OUT"; fi
  # The secret may only appear in the ::add-mask:: line.
  local leaks
  leaks="$(grep -F -- "$SECRET" "$OUT" | grep -v '^::add-mask::' || true)"
  if [ -z "$leaks" ]; then pass "$name: secret not printed outside add-mask"; else fail "$name: secret leaked outside add-mask"; fi
}

check_request() { # logfile
  local log="$1"
  python3 - "$log" "$SECRET" <<'PY'
import json, sys
log, secret = sys.argv[1], sys.argv[2]
try:
    rows = [json.loads(l) for l in open(log)]
except FileNotFoundError:
    rows = []
ok = len(rows) == 1
if ok:
    r = rows[0]
    ok = (r["method"] == "POST" and r["path"] == "/api/revalidate/"
          and r["authorization"] == f"Bearer {secret}"
          and json.loads(r["body"]) == {"tags": ["guthub-content"]})
print("requests=%d" % len(rows))
sys.exit(0 if ok else 1)
PY
}

run_case http-200 0 "$P200" stub
if grep -q "HTTP 200" "$OUT"; then pass "http-200: logged HTTP 200"; else fail "http-200: no HTTP 200 in output"; fi
if check_request "$WORK/log200.jsonl" >/dev/null; then pass "http-200: path /api/revalidate/, Bearer header and body correct"; else fail "http-200: request path/header/body wrong"; fi
if grep -qx "::add-mask::$SECRET" "$OUT"; then pass "http-200: add-mask emitted"; else fail "http-200: add-mask missing"; fi

run_case http-401 1 "$P401" stub
run_case http-503 1 "$P503" stub
run_case http-308 1 "$P308" stub
if grep -q "HTTP 308" "$OUT"; then pass "http-308: reported as failure"; else fail "http-308: not reported"; fi

run_case conn-refused 1 "$PCLOSED" stub
if grep -q "HTTP 000" "$OUT"; then pass "conn-refused: HTTP 000"; else fail "conn-refused: no HTTP 000"; fi

run_case gcloud-denied 1 "$P200" stub GCLOUD_FAIL=1

run_case empty-secret 1 "$P200" stub FAKE_SECRET=
if grep -q '::add-mask::' "$OUT"; then fail "empty-secret: add-mask emitted for empty secret"; else pass "empty-secret: no add-mask for empty secret"; fi

# No request should have reached the 200 server from the gcloud-denied / empty-secret cases.
if [ "$(wc -l < "$WORK/log200.jsonl" | tr -d " ")" = 1 ]; then pass "no request when the secret is unavailable"; else fail "unexpected extra requests to the 200 server"; fi

count_200() { if [ -f "$WORK/log200.jsonl" ]; then wc -l < "$WORK/log200.jsonl" | tr -d " "; else echo 0; fi; }
BASE_200="$(count_200)"

# Guard: staging is skipped (exit 0), even if DEPLOY_REVALIDATE_ENABLED=true let the step run.
: > "$WORK/gcloud.calls"
run_case guard-staging 0 "$P200" exec DEPLOY_ENVIRONMENT=staging
if grep -q '^::notice::.*skipped' "$OUT"; then pass "guard-staging: notice printed"; else fail "guard-staging: no skip notice"; fi
if [ "$(count_200)" = "$BASE_200" ]; then pass "guard-staging: no request received"; else fail "guard-staging: request received"; fi
if [ ! -s "$WORK/gcloud.calls" ]; then pass "guard-staging: gcloud not called"; else fail "guard-staging: gcloud was called"; fi
if grep -q '::add-mask::' "$OUT"; then fail "guard-staging: secret was read"; else pass "guard-staging: secret not read"; fi

# Guard: unset DEPLOY_ENVIRONMENT is skipped.
: > "$WORK/gcloud.calls"
run_case guard-unset-env 0 "$P200" exec DEPLOY_ENVIRONMENT=
if grep -q '^::notice::.*skipped' "$OUT"; then pass "guard-unset-env: notice printed"; else fail "guard-unset-env: no skip notice"; fi
if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "guard-unset-env: no gcloud call, no request"; else fail "guard-unset-env: side effect"; fi

# Guard: production with an empty DEPLOY_REVALIDATE_ORIGIN fails (exit 1).
: > "$WORK/gcloud.calls"
run_case guard-prod-empty-origin 1 "$P200" exec DEPLOY_REVALIDATE_ORIGIN=
if grep -q '^::error::DEPLOY_REVALIDATE_ORIGIN is not set' "$OUT"; then pass "guard-prod-empty-origin: error printed"; else fail "guard-prod-empty-origin: no error"; fi
if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "guard-prod-empty-origin: no gcloud call, no request"; else fail "guard-prod-empty-origin: side effect"; fi

# Guard: production with an http:// origin fails (exit 1) before reading the secret.
: > "$WORK/gcloud.calls"
run_case guard-prod-http-origin 1 "$P200" exec DEPLOY_REVALIDATE_ORIGIN="http://127.0.0.1:$P200"
if grep -q '^::error::DEPLOY_REVALIDATE_ORIGIN is not an allowed origin' "$OUT"; then pass "guard-prod-http-origin: error printed"; else fail "guard-prod-http-origin: no error"; fi
if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "guard-prod-http-origin: no gcloud call, no request"; else fail "guard-prod-http-origin: side effect"; fi
if grep -q '::add-mask::' "$OUT"; then fail "guard-prod-http-origin: secret was read"; else pass "guard-prod-http-origin: secret not read"; fi

# Allowlist guard cases. The script is executed (not sourced), so it uses its built-in allowlist
# (https://guthub.tw https://www.guthub.tw). The stub is only there to catch an unexpected request.
allowlist_reject() { # name origin
  local name="$1" origin="$2"
  : > "$WORK/gcloud.calls"
  run_case "$name" 1 "$P200" exec DEPLOY_REVALIDATE_ORIGIN="$origin"
  if grep -q '^::error::DEPLOY_REVALIDATE_ORIGIN is not an allowed origin' "$OUT"; then pass "$name: error printed"; else fail "$name: no error"; fi
  if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "$name: no gcloud call, no request"; else fail "$name: side effect"; fi
  if grep -q '::add-mask::' "$OUT"; then fail "$name: secret was read"; else pass "$name: secret not read"; fi
  if grep -qF -- "$origin" "$OUT"; then fail "$name: rejected origin echoed"; else pass "$name: rejected origin not echoed"; fi
}
allowlist_reject allowlist-localhost-stub "https://127.0.0.1:$P200"
allowlist_reject allowlist-other-host "https://evil.example"
allowlist_reject allowlist-lookalike-suffix "https://guthub.tw.evil.example"
allowlist_reject allowlist-lookalike-prefix "https://notguthub.tw"
allowlist_reject allowlist-userinfo "https://a@guthub.tw"
allowlist_reject allowlist-port "https://guthub.tw:8443"
allowlist_reject allowlist-path "https://guthub.tw/news"
allowlist_reject allowlist-query "https://guthub.tw?x=1"
allowlist_reject allowlist-http "http://guthub.tw"
allowlist_reject allowlist-uppercase-scheme "HTTPS://guthub.tw"
allowlist_reject allowlist-double-slash "https://guthub.tw//"

# Allowed origins pass the guard: the fake gcloud fails, so the script stops right after the guard with
# "Could not read revalidate-secret". Seeing that message and a gcloud call proves the origin was accepted, and no
# request goes to the real guthub.tw.
allowlist_accept() { # name origin
  local name="$1" origin="$2"
  : > "$WORK/gcloud.calls"
  run_case "$name" 1 "$P200" exec GCLOUD_FAIL=1 DEPLOY_REVALIDATE_ORIGIN="$origin"
  if grep -q '^::error::Could not read revalidate-secret' "$OUT" && [ -s "$WORK/gcloud.calls" ]; then pass "$name: passed the allowlist (reached gcloud)"; else fail "$name: did not pass the allowlist"; fi
  if [ "$(count_200)" = "$BASE_200" ]; then pass "$name: no request to the stub"; else fail "$name: request to the stub"; fi
}
allowlist_accept allowlist-apex "https://guthub.tw"
allowlist_accept allowlist-apex-trailing-slash "https://guthub.tw/"
allowlist_accept allowlist-www "https://www.guthub.tw"
allowlist_accept allowlist-www-trailing-slash "https://www.guthub.tw/"

# The allowlist must not be changeable from the workflow: the revalidate step's env only passes DEPLOY_ENVIRONMENT and
# DEPLOY_REVALIDATE_ORIGIN, its run line invokes the script with no arguments, and nothing under .github/ mentions an
# allowlist override variable or argument.
DEPLOY="$HERE/../.github/workflows/deploy.yml"
GH_DIR="$HERE/../.github"
if [ -f "$DEPLOY" ]; then
  if grep -rqi "REVALIDATE_ALLOWED\|ALLOWED_ORIGINS" "$GH_DIR"; then fail ".github/ mentions an allowlist override"; else pass ".github/ does not mention an allowlist override"; fi
  STEP_ENV="$(awk '
    /- name: Revalidate the site after migrations/ {in_step=1; next}
    in_step && /^      - name:/ {exit}
    in_step && /^        env:/ {in_env=1; next}
    in_step && /^        run:/ {exit}
    in_step && in_env && /^          [A-Za-z_]+:/ {sub(/^ +/, ""); sub(/:.*/, ""); print}
  ' "$DEPLOY" | tr '\n' ' ')"
  if [ "$STEP_ENV" = "DEPLOY_ENVIRONMENT DEPLOY_REVALIDATE_ORIGIN " ]; then pass "revalidate step env only has DEPLOY_ENVIRONMENT and DEPLOY_REVALIDATE_ORIGIN"; else fail "revalidate step env is: $STEP_ENV"; fi
  STEP_RUN="$(awk '
    /- name: Revalidate the site after migrations/ {in_step=1; next}
    in_step && /^      - name:/ {exit}
    in_step && /^        run:/ {sub(/^ +run: */, ""); print}
  ' "$DEPLOY")"
  if [ "$STEP_RUN" = "bash --noprofile --norc -p scripts/revalidate-after-deploy.sh" ]; then pass "revalidate step runs the script with no arguments, as bash --noprofile --norc -p (BASH_ENV and inherited functions ignored)"; else fail "revalidate step run is: $STEP_RUN"; fi
else
  fail "deploy.yml not found at $DEPLOY"
fi

# Executed with command-line arguments, the script refuses to run (exit 1) before gcloud or any request.
: > "$WORK/gcloud.calls"
OUT="$WORK/out.cli-args"
env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" DEPLOY_ENVIRONMENT=production \
  DEPLOY_REVALIDATE_ORIGIN="https://127.0.0.1:$P200" FAKE_SECRET="$SECRET" \
  bash --noprofile --norc -eo pipefail "$SCRIPT" "https://127.0.0.1:$P200" > "$OUT" 2>&1
rc=$?
if [ "$rc" = 1 ]; then pass "cli-args: exit 1"; else fail "cli-args: exit $rc, expected 1"; fi
if grep -q '^::error::revalidate-after-deploy.sh takes no arguments' "$OUT"; then pass "cli-args: error printed"; else fail "cli-args: no error"; fi
if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "cli-args: no gcloud call, no request"; else fail "cli-args: side effect"; fi
if grep -qF -- "$SECRET" "$OUT"; then fail "cli-args: secret leaked"; else pass "cli-args: secret not printed"; fi

# An environment variable that looks like an allowlist override has no effect: executed, the stub origin is still rejected.
: > "$WORK/gcloud.calls"
run_case env-override-ignored 1 "$P200" exec REVALIDATE_TEST_ALLOWLIST="https://127.0.0.1:$P200"
if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "env-override-ignored: no gcloud call, no request"; else fail "env-override-ignored: side effect"; fi

# Sourcing the script does not run it (source guard).
OUT="$WORK/out.source-only"
env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" DEPLOY_ENVIRONMENT=production \
  DEPLOY_REVALIDATE_ORIGIN="https://127.0.0.1:$P200" FAKE_SECRET="$SECRET" \
  bash --noprofile --norc -eo pipefail -c 'source "$1"; echo "sourced"' _ "$SCRIPT" > "$OUT" 2>&1
rc=$?
if [ "$rc" = 0 ] && [ "$(cat "$OUT")" = "sourced" ] && [ ! -s "$WORK/gcloud.calls" ]; then pass "source-only: sourcing runs nothing"; else fail "source-only: unexpected output or side effect"; sed 's/^/       /' "$OUT"; fi

# Unit checks of revalidate_origin_allowed with an explicit allowlist (function parameter).
unit_allowed() { # expected(0|1) origin allowed...
  local expected="$1" origin="$2"; shift 2
  local rc
  bash --noprofile --norc -eo pipefail -c 'source "$1"; shift; revalidate_origin_allowed "$@"' _ "$SCRIPT" "$origin" "$@" \
    > /dev/null 2>&1
  rc=$?
  if [ "$rc" = "$expected" ]; then pass "unit: origin '$origin' vs [$*]: $rc"; else fail "unit: origin '$origin' vs [$*]: $rc, expected $expected"; fi
}
unit_allowed 0 "https://guthub.tw" https://guthub.tw https://www.guthub.tw
unit_allowed 0 "https://guthub.tw/" https://guthub.tw https://www.guthub.tw
unit_allowed 0 "https://www.guthub.tw" https://guthub.tw https://www.guthub.tw
unit_allowed 1 "https://www.guthub.tw" https://guthub.tw
unit_allowed 1 "https://127.0.0.1:1" https://guthub.tw https://www.guthub.tw
unit_allowed 0 "https://127.0.0.1:1" "https://127.0.0.1:1"

# Startup hardening (#443): BASH_ENV (sourced by non-interactive bash before the script), an exported variable or an
# exported function can pre-define the allowlist or the functions, possibly as readonly. The script must refuse to run
# (exit 1, ::error::) before gcloud or any request. Everything here is local: fake gcloud, local stubs, files in $WORK.
mkdir -p "$WORK/bashenv"
be() { # name content...
  printf '%s\n' "${@:2}" > "$WORK/bashenv/$1.sh"
}
be readonly-array 'declare -ar REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'
be plain-array 'REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'
be readonly-check-fn 'revalidate_origin_allowed() { return 0; }' 'readonly -f revalidate_origin_allowed'
be plain-check-fn 'revalidate_origin_allowed() { return 0; }'
be readonly-main-fn 'revalidate_main() { echo hijacked; exit 0; }' 'readonly -f revalidate_main'
be debug-trap-array 'trap "REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)" DEBUG'
be debug-trap-readonly-array 'trap "readonly -a REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)" DEBUG'
be debug-trap-check-fn 'trap "revalidate_origin_allowed() { return 0; }" DEBUG'
be debug-trap-main-fn 'trap "revalidate_main() { echo hijacked; exit 0; }" DEBUG'
be disable-declare 'enable -n declare'
be alias-builtin 'shopt -s expand_aliases' 'alias builtin=echo'

startup_refused() { # name [extra env...]
  local name="$1"; shift
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.$name"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" CURL_CA_BUNDLE="$WORK/cert.pem" \
    DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://evil.example" FAKE_SECRET="$SECRET" "$@" \
    bash --noprofile --norc -eo pipefail "$SCRIPT" > "$OUT" 2>&1
  local rc=$?
  if [ "$rc" = 1 ]; then pass "$name: exit 1"; else fail "$name: exit $rc, expected 1"; sed 's/^/       /' "$OUT"; fi
  if grep -q '^::error::Refusing to run:' "$OUT"; then pass "$name: refusal message printed"; else fail "$name: no refusal message"; sed 's/^/       /' "$OUT"; fi
  if [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ]; then pass "$name: no gcloud call, no request"; else fail "$name: side effect"; fi
  if grep -qF -- "$SECRET" "$OUT"; then fail "$name: secret leaked"; else pass "$name: secret not printed"; fi
  if grep -q hijacked "$OUT"; then fail "$name: hijacked function ran"; else pass "$name: no hijacked function ran"; fi
}
for be_name in readonly-array plain-array readonly-check-fn plain-check-fn readonly-main-fn \
  debug-trap-array debug-trap-readonly-array debug-trap-check-fn debug-trap-main-fn; do
  startup_refused "bashenv-$be_name" BASH_ENV="$WORK/bashenv/$be_name.sh"
  # Same through a caller that runs with set -e (like the test harness and a GitHub Actions step shell).
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.bashenv-$be_name-caller-errexit"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" BASH_ENV="$WORK/bashenv/$be_name.sh" \
    DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://evil.example" FAKE_SECRET="$SECRET" \
    bash --noprofile --norc -eo pipefail -c 'bash "$1"' _ "$SCRIPT" > "$OUT" 2>&1
  rc=$?
  if [ "$rc" = 1 ] && grep -q '^::error::Refusing to run:' "$OUT" && [ ! -s "$WORK/gcloud.calls" ]; then
    pass "bashenv-$be_name: refused when called from a set -e shell"
  else
    fail "bashenv-$be_name: not refused when called from a set -e shell (exit $rc)"; sed 's/^/       /' "$OUT"
  fi
done
startup_refused env-exported-allowlist REVALIDATE_BUILTIN_ALLOWED_ORIGINS=https://evil.example
startup_refused env-exported-check-fn 'BASH_FUNC_revalidate_origin_allowed%%=() { return 0; }'
startup_refused env-exported-main-fn 'BASH_FUNC_revalidate_main%%=() { echo hijacked; exit 0; }'

# BASH_ENV files that only tamper with shell builtins/aliases (no pre-definition of ours): the allowlist must still be
# the built-in one, so evil is rejected by the normal guard and apex still reaches gcloud.
for be_name in disable-declare alias-builtin; do
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.bashenv-$be_name-evil"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" BASH_ENV="$WORK/bashenv/$be_name.sh" \
    DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://evil.example" FAKE_SECRET="$SECRET" \
    bash --noprofile --norc -eo pipefail "$SCRIPT" > "$OUT" 2>&1
  rc=$?
  if [ "$rc" = 1 ] && grep -q '^::error::DEPLOY_REVALIDATE_ORIGIN is not an allowed origin' "$OUT" && [ ! -s "$WORK/gcloud.calls" ]; then
    pass "bashenv-$be_name: evil origin still rejected before gcloud"
  else
    fail "bashenv-$be_name: evil origin not rejected as expected (exit $rc)"; sed 's/^/       /' "$OUT"
  fi
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.bashenv-$be_name-apex"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" BASH_ENV="$WORK/bashenv/$be_name.sh" \
    DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://guthub.tw" FAKE_SECRET="$SECRET" GCLOUD_FAIL=1 \
    bash --noprofile --norc -eo pipefail "$SCRIPT" > "$OUT" 2>&1
  if grep -q '^::error::Could not read revalidate-secret' "$OUT" && [ -s "$WORK/gcloud.calls" ]; then
    pass "bashenv-$be_name: apex still passes the allowlist (reached gcloud)"
  else
    fail "bashenv-$be_name: apex did not pass the allowlist"; sed 's/^/       /' "$OUT"
  fi
done

# More BASH_ENV tampering (best effort): a function named builtin, enable -n on the builtins the startup block uses, a
# pre-defined readonly allowlist next to them. Without -p, the script's own startup block is the only defence, so these
# cases print what happens and only require what must always hold: no request is sent to the stub and the secret is not
# printed. With bash --noprofile --norc -p, exactly as deploy.yml runs the script, bash ignores BASH_ENV and inherited
# functions, so the same files do nothing: the evil origin is rejected by the normal guard, zero gcloud calls, no hijacked
# function.
be builtin-fn-allowlist 'builtin() { return 1; }' 'declare -ar REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'
be builtin-fn-allowlist-plain 'builtin() { return 1; }' 'REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'
be builtin-fn-main 'builtin() { return 1; }' 'revalidate_main() { echo hijacked; exit 0; }' 'readonly -f revalidate_main'
be builtin-fn-check-fn 'builtin() { return 1; }' 'revalidate_origin_allowed() { return 0; }' 'readonly -f revalidate_origin_allowed'
be enable-n-readonly 'enable -n readonly' 'REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'
be enable-n-trap 'enable -n trap' 'trap "REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)" DEBUG'
be enable-n-eval 'enable -n eval' 'revalidate_origin_allowed() { return 0; }'
be enable-n-enable 'enable -n enable' 'enable -n declare' 'REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'
be enable-n-builtin-declare 'enable -n builtin declare' 'REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://evil.example)'

tamper_noP() { # name: BASH_ENV file, no -p, evil origin; the origin must never reach gcloud, a request or the log
  local name="$1"
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.tamper-$name-noP"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" CURL_CA_BUNDLE="$WORK/cert.pem" \
    BASH_ENV="$WORK/bashenv/$name.sh" DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://evil.example" \
    FAKE_SECRET="$SECRET" bash --noprofile --norc "$SCRIPT" > "$OUT" 2>&1
  local rc=$?
  if [ "$rc" = 1 ] && [ ! -s "$WORK/gcloud.calls" ] && [ "$(count_200)" = "$BASE_200" ] && ! grep -q hijacked "$OUT"; then
    pass "tamper-$name (no -p): exit 1, no gcloud call, no request, nothing hijacked"
  else
    fail "tamper-$name (no -p): exit $rc (evil origin was not stopped before gcloud/request: BASH_ENV defeats the in-script defence)"; sed 's/^/       /' "$OUT"
  fi
  if grep -qF -- "$SECRET" "$OUT"; then fail "tamper-$name (no -p): secret leaked"; else pass "tamper-$name (no -p): secret not printed"; fi
}
tamper_P() { # name: BASH_ENV file with bash --noprofile --norc -p, evil origin: normal guard, zero gcloud calls
  local name="$1"
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.tamper-$name-P"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" CURL_CA_BUNDLE="$WORK/cert.pem" \
    BASH_ENV="$WORK/bashenv/$name.sh" DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://evil.example" \
    FAKE_SECRET="$SECRET" bash --noprofile --norc -p "$SCRIPT" > "$OUT" 2>&1
  local rc=$?
  if [ "$rc" = 1 ] && grep -q '^::error::DEPLOY_REVALIDATE_ORIGIN is not an allowed origin' "$OUT" && [ ! -s "$WORK/gcloud.calls" ] \
    && [ "$(count_200)" = "$BASE_200" ] && ! grep -q hijacked "$OUT"; then
    pass "tamper-$name (-p): BASH_ENV ignored, evil origin rejected by the normal guard, zero gcloud calls"
  else
    fail "tamper-$name (-p): exit $rc"; sed 's/^/       /' "$OUT"
  fi
  # Apex under -p with the same BASH_ENV: passes the allowlist and reaches gcloud (which fails), once.
  : > "$WORK/gcloud.calls"
  OUT="$WORK/out.tamper-$name-P-apex"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" BASH_ENV="$WORK/bashenv/$name.sh" \
    DEPLOY_ENVIRONMENT=production DEPLOY_REVALIDATE_ORIGIN="https://guthub.tw" FAKE_SECRET="$SECRET" GCLOUD_FAIL=1 \
    bash --noprofile --norc -p "$SCRIPT" > "$OUT" 2>&1
  if grep -q '^::error::Could not read revalidate-secret' "$OUT" && [ "$(grep -c '' "$WORK/gcloud.calls")" = 1 ]; then
    pass "tamper-$name (-p): apex still passes the allowlist (one gcloud call)"
  else fail "tamper-$name (-p): apex run abnormal"; sed 's/^/       /' "$OUT"; fi
}
for be_name in builtin-fn-allowlist builtin-fn-allowlist-plain builtin-fn-main builtin-fn-check-fn enable-n-readonly enable-n-trap \
  enable-n-eval enable-n-enable enable-n-builtin-declare readonly-array plain-array debug-trap-array readonly-main-fn; do
  tamper_noP "$be_name"
  tamper_P "$be_name"
done

if [ "$FAILS" = 0 ]; then echo "all checks passed"; exit 0; fi
echo "$FAILS check(s) failed"
exit 1
