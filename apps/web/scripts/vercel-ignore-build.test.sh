#!/bin/sh
# Tests for apps/web/scripts/vercel-ignore-build.sh (Vercel Ignored Build Step).
# Run: sh apps/web/scripts/vercel-ignore-build.test.sh
# Builds throwaway git repositories under a temp dir; exit 0 if every case passes.
# Vercel's exit-code convention: 1 = build, 0 = skip.

set -u

here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
script="$here/vercel-ignore-build.sh"
PROD_ID="prj_s11e4DO9oDypv6QDphBZ2bnXwMb4"

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT INT TERM

pass=0
fail=0

git_q() {
  git -c user.name=test -c user.email=test@example.com -c commit.gpgsign=false "$@"
}

commit_file() {
  # commit_file <repo> <path> <message>
  mkdir -p "$1/$(dirname -- "$2")"
  printf '%s\n' "$3" >>"$1/$2"
  git_q -C "$1" add -- "$2"
  git_q -C "$1" commit -q -m "$3"
}

new_repo() {
  # new_repo <name>: repo with one base commit touching web and docs.
  r="$tmp/$1"
  mkdir -p "$r"
  git_q init -q "$r"
  commit_file "$r" apps/web/src/page.tsx "base web"
  commit_file "$r" docs/base.md "base docs"
  printf '%s\n' "$r"
}

# expect <expected exit> <repo> <label> [VAR=value ...]
expect() {
  want=$1
  repo=$2
  label=$3
  shift 3
  out=$(cd "$repo/apps/web" && env -u VERCEL_GIT_PREVIOUS_SHA -u VERCEL_PROJECT_NAME \
    -u VERCEL_PROJECT_ID -u VERCEL_ENV "$@" sh "$script" 2>&1)
  got=$?
  if [ "$got" = "$want" ]; then
    pass=$((pass + 1))
    printf 'ok    %s (exit %s)\n' "$label" "$got"
  else
    fail=$((fail + 1))
    printf 'FAIL  %s (want exit %s, got %s)\n%s\n' "$label" "$want" "$got" "$out"
  fi
}

# expect_absent <path> <label>: the script must not have created <path>.
expect_absent() {
  if [ -e "$1" ]; then
    fail=$((fail + 1))
    printf 'FAIL  %s (%s exists)\n' "$2" "$1"
  else
    pass=$((pass + 1))
    printf 'ok    %s\n' "$2"
  fi
}

# check <label> <command> [arg ...]: the command must succeed.
check() {
  label=$1
  shift
  if "$@"; then
    pass=$((pass + 1))
    printf 'ok    %s\n' "$label"
  else
    fail=$((fail + 1))
    printf 'FAIL  %s\n' "$label"
  fi
}

# out_has <text>: the output of the last expect contains <text>; prints that output if not.
out_has() {
  case "$out" in
    *"$1"*) return 0 ;;
  esac
  printf '%s\n' "$out"
  return 1
}

# --- Path rule with a known previous deployment -------------------------------
r=$(new_repo paths)
base=$(git -C "$r" rev-parse HEAD)
commit_file "$r" apps/api/main.py "backend only"
commit_file "$r" docs/adr.md "adr only"
commit_file "$r" supabase/migrations/0001.sql "migration only"
expect 0 "$r" "backend/ADR/migration-only since previous -> skip" VERCEL_GIT_PREVIOUS_SHA="$base"

commit_file "$r" apps/web/src/page.tsx "web change"
expect 1 "$r" "apps/web changed since previous -> build" VERCEL_GIT_PREVIOUS_SHA="$base"

commit_file "$r" contracts/openapi.yaml "contract change"
r2=$(new_repo contracts)
cbase=$(git -C "$r2" rev-parse HEAD)
commit_file "$r2" contracts/taxonomy.json "taxonomy"
expect 1 "$r2" "contracts/taxonomy.json changed -> build" VERCEL_GIT_PREVIOUS_SHA="$cbase"

# --- No / unresolvable previous deployment -> build ---------------------------
r=$(new_repo multi)
commit_file "$r" apps/web/src/page.tsx "web change in earlier commit"
commit_file "$r" docs/last.md "docs only in last commit"
expect 1 "$r" "empty previous SHA, earlier commit web, last commit docs -> build"
expect 1 "$r" "empty previous SHA (explicit empty) -> build" VERCEL_GIT_PREVIOUS_SHA=""

