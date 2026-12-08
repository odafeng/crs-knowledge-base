#!/usr/bin/env bash
# Purge the web's 1-hour fetch cache after a deploy applied migrations (called by .github/workflows/deploy.yml,
# step "Revalidate the site after migrations"). POSTs {"tags":["guthub-content"]} to <DEPLOY_REVALIDATE_ORIGIN>/api/revalidate/.
#
# Needs: PROJECT (Google Cloud project), DEPLOY_ENVIRONMENT (inputs.environment), DEPLOY_REVALIDATE_ORIGIN (vars.DEPLOY_REVALIDATE_ORIGIN, no fallback), and gcloud already authenticated as the
# deployer, which can read the revalidate-secret secret. The origin must be on the built-in allowlist (see below). The secret only lives in a shell variable and reaches
# curl on stdin; it is never put on the command line, in a file, or in the log (except the ::add-mask:: directive).
#
# Exit 0 only on HTTP 2xx. Anything else (3xx such as the 308 Next.js answers without a trailing slash, 4xx, 5xx,
# connection errors, an empty secret, gcloud failing) exits 1 and fails the deploy run. Migrations are not rolled back.
#
# Structure: the logic is in functions so that scripts/revalidate-after-deploy.test.sh can source this file and call
# revalidate_main with its own allowlist (its TLS stubs listen on https://127.0.0.1:<port>). When this file is executed
# (bash scripts/revalidate-after-deploy.sh, as deploy.yml does), the guard at the bottom calls revalidate_main with no
# arguments, so the built-in allowlist is used. Command-line arguments and the environment cannot change the allowlist.
# First command on purpose: a BASH_ENV DEBUG trap whose action fails would abort the script under an inherited set -e
# before anything else runs, unless this very first command turns errexit off. It also turns off xtrace so the secret
# can never be traced.
set +ex
set -uo pipefail

# Startup hardening (#443, Quincy #438 review, low): BASH_ENV (sourced by non-interactive bash before this file), an
# exported variable or an exported function can pre-define the allowlist or the functions below, possibly as readonly.
# Without set -e the definitions below would then fail silently and the pre-defined values would be used.
#
# 1. The special builtins this script depends on (directly, or via declare/readonly) are switched back on, and alias
#    expansion is switched off, so a BASH_ENV file cannot replace them with its own function or alias.
# 2. Refuse to run (exit 1) if the allowlist or any of the functions is already defined in this shell.
# 3. The allowlist is defined and made readonly in one statement, and the functions are made readonly right after
#    they are defined, so a DEBUG trap installed by BASH_ENV cannot replace them between commands.
# 0. A BASH_ENV file can shadow a builtin with a function of the same name (for example builtin() { return 1; }), which
#    would blind the declare checks below. In posix mode the special builtins (unset, set, ...) are found before
#    functions, so unset -f can remove the shadows of the builtins used here first. (If such a shadow is readonly, unset -f
#    fails and posix mode ends the shell: it exits 1 without running anything.) deploy.yml also starts this script with
#    bash --noprofile --norc -p, which ignores BASH_ENV and inherited functions altogether; this is the second layer.
set -o posix
unset -f builtin command declare compgen enable readonly trap eval export shopt local
set +o posix
eval 'shopt -u expand_aliases' 2> /dev/null || true
# Drop DEBUG/RETURN/ERR traps a BASH_ENV file may have installed; they would otherwise run before every command below.
# (The assignment is wrapped in eval so a failing trap action cannot trip an inherited set -e.)
eval 'trap - DEBUG RETURN ERR' 2> /dev/null || true
for revalidate_builtin in set unset declare enable readonly trap eval export local exit return shopt; do
  builtin enable "$revalidate_builtin" 2> /dev/null || true
done
unset revalidate_builtin
revalidate_startup_problem=""
if builtin declare -p REVALIDATE_BUILTIN_ALLOWED_ORIGINS > /dev/null 2>&1; then
  revalidate_startup_problem="REVALIDATE_BUILTIN_ALLOWED_ORIGINS is already defined"
fi
for revalidate_fn in revalidate_origin_allowed revalidate_main; do
  if builtin declare -F "$revalidate_fn" > /dev/null 2>&1; then
    revalidate_startup_problem="function $revalidate_fn is already defined"
  fi
done
if [ -n "$revalidate_startup_problem" ]; then
  echo "::error::Refusing to run: $revalidate_startup_problem before this script defined it (for example via BASH_ENV)."
  exit 1
fi
unset revalidate_fn revalidate_startup_problem

