#!/usr/bin/env bash
# The mechanical part of synthesis: merge the unit branches, then check and
# repair what merges cleanly but breaks.
#
# usage: merge-units.sh <worktree> [--installed <rev>] [<branch>:<title> ...]
#
# Merges each branch in order with --no-ff. A branch already in HEAD is
# skipped, so after resolving a conflict (and committing it) the same call can
# simply be run again. On a conflict it stops, leaves the merge in progress and
# exits 3 after printing "CONFLICT <branch>" and the conflicted files. When the
# merge has no conflict but git refuses to commit it (a commit-msg hook that
# rejects the message), it leaves the merge in progress and exits 5 after
# printing "REJECTED <branch>" and git's output.
#
# The merge message is "merge: <title>", or the profile's merge_message with
# {title} and {branch} filled in (for a commit-msg hook with its own format).
#
# Once every branch is in, it prints one line per check:
#   MIGRATIONS  ok, or the numbers that collide in a migrations folder (the
#               agent renumbers them)
#   HOTSPOTS    unchanged, or changed: the single-owner hotspots the run changed
#   DEPS        unchanged, or reinstalled (with --installed, the revision the
#               worktree was installed from: the profile's install steps whose
#               lockfile, manifest or when_changed paths differ from it)
#   AFTER_MERGE <dir>: <cmd>: ok, changed files, committed, skipped (<why>) or
#               FAILED; one per profile after_merge step, after DEPS. A step
#               with when_changed runs only when those paths or a lockfile
#               changed since --installed (else the base): profile.py due.
# and exits 0, or 4 when a check needs the agent.
set -uo pipefail

wt=${1:?usage: merge-units.sh <worktree> [--installed <rev>] [<branch>:<title> ...]}
shift
installed="" installed_rev=""
if [ "${1:-}" = --installed ]; then installed=$2; shift 2; fi
cd "$wt" || exit 2
scripts="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
heavy="$scripts/heavy.sh"
. "$scripts/lib-profile.sh"
[ -n "$PROFILE_PY" ] || { echo "merge-units: no Python 3 to read the project profile with" >&2; exit 2; }
# The branch units start from: the project profile's base, else main.
base=$(base_ref "$wt")
template='merge: {title}'
if t=$(profile_get "$wt" merge_message) && [ -n "$t" ]; then template=$t; fi

for arg in "$@"; do
  br=${arg%%:*} title=${arg#*:}
  if git merge-base --is-ancestor "$br" HEAD; then
    echo "MERGED $br (already in HEAD)"
    continue
  fi
  msg=${template//\{title\}/$title}
  msg=${msg//\{branch\}/$br}
  if out=$(git merge --no-ff "$br" -m "$msg" 2>&1); then
    echo "MERGED $br"
  elif [ -n "$(git diff --name-only --diff-filter=U)" ]; then
    echo "CONFLICT $br"
    git diff --name-only --diff-filter=U | sed 's/^/  /'
    exit 3
  else
    # No conflicted file: the merge itself worked and the commit was refused,
    # usually by a commit-msg hook. Finish it with `git commit` and a message
    # the hook accepts, then run the same call again.
    echo "REJECTED $br"
    printf '%s\n' "$out" | tail -n 15 | sed 's/^/  /'
    exit 5
  fi
done

need=0

# Migration numbers: in every tracked folder named migrations, the numeric
# prefixes on HEAD must be unique, so a unit's new file must not reuse a
# number from the base or from another unit.
migs=$(git -c core.quotePath=false ls-files | sed -nE 's#^(.*/)?migrations/[^/]+$#\1migrations#p' | sort -u)
if [ -n "$migs" ]; then
  collided=0
  while IFS= read -r mig; do
    dups=$(ls "$mig" | sed -nE 's/^([0-9]+).*/\1/p' | sort | uniq -d)
    for n in $dups; do
      collided=1
      echo "MIGRATIONS collide on $n in $mig: $(ls "$mig" | grep -E "^$n([^0-9]|$)" | tr '\n' ' ')"
      echo "  added since $base: $(git diff --name-only --diff-filter=A "$base" -- "$mig" | grep -E "/$n([^0-9]|$)" | tr '\n' ' ')"
    done
  done <<< "$migs"
  if [ "$collided" = 0 ]; then echo "MIGRATIONS ok"; else need=1; fi
fi

# Single-owner hotspots (the profile's, else detected) the run changed: their
# prebuild step re-runs below (AFTER_MERGE, through when_changed), and the
# verify after this runs every check, so their dependents get typechecked.
if hot=$("$PROFILE_PY" "$scripts/profile.py" hotspots "$wt" single_owner --changed-since "$base" 2>/dev/null) \
    && [ -n "$hot" ]; then
  echo "HOTSPOTS changed: $(printf '%s\n' "$hot" | tr -d '\r' | paste -sd, - | sed 's/,/, /g')"
else
  echo "HOTSPOTS unchanged"
fi

# Dependencies: rerun each install step of the profile (or the detected one)
# the merges made due (profile.py due: its folder's lockfile or manifest
# changed, or for a step with when_changed, those paths or a lockfile).
# First, so the after-merge steps below build on the merged dependencies.
if [ -n "$installed" ]; then
  deps=""
  while IFS=$'\t' read -r what d cmd _; do
    [ "$what" = run ] || continue
    bash "$heavy" --priority "cd '$wt/$d' && $cmd > /dev/null" || { need=1; deps="$deps $d-failed"; }
    deps="$deps $d"
  done <<< "$("$PROFILE_PY" "$scripts/profile.py" due "$wt" install "$installed" --detect | tr -d '\r')"
  echo "DEPS ${deps:+reinstalled:}${deps:-unchanged}"
  installed_rev=$installed
fi

# The profile's after-merge steps (prebuild and code generation; detected
# when there is no profile), committed when they change tracked files. A step
# with when_changed runs only when those paths or a lockfile changed since
# the install (or the base).
while IFS=$'\t' read -r what d cmd why; do
  [ -n "$cmd" ] || continue
  if [ "$what" != run ]; then
    echo "AFTER_MERGE $d: $cmd: skipped ($why)"
  elif (cd "$wt/$d" && bash -c "$cmd") > /dev/null 2>&1; then
    if [ -n "$(git status --porcelain)" ]; then
      git add -A && git commit -qm "fix(merge): $cmd"
      echo "AFTER_MERGE $d: $cmd: changed files, committed"
    else
      echo "AFTER_MERGE $d: $cmd: ok"
    fi
  else
    need=1
    echo "AFTER_MERGE $d: $cmd: FAILED"
  fi
done <<< "$("$PROFILE_PY" "$scripts/profile.py" due "$wt" after_merge "${installed_rev:-$base}" --detect | tr -d '\r')"

exit $((need ? 4 : 0))