r=$(new_repo single)
expect 1 "$r" "empty previous SHA, single commit -> build"

expect 1 "$r" "previous SHA not a commit (unknown) -> build" \
  VERCEL_GIT_PREVIOUS_SHA=0000000000000000000000000000000000000000
expect 1 "$r" "previous SHA looks like an option -> build" VERCEL_GIT_PREVIOUS_SHA=--output=x

# Shallow clone whose previous deployment is older than the clone, no remote to fetch from.
r=$(new_repo shallowsrc)
old=$(git -C "$r" rev-parse HEAD)
commit_file "$r" docs/a.md "a"
commit_file "$r" docs/b.md "b"
git clone -q --depth=1 "file://$r" "$tmp/shallow"
git -C "$tmp/shallow" remote remove origin
expect 1 "$tmp/shallow" "shallow clone, previous SHA older than clone, unfetchable -> build" \
  VERCEL_GIT_PREVIOUS_SHA="$old"

# Shallow clone where the previous deployment can be fetched: docs-only -> skip.
r=$(new_repo fetchsrc)
old=$(git -C "$r" rev-parse HEAD)
commit_file "$r" docs/a.md "a"
commit_file "$r" docs/b.md "b"
git clone -q --depth=1 "file://$r" "$tmp/fetchable"
expect 0 "$tmp/fetchable" "shallow clone, previous SHA fetchable, docs-only -> skip" \
  VERCEL_GIT_PREVIOUS_SHA="$old"

# --- Previous SHA format: 7-40 hex characters, else build ------------------------
# Docs-only since the base commit, so an accepted value skips (exit 0) and a rejected one builds.
r=$(new_repo shafmt)
sha=$(git -C "$r" rev-parse HEAD)
commit_file "$r" docs/later.md "docs only"
nl='
'
expect 0 "$r" "previous SHA, 7 hex chars, docs-only -> skip" \
  VERCEL_GIT_PREVIOUS_SHA="$(printf '%.7s' "$sha")"
expect 0 "$r" "previous SHA, 12 hex chars, docs-only -> skip" \
  VERCEL_GIT_PREVIOUS_SHA="$(printf '%.12s' "$sha")"
expect 0 "$r" "previous SHA, 40 hex chars, docs-only -> skip" VERCEL_GIT_PREVIOUS_SHA="$sha"
expect 1 "$r" "previous SHA, 6 hex chars (too short) -> build" \
  VERCEL_GIT_PREVIOUS_SHA="$(printf '%.6s' "$sha")"
expect 1 "$r" "previous SHA, 41 hex chars (too long) -> build" VERCEL_GIT_PREVIOUS_SHA="${sha}0"
expect 1 "$r" "previous SHA, 40 chars with non-hex 'g' -> build" \
  VERCEL_GIT_PREVIOUS_SHA="$(printf '%.39s' "$sha")g"
expect 1 "$r" "previous SHA starting with '-' (--output=...) -> build" \
  VERCEL_GIT_PREVIOUS_SHA="--output=$tmp/should-not-exist"
expect_absent "$tmp/should-not-exist" "previous SHA --output=... created no file"
expect 1 "$r" "previous SHA with trailing space -> build" VERCEL_GIT_PREVIOUS_SHA="$sha "
expect 1 "$r" "previous SHA with leading space -> build" VERCEL_GIT_PREVIOUS_SHA=" $sha"
expect 1 "$r" "previous SHA with newline then --output=... -> build" \
  VERCEL_GIT_PREVIOUS_SHA="$sha$nl--output=$tmp/nl-should-not-exist"
expect_absent "$tmp/nl-should-not-exist" "previous SHA newline injection created no file"

# --- #509: format check, ref names, uppercase hex -------------------------------
# Docs-only since the base commit, so an accepted value skips (exit 0) and a rejected one builds.
r=$(new_repo refs)
refbase=$(git -C "$r" rev-parse HEAD)
# Make sure the first 7 characters of the base SHA contain a-f, so the uppercase form differs from
# the lowercase one in both the 40-character and the 7-character check.
n=0
while :; do
  case "$(printf '%.7s' "$refbase")" in
    *[abcdef]*) break ;;
  esac
  n=$((n + 1))
  commit_file "$r" docs/letters.md "docs only $n"
  refbase=$(git -C "$r" rev-parse HEAD)
