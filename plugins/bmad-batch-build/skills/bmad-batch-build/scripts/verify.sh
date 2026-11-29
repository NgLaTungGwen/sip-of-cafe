#!/usr/bin/env bash
# Verify of an integration worktree: the project profile's checks and its
# full suite, all at the same time, limited to what the branch changed.
#
# usage: verify.sh <worktree> [--no-test] [--full] [--only <check>[,<check>]]
#
# The checks are the profile's "checks", plus its suite as the check "suite"
# unless a check already runs it, plus each of its other_packages' suites as
# "<dir>-suite" the same way. A project without a profile gets the checks
# detect would write (profile_eff), so no project's layout is written here.
#
# What runs: the checks whose dir has a code change since the merge base with
# the base branch (affected.py select; the second block of output says which
# and why). A change to docs, YAML or scripts only runs no check at all. A
# path that can break any test (affected.py FORCE_FULL: migrations, test
# setup, vitest/tsconfig config, lockfiles, the profile; and the profile's
# hotspots.force_full) runs everything, and so does --full. With no diff to
# read (no git or no commit), everything runs. --no-test skips every check
# whose name ends in "test" or "suite". --only runs just the named checks,
# the way to re-run the one that failed after a fix. --apps and --infra are
# accepted for older prompts and ignored.
#
# A check that passed is not run twice on the same tree: its rc is kept under
# <git dir>/bmad/verify/<HEAD^{tree}>/<check>.rc, with its command, and a later
# verify of the same tree (clean, same command) reuses it and prints
# "cached: <check>". A fix commit changes the tree, so after one the checks
# the diff selects run again.
#
# When the project has a database (the profile's "database", or a postgres
# DATABASE_URL in .env) and a test suite is selected, its port must answer:
# otherwise database.rc is 1, the suites don't run, and verify fails, instead
# of the database suites skipping themselves and verify saying ok.
#
# Failures recorded as already failing on the base commit (affected.py known)
# are named with "known-on-base:" lines; they still fail the verify.
#
# It also runs the count ratchets the PR pipeline enforces (ci-ratchets.py:
# `--max-warnings $(API_MAX_WARNINGS)` and the like), because a local lint
# without the cap passes while the server fails (sonar-zero-5).
#
# Logs go to a temp folder outside the worktree, so the tree stays clean. The
# last lines print the folder and one "<check>.rc:<exit code>" line per check.
# It exits 1 when any check's rc is not 0, so `bg.sh wait` reports a failure
# instead of "ok" (sonar-zero-5: "verify: ok" with apps.rc:2).
# Run it through heavy.sh with --weight 3, because it starts several heavy
# commands at once.
set -uo pipefail

wt=$1; shift
notest=0 full=0 only=""
while [ $# -gt 0 ]; do
  case $1 in
    --apps|--infra) ;;
    --no-test) notest=1 ;;
    --full) full=1 ;;
    --only) only=${2:-}; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
  shift
done

v=$(mktemp -d)
# Named first as well as last, so whoever waits can tail <check>.log there
# while the checks run (verify.log stayed empty until the end before).
echo "logs: $v"
cd "$wt" || exit 2
wt=$(pwd)
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
py=$(command -v python || command -v python3)
. "$here/lib-profile.sh"
base=$(base_ref "$wt")

# The cache of passed checks, for a clean tree only: HEAD^{tree} says nothing
# about uncommitted changes.
cache="" tree=""
if gd=$(git rev-parse --absolute-git-dir 2>/dev/null) && tree=$(git rev-parse --verify -q 'HEAD^{tree}' 2>/dev/null) \
    && [ -z "$(git status --porcelain 2>/dev/null)" ]; then
  cache="$gd/bmad/verify/$tree"
fi

