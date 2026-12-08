#!/usr/bin/env bash
# shellcheck disable=SC2329  # cleanup runs via trap
# Tests for scripts/revalidate-after-deploy.sh: a fake gcloud on PATH and local python http.server stubs, no network.
# The 7 status cases run as production with an explicit origin. Guard cases: staging, and production
# without an explicit origin, are skipped with exit 0, no secret read, no gcloud call, no request.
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

srv = http.server.HTTPServer(("127.0.0.1", port), H)
srv.serve_forever()
PY

start_server() { # port code logfile
  python3 "$WORK/server.py" "$1" "$2" "$3" &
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

run_case() { # name expected_exit port [extra env...]
  local name="$1" expected="$2" port="$3"; shift 3
  OUT="$WORK/out.$name"
  env PATH="$WORK/bin:$PATH" PROJECT=test-project GCLOUD_CALLS="$WORK/gcloud.calls" \
    DEPLOY_ENVIRONMENT=production SITE_ORIGIN_EXPLICIT="http://127.0.0.1:$port" FAKE_SECRET="$SECRET" "$@" \
    bash --noprofile --norc -eo pipefail "$SCRIPT" > "$OUT" 2>&1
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

run_case http-200 0 "$P200"
if grep -q "HTTP 200" "$OUT"; then pass "http-200: logged HTTP 200"; else fail "http-200: no HTTP 200 in output"; fi
if check_request "$WORK/log200.jsonl" >/dev/null; then pass "http-200: path /api/revalidate/, Bearer header and body correct"; else fail "http-200: request path/header/body wrong"; fi
if grep -qx "::add-mask::$SECRET" "$OUT"; then pass "http-200: add-mask emitted"; else fail "http-200: add-mask missing"; fi

run_case http-401 1 "$P401"
run_case http-503 1 "$P503"
run_case http-308 1 "$P308"
if grep -q "HTTP 308" "$OUT"; then pass "http-308: reported as failure"; else fail "http-308: not reported"; fi

run_case conn-refused 1 "$PCLOSED"
if grep -q "HTTP 000" "$OUT"; then pass "conn-refused: HTTP 000"; else fail "conn-refused: no HTTP 000"; fi

run_case gcloud-denied 1 "$P200" GCLOUD_FAIL=1

run_case empty-secret 1 "$P200" FAKE_SECRET=
if grep -q '::add-mask::' "$OUT"; then fail "empty-secret: add-mask emitted for empty secret"; else pass "empty-secret: no add-mask for empty secret"; fi

# No request should have reached the 200 server from the gcloud-denied / empty-secret cases.
if [ "$(wc -l < "$WORK/log200.jsonl")" = 1 ]; then pass "no request when the secret is unavailable"; else fail "unexpected extra requests to the 200 server"; fi

# Guard: staging (even with DEPLOY_REVALIDATE_ENABLED=true, which only controls whether the step runs) is skipped.
: > "$WORK/gcloud.calls"
run_case guard-staging 0 "$P200" DEPLOY_ENVIRONMENT=staging
if grep -q '^::notice::.*skipped' "$OUT"; then pass "guard-staging: notice printed"; else fail "guard-staging: no skip notice"; fi
if [ ! -s "$WORK/log200.jsonl" ] || [ "$(wc -l < "$WORK/log200.jsonl")" = 1 ]; then pass "guard-staging: no request received"; else fail "guard-staging: request received"; fi
if [ ! -s "$WORK/gcloud.calls" ]; then pass "guard-staging: gcloud not called"; else fail "guard-staging: gcloud was called"; fi
if grep -q '::add-mask::' "$OUT"; then fail "guard-staging: secret was read"; else pass "guard-staging: secret not read"; fi

# Guard: production without an explicitly configured origin (fallback only) is skipped.
: > "$WORK/gcloud.calls"
run_case guard-prod-no-origin 0 "$P200" SITE_ORIGIN_EXPLICIT=
if grep -q '^::notice::.*skipped' "$OUT"; then pass "guard-prod-no-origin: notice printed"; else fail "guard-prod-no-origin: no skip notice"; fi
if [ "$(wc -l < "$WORK/log200.jsonl")" = 1 ]; then pass "guard-prod-no-origin: no request received"; else fail "guard-prod-no-origin: request received"; fi
if [ ! -s "$WORK/gcloud.calls" ]; then pass "guard-prod-no-origin: gcloud not called"; else fail "guard-prod-no-origin: gcloud was called"; fi

# Guard: unset DEPLOY_ENVIRONMENT is skipped.
: > "$WORK/gcloud.calls"
run_case guard-unset-env 0 "$P200" DEPLOY_ENVIRONMENT=
if [ ! -s "$WORK/gcloud.calls" ] && [ "$(wc -l < "$WORK/log200.jsonl")" = 1 ]; then pass "guard-unset-env: no gcloud call, no request"; else fail "guard-unset-env: side effect"; fi

if [ "$FAILS" = 0 ]; then echo "all checks passed"; exit 0; fi
echo "$FAILS check(s) failed"
exit 1