# Origin allowlist: the Bearer secret is only ever sent to one of these exact origins. www is listed only because it is a
# domain we own; production must be configured with the apex https://guthub.tw (www answers POST with a 308 redirect and
# curl does not follow redirects, so the step would fail).
readonly -a REVALIDATE_BUILTIN_ALLOWED_ORIGINS=(https://guthub.tw https://www.guthub.tw)

# revalidate_origin_allowed <origin> <allowed>...: succeed if <origin>, after dropping one trailing slash, equals one of
# the <allowed> origins exactly. No other normalisation, so http://, userinfo, a port, a path, a query and look-alike
# hosts never match.
revalidate_origin_allowed() {
  local origin="${1%/}" allowed
  shift
  for allowed in "$@"; do
    if [ "$origin" = "$allowed" ]; then
      return 0
    fi
  done
  return 1
}
readonly -f revalidate_origin_allowed

# revalidate_main [<allowed origin>...]: run the revalidate. With no arguments the built-in allowlist is used; arguments
# are only given by the test, which sources this file.
# shellcheck disable=SC2120  # arguments are passed by scripts/revalidate-after-deploy.test.sh, which sources this file
revalidate_main() {
  local allowed_origins allowed_list origin url status secret
  if [ "$#" -gt 0 ]; then
    allowed_origins=("$@")
  else
    allowed_origins=("${REVALIDATE_BUILTIN_ALLOWED_ORIGINS[@]}")
  fi
  allowed_list="${allowed_origins[*]}"

  # Guard, second layer (the step's if: in deploy.yml already limits the step to production). Anything other than
  # production is skipped. In production, a missing DEPLOY_REVALIDATE_ORIGIN (vars.DEPLOY_REVALIDATE_ORIGIN, no fallback)
  # or one that is not exactly an allowed origin fails the step. All of this happens before the secret is read or any
  # network call is made; the rejected value is not echoed (it could carry userinfo).
  if [ "${DEPLOY_ENVIRONMENT:-}" != "production" ]; then
    echo "::notice::Post-deploy revalidate skipped: deploy environment is '${DEPLOY_ENVIRONMENT:-}' (only production)."
    return 0
  fi
  if [ -z "${DEPLOY_REVALIDATE_ORIGIN:-}" ]; then
    echo "::error::DEPLOY_REVALIDATE_ORIGIN is not set for the production environment. Set it to https://guthub.tw before enabling DEPLOY_REVALIDATE_ENABLED."
    return 1
  fi
  if ! revalidate_origin_allowed "$DEPLOY_REVALIDATE_ORIGIN" "${allowed_origins[@]}"; then
    echo "::error::DEPLOY_REVALIDATE_ORIGIN is not an allowed origin (must be exactly one of: $allowed_list; no http, userinfo, port or path)."
    return 1
  fi

  secret="$(gcloud secrets versions access latest --secret=revalidate-secret --project="${PROJECT:?PROJECT is not set}")" || {
    echo "::error::Could not read revalidate-secret from Secret Manager. Migrations are applied; rerun this deploy later or POST to /api/revalidate/ by hand."
    return 1
  }
  if [ -z "$secret" ]; then
    echo "::error::revalidate-secret is empty"
    return 1
  fi
  echo "::add-mask::$secret"

  origin="${DEPLOY_REVALIDATE_ORIGIN%/}"
  # Trailing slash: Next.js trailingSlash answers 308 on POST without it.
  url="$origin/api/revalidate/"

  status="$(printf 'Authorization: Bearer %s\n' "$secret" | curl -sS -f -o /dev/null \
    -w '%{http_code}' -H @- -X POST -H 'Content-Type: application/json' \
    --data '{"tags":["guthub-content"]}' --max-time 30 "$url")" || status="${status:-000}"

  case "$status" in
    2??)
      echo "Revalidated guthub-content at $url (HTTP $status)"
      ;;
    *)
      echo "::error::Revalidating $url failed (HTTP $status). Migrations are applied; rerun this deploy or POST to $url by hand."
      return 1
      ;;
  esac
}

readonly -f revalidate_main

# Entry point when executed. Command-line arguments are rejected, so the allowlist cannot be changed from outside.
if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  if [ "$#" -gt 0 ]; then
    echo "::error::revalidate-after-deploy.sh takes no arguments; the origin allowlist is fixed in the script."
    exit 1
  fi
  # shellcheck disable=SC2119  # no arguments on purpose: executed, the built-in allowlist is always used
  revalidate_main
  exit $?
fi