done
commit_file "$r" docs/after.md "docs only"
upper=$(printf '%s' "$refbase" | tr 'abcdef' 'ABCDEF')
upper7=$(printf '%.7s' "$upper")
check "uppercase short SHA under test is 7 characters" [ "${#upper7}" -eq 7 ]
expect 0 "$r" "previous SHA, uppercase 40 hex chars, docs-only -> skip" VERCEL_GIT_PREVIOUS_SHA="$upper"
expect 0 "$r" "previous SHA, uppercase 7 hex chars, docs-only -> skip" VERCEL_GIT_PREVIOUS_SHA="$upper7"
git -C "$r" branch -f main HEAD 2>/dev/null || true
expect 1 "$r" "previous SHA is ref name 'main' -> build" VERCEL_GIT_PREVIOUS_SHA=main
expect 1 "$r" "previous SHA is ref expression 'HEAD~1' -> build" VERCEL_GIT_PREVIOUS_SHA='HEAD~1'
expect 1 "$r" "previous SHA is ref name 'origin/main' -> build" VERCEL_GIT_PREVIOUS_SHA=origin/main
# Branch names of 7-40 characters pass the length check, so only the character check rejects them.
# They point at HEAD: if that check were bypassed, git diff would find no change and skip (exit 0).
for name in release release-next; do
  git -C "$r" branch -f "$name" HEAD
  expect 1 "$r" "previous SHA is ref name '$name' (${#name} chars) -> build" \
    VERCEL_GIT_PREVIOUS_SHA="$name"
  check "ref name '$name' is rejected by the format check" out_has "invalid format"
done

# --- #509: regression, tab / CR / glob / full-width / rev expressions -> build ---
tab=$(printf '\t')
cr=$(printf '\r')
short7=$(printf '%.7s' "$refbase")
expect 1 "$r" "previous SHA with tab -> build" VERCEL_GIT_PREVIOUS_SHA="$short7$tab"
expect 1 "$r" "previous SHA with leading tab -> build" VERCEL_GIT_PREVIOUS_SHA="$tab$short7"
expect 1 "$r" "previous SHA with CR -> build" VERCEL_GIT_PREVIOUS_SHA="$short7$cr"
expect 1 "$r" "previous SHA with trailing CRLF -> build" VERCEL_GIT_PREVIOUS_SHA="$short7$cr$nl"
expect 1 "$r" "previous SHA glob '*' -> build" VERCEL_GIT_PREVIOUS_SHA='*'
expect 1 "$r" "previous SHA glob '?' -> build" VERCEL_GIT_PREVIOUS_SHA='?'
expect 1 "$r" "previous SHA glob '[a-f]' -> build" VERCEL_GIT_PREVIOUS_SHA='[a-f]'
expect 1 "$r" "previous SHA hex with trailing glob '*' -> build" VERCEL_GIT_PREVIOUS_SHA="$short7*"
expect 1 "$r" "previous SHA hex with glob '?' -> build" VERCEL_GIT_PREVIOUS_SHA="$short7?"
expect 1 "$r" "previous SHA full-width hex digits -> build" \
  VERCEL_GIT_PREVIOUS_SHA='ａｂｃ１２３４'
expect 1 "$r" "previous SHA hex with full-width space -> build" \
  VERCEL_GIT_PREVIOUS_SHA="${short7}　"
expect 1 "$r" "previous SHA rev expression '^' -> build" VERCEL_GIT_PREVIOUS_SHA="$short7^"
expect 1 "$r" "previous SHA rev expression '~1' -> build" VERCEL_GIT_PREVIOUS_SHA="$short7~1"
expect 1 "$r" "previous SHA rev expression '..' -> build" \
  VERCEL_GIT_PREVIOUS_SHA="$short7..$(printf '%.7s' "$(git -C "$r" rev-parse HEAD)")"
expect 1 "$r" "previous SHA rev expression '@{u}' -> build" VERCEL_GIT_PREVIOUS_SHA="$short7@{u}"
expect 1 "$r" "previous SHA rev expression '@{u}' alone -> build" VERCEL_GIT_PREVIOUS_SHA='@{u}'

