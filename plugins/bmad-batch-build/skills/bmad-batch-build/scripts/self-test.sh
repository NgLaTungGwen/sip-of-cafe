#!/usr/bin/env bash
# usage: self-test.sh [<project root> ...]
#
# Checks the skill itself: every shell script parses, every Python script
# compiles, the unit tests in tests/ pass and leave the repository the skill
# lives in unchanged (repo-state.sh), and, for each project root given,
# one trivial Vitest test runs through heavy.sh (check-test-env.sh). The
# enhancer runs it before committing a change and ship-enhancement.sh before
# publishing one. 0.9.0 shipped a heavy.sh that stopped every api suite
# because nothing like this ran.
#
# Prints one line per check and "self-test: ok" or "self-test: FAILED", and
# exits 0 or 1.
set -uo pipefail
# Tests build fixture repositories and run git in them. An inherited GIT_DIR
# (as inside `git rebase --exec` or a hook) would send those writes to the
# caller's repository instead, so none of these reach anything below.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES
skill="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
py=$(command -v python || command -v python3)
# The interpreter itself, not a version-manager shim: the tests below run
# with a throwaway HOME, where a shim can't find its configuration.
py=$("$py" -c 'import sys; print(sys.executable)')
fail=0
# What the tests must leave alone in the repository this skill lives in.
repo_before=$(bash "$skill/scripts/repo-state.sh" "$skill")

for f in "$skill"/scripts/*.sh; do
  bash -n "$f" || { echo "FAIL syntax: $f"; fail=1; }
done
for f in "$skill"/scripts/*.py "$skill"/tests/*.py; do
  "$py" -m py_compile "$f" 2>&1 || { echo "FAIL compile: $f"; fail=1; }
done
find "$skill" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null

# Each test module isolates itself (tests/isolation.py); this also covers a
# module that forgets to. The project checks further down keep the real HOME,
# where Node and its caches live.
home=$(mktemp -d)
trap 'rm -rf "$home"' EXIT
: > "$home/.gitconfig"
for t in "$skill"/tests/test_*.py; do
  out=$(env -u XDG_CONFIG_HOME -u XDG_DATA_HOME -u XDG_STATE_HOME -u XDG_CACHE_HOME \
        HOME="$home" USERPROFILE="$home" GIT_CONFIG_GLOBAL="$home/.gitconfig" GIT_CONFIG_NOSYSTEM=1 \
        SELF_TEST_BASH="$BASH" "$py" -W ignore "$t" 2>&1)
  if [ $? -eq 0 ]; then
    echo "$(basename "$t"): $(echo "$out" | grep -m1 '^Ran ')"
  else
    echo "$out" | grep -A8 -E '^(FAIL|ERROR):'
    echo "FAIL $(basename "$t")"
    fail=1
  fi
done
find "$skill" -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null

repo_after=$(bash "$skill/scripts/repo-state.sh" "$skill")
if [ -z "$repo_before" ]; then
  echo "repo guard: skipped (not in a git checkout)"
elif [ "$repo_before" = "$repo_after" ]; then
  echo "repo guard: ok"
else
  echo "FAIL repo guard: the tests changed the real repository (< before, > after):"
  diff <(echo "$repo_before") <(echo "$repo_after") | grep '^[<>]'
  fail=1
fi

for root in "$@"; do
  out=$(bash "$skill/scripts/check-test-env.sh" "$root")
  echo "$root: $out"
  case $out in *BROKEN*) fail=1 ;; esac
done

if [ "$fail" -eq 0 ]; then echo "self-test: ok"; else echo "self-test: FAILED"; fi
exit "$fail"