# select <rows>: decides, from "name<TAB>dir<TAB>kind" rows, which checks run,
# prints the choice and why, and keeps the chosen ones in $v/.selected.
# Without Python every row runs.
select_checks() {
  local rows=$1 flags=() line what name kind why
  [ "$notest" = 1 ] && flags+=(--no-test)
  [ "$full" = 1 ] && flags+=(--full)
  [ -n "$only" ] && flags+=(--only "$only")
  : > "$v/.selected"
  if [ -z "$py" ]; then
    printf '%s\n' "$rows" | awk -F'\t' 'NF {print $1 "\t" $3}' > "$v/.selected"
    return
  fi
  while IFS=$'\t' read -r what name kind why; do
    case $what in
      mode) echo "selection: $name ($kind)" ;;
      select) printf '%s\t%s\n' "$name" "$kind" >> "$v/.selected"; echo "  run  $name: $why" ;;
      skip) echo "  skip $name: $why" ;;
    esac
  done < <(printf '%s\n' "$rows" | "$py" "$here/affected.py" select "$wt" --base "$base" "${flags[@]}" \
             --separate "$separate" | tr -d '\r')
  [ -n "$cache" ] && echo "cache: tree ${tree:0:12}" || echo "cache: off (uncommitted changes, or no commit)"
  # The database, before any suite needs it.
  if awk -F'\t' '$2=="test" {f=1} END {exit !f}' "$v/.selected"; then
    local msg
    if ! msg=$("$py" "$here/affected.py" db "$wt" | tr -d '\r'); then
      echo "$msg" > "$v/database.log"; echo 1 > "$v/database.rc"
      echo "$msg"
      awk -F'\t' '$2=="test" {print "  skip " $1 ": the database is down"}' "$v/.selected"
      awk -F'\t' '$2!="test"' "$v/.selected" > "$v/.selected.tmp" && mv "$v/.selected.tmp" "$v/.selected"
    else
      echo "$msg"
    fi
  fi
}
want() { awk -F'\t' -v n="$1" '$1==n {f=1} END {exit !f}' "$v/.selected"; }

# run_check <name> <dir> <cmd>: runs one check into <name>.log/.rc, or reuses
# its rc 0 from an earlier verify of the same tree. Sets ran=1 when it ran.
run_check() {
  local name=$1 d=$2 cmd=$3 rc key
  key="$d"$'\t'"$cmd"
  if [ -n "$cache" ] && [ "$(cat "$cache/$name.rc" 2>/dev/null)" = 0 ] \
      && [ "$(cat "$cache/$name.cmd" 2>/dev/null)" = "$key" ]; then
    echo 0 > "$v/$name.rc"
    echo "passed at tree $tree in an earlier verify; not run again" > "$v/$name.log"
    echo "cached: $name (passed at tree ${tree:0:12})"
    return 0
  fi
  (cd "$wt/$d" && bash -c "$cmd") > "$v/$name.log" 2>&1; rc=$?
  echo $rc > "$v/$name.rc"
  ran=1
  if [ -n "$cache" ]; then
    mkdir -p "$cache" && printf '%s' "$key" > "$cache/$name.cmd" && echo $rc > "$cache/$name.rc"
  fi
  return 0
}

# The pipeline's ratchets, one "<name>	<dir>	<cmd>" line each.
ratchets=""
[ -n "$py" ] && ratchets=$("$py" "$here/ci-ratchets.py" "$wt" 2>/dev/null | tr -d '\r')
# ratchet_rows: the ratchets as selection rows.
ratchet_rows() {
  local name d cmd
  while IFS=$'\t' read -r name d cmd; do
    [ -n "$cmd" ] && printf '%s\t%s\tratchet\n' "$name" "$d"
  done <<< "$ratchets"
}
# run_ratchets: runs the selected ratchets one after another (they are heavy
# and share the install).
run_ratchets() {
  local name d cmd
  while IFS=$'\t' read -r name d _; do
    [ -n "$name" ] && want "$name" || continue
    cmd=$(printf '%s\n' "$ratchets" | awk -F'\t' -v n="$name" '$1==n {sub(/^[^\t]*\t[^\t]*\t/, ""); print; exit}')
    run_check "$name" "$d" "$cmd"
  done < <(ratchet_rows)
}
has_ratchet() { printf '%s\n' "$ratchets" | awk -F'\t' -v w="$1" '$2 == w {f=1} END {exit !f}'; }