# --- #509: git diff failure -> build --------------------------------------------
# A fake 'git' earlier on PATH fails only 'git diff' with exit 128 and passes everything else
# through, so the base SHA is valid and reachable and only the comparison fails.
real_git=$(command -v git)
shim="$tmp/gitshim"
mkdir -p "$shim"
cat >"$shim/git" <<EOF
#!/bin/sh
for a in "\$@"; do
  if [ "\$a" = diff ]; then
    echo "fake git: diff failure" >&2
    exit 128
  fi
done
exec "$real_git" "\$@"
EOF
chmod +x "$shim/git"
expect 0 "$r" "previous SHA valid, docs-only, real git (control) -> skip" \
  VERCEL_GIT_PREVIOUS_SHA="$refbase"
expect 1 "$r" "previous SHA valid, docs-only, git diff fails (exit 128) -> build" \
  PATH="$shim:$PATH" VERCEL_GIT_PREVIOUS_SHA="$refbase"
expect 1 "$r" "previous SHA well-formed but nonexistent -> build" \
  VERCEL_GIT_PREVIOUS_SHA=deadbeefdeadbeefdeadbeefdeadbeefdeadbeef

# --- #509: git diff keeps --end-of-options before the base ----------------------
# --end-of-options (git >= 2.24) is defence in depth: the format check already rejects anything
# starting with '-', so no input can show that the flag is missing. Assert it on the source instead.
# [^#]* keeps a commented-out command or a trailing comment from matching.
check "git diff passes --end-of-options before \$base" \
  grep -q '^[^#]*git diff [^#]*--end-of-options "\$base"' "$script"

# --- guthub-prod preview rule and project-id fallback ---------------------------
r=$(new_repo prod)
# The temp repo needs the script and config where ignoreCommand looks for them.
mkdir -p "$r/apps/web/scripts"
cp "$script" "$here/../vercel.json" "$r/apps/web/"
mv "$r/apps/web/vercel-ignore-build.sh" "$r/apps/web/scripts/"
pbase=$(git -C "$r" rev-parse HEAD)
commit_file "$r" apps/web/src/page.tsx "web change"
expect 0 "$r" "guthub-prod by name, preview, web change -> skip" \
  VERCEL_PROJECT_NAME=guthub-prod VERCEL_ENV=preview VERCEL_GIT_PREVIOUS_SHA="$pbase"
expect 0 "$r" "guthub-prod by id fallback (no name), preview -> skip" \
  VERCEL_PROJECT_ID="$PROD_ID" VERCEL_ENV=preview VERCEL_GIT_PREVIOUS_SHA="$pbase"
expect 1 "$r" "guthub-prod by name, production, web change -> build" \
  VERCEL_PROJECT_NAME=guthub-prod VERCEL_ENV=production VERCEL_GIT_PREVIOUS_SHA="$pbase"
expect 1 "$r" "guthub-prod by id fallback, production, web change -> build" \
  VERCEL_PROJECT_ID="$PROD_ID" VERCEL_ENV=production VERCEL_GIT_PREVIOUS_SHA="$pbase"
expect 1 "$r" "staging guthub by name, preview, web change -> build" \
  VERCEL_PROJECT_NAME=guthub VERCEL_PROJECT_ID="$PROD_ID" VERCEL_ENV=preview \
  VERCEL_GIT_PREVIOUS_SHA="$pbase"
expect 1 "$r" "other project id, preview, web change -> build" \
  VERCEL_PROJECT_ID=prj_other VERCEL_ENV=preview VERCEL_GIT_PREVIOUS_SHA="$pbase"

# --- ignoreCommand string from the Root Directory apps/web ----------------------
cmd=$(sed -n 's/.*"ignoreCommand": "\(.*\)".*/\1/p' "$here/../vercel.json" | sed 's/\\"/"/g')
out=$(cd "$r/apps/web" && env -u VERCEL_GIT_PREVIOUS_SHA sh -c "$cmd" 2>&1)
got=$?
if [ "$got" = "1" ]; then
  pass=$((pass + 1)); printf 'ok    ignoreCommand from apps/web (exit 1)\n'
else
  fail=$((fail + 1)); printf 'FAIL  ignoreCommand from apps/web (got %s)\n%s\n' "$got" "$out"
fi

printf '\n%s passed, %s failed\n' "$pass" "$fail"
[ "$fail" = "0" ]