# finish: print the folder and the rc lines, and exit 1 when any is not 0.
finish() {
  echo "logs: $v"
  if ! ls "$v"/*.rc > /dev/null 2>&1; then
    echo "${1:-no checks}"
    exit 0
  fi
  # Failures already known on the base commit, named so they are triaged once.
  if [ -n "$py" ] && grep -qvx 0 "$v"/*.rc; then
    local name sha note
    while IFS=$'\t' read -r name sha note; do
      [ -f "$v/$name.rc" ] && [ "$(cat "$v/$name.rc")" != 0 ] && echo "known-on-base: $name ($base $sha): $note"
    done < <("$py" "$here/affected.py" known "$wt" --base "$base" | tr -d '\r')
  fi
  grep -H . "$v"/*.rc | sed 's#.*/##'
  if grep -qvx 0 "$v"/*.rc; then exit 1; fi
  exit 0
}

# The project profile's checks (or the detected ones), all at once, and its
# full suite as the check "suite" unless a check already runs it (one in the
# suite's dir with the same command or a name ending in "test"): with
# "checks" listed, the suite never ran, and synthesis is where it runs once.
# Each of its other_packages' suites joins the same way, as "<dir>-suite",
# and a change under one of those folders selects only its own checks.
# A lint check in a dir whose pipeline lint has a cap (a ratchet) gives way
# to the ratchet, which runs the same lint with the cap.
[ -n "$PROFILE_PY" ] || { echo "verify: no Python 3 to read the project profile with" >&2; exit 2; }
checks=$(profile_eff "$wt" checks)
# has_check <dir> <cmd>: a check in <dir> already runs <cmd> or is a test.
has_check() {
  printf '%s\n' "$checks" | SD=$1 SC=$2 awk -F'\t' '$2 == ENVIRON["SD"] && ($3 == ENVIRON["SC"] || $1 ~ /test$/) {f=1} END {exit !f}'
}
# ENVIRON, not -v: awk -v would turn a backslash in the command into an escape.
suites=$(profile_eff "$wt" suite | awk -F'\t' '{a[$1]=$2} END {if (a["cmd"] != "") print "suite\t" a["dir"] "\t" a["cmd"]}')
# The other packages' folders are separate: a change there selects their own
# checks, not the ones in "." (whose suite does not reach them).
separate=""
while IFS=$'\t' read -r d _ _ sc; do
  [ -n "$d" ] || continue
  separate+="${separate:+,}$d"
  [ "$sc" != - ] && suites+=$'\n'"$(echo "$d" | tr '/' '-')-suite"$'\t'"$d"$'\t'"$sc"
done <<< "$(profile_eff "$wt" other_packages)"
while IFS=$'\t' read -r name d cmd; do
  [ -n "$cmd" ] && ! has_check "${d:-.}" "$cmd" && checks=$(printf '%s\n%s\n' "$checks" "$name"$'\t'"$d"$'\t'"$cmd")
done <<< "$suites"
checks=$(printf '%s\n' "$checks" | sed '/^$/d')
# The pipeline's ratchets, unless the profile already carries a capped check.
capped=0; echo "$checks" | grep -q -- '--max-' && capped=1
if [ "$capped" = 0 ] && [ -n "$ratchets" ]; then
  checks=$(printf '%s\n' "$checks" | while IFS=$'\t' read -r name d cmd; do
    [[ $name == *lint ]] && has_ratchet "${d:-.}" && continue
    printf '%s\t%s\t%s\n' "$name" "$d" "$cmd"
  done)
fi
[ -n "$checks" ] || { echo "no checks: the project profile lists none"; exit 0; }
rows=$(printf '%s\n' "$checks" | awk -F'\t' 'NF {print $1 "\t" $2 "\t" (($1 ~ /(test|suite)$/) ? "test" : "check")}')
[ "$capped" = 1 ] || rows+=$'\n'$(ratchet_rows)
select_checks "$rows"
while IFS=$'\t' read -r name d cmd; do
  [ -n "$cmd" ] && want "$name" || continue
  run_check "$name" "$d" "$cmd" &
done <<< "$checks"
wait
[ "$capped" = 1 ] || run_ratchets
finish "no checks selected"
