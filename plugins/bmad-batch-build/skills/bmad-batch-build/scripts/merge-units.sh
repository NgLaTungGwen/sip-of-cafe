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
#   MIGRATIONS  ok, or the numbers that collide (the agent renumbers them)
#   CONTRACTS   unchanged, or synced (it ran sync-contracts.mjs and committed)
#   DEPS        unchanged, or reinstalled (a lockfile differs from --installed,
#               the revision the worktree's node_modules was installed from)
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
# The branch units start from: the project profile's base, else main.
base=$(base_ref "$wt")
has_profile=0
profile_get "$wt" base > /dev/null && has_profile=1

template='merge: {title}'
if [ "$has_profile" = 1 ] && t=$(profile_get "$wt" merge_message) && [ -n "$t" ]; then template=$t; fi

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

# Migration numbers: the numeric prefixes of every migration on HEAD must be
# unique, so a unit's new file must not reuse a number from the base or
# from another unit.
mig=compose/db/migrations
if [ -d "$mig" ]; then
  dups=$(ls "$mig" | sed -nE 's/^([0-9]+).*/\1/p' | sort | uniq -d)
  if [ -z "$dups" ]; then
    echo "MIGRATIONS ok"
  else
    need=1
    for n in $dups; do
      echo "MIGRATIONS collide on $n: $(ls "$mig" | grep -E "^$n([^0-9]|$)" | tr '\n' ' ')"
      echo "  added since $base: $(git diff --name-only --diff-filter=A "$base" -- "$mig" | grep -E "/$n([^0-9]|$)" | tr '\n' ' ')"
    done
  fi
fi

# Contracts: regenerate the apps/ copy whenever the source changed.
if git diff --quiet "$base" -- packages/contracts/src; then
  echo "CONTRACTS unchanged"
else
  if node apps/scripts/sync-contracts.mjs > /dev/null 2>&1; then
    if [ -n "$(git status --porcelain -- apps/src/contracts)" ]; then
      git add apps/src/contracts && git commit -qm "fix(merge): sync generated contracts"
      echo "CONTRACTS synced and committed"
    else
      echo "CONTRACTS in sync"
    fi
  else
    need=1
    echo "CONTRACTS sync failed: node apps/scripts/sync-contracts.mjs"
  fi
fi

# Dependencies with a project profile: rerun each install step the merges
# made due (profile.py due: its folder's lockfile or manifest changed, or for
# a step with when_changed, those paths or a lockfile). First, so the
# after-merge steps below build on the merged dependencies.
if [ -n "$installed" ] && [ "$has_profile" = 1 ]; then
  deps=""
  while IFS=$'\t' read -r what d cmd _; do
    [ "$what" = run ] || continue
    bash "$heavy" --priority "cd '$wt/$d' && $cmd > /dev/null" || { need=1; deps="$deps $d-failed"; }
    deps="$deps $d"
  done <<< "$("$PROFILE_PY" "$scripts/profile.py" due "$wt" install "$installed" | tr -d '\r')"
  echo "DEPS ${deps:+reinstalled:}${deps:-unchanged}"
  installed_rev=$installed
  installed=""
fi

# The project profile's after-merge steps (prebuild and code generation),
# committed when they change tracked files. A step with when_changed runs only
# when those paths or a lockfile changed since the install (or the base).
if [ "$has_profile" = 1 ]; then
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
  done <<< "$("$PROFILE_PY" "$scripts/profile.py" due "$wt" after_merge "${installed_rev:-$base}" | tr -d '\r')"
fi

# Dependencies: reinstall only what a merged lockfile changed.
if [ -n "$installed" ]; then
  deps=""
  if ! git diff --quiet "$installed" -- package-lock.json; then
    bash "$heavy" --priority "npm ci --no-audit --no-fund --loglevel=error > /dev/null" || { need=1; deps="$deps npm-ci-failed"; }
    deps="$deps npm"
  fi
  if [ -d packages/contracts ] && { ! git diff --quiet "$installed" -- packages/contracts || [[ $deps == *npm* ]]; }; then
    bash "$heavy" --priority "npm --workspace @hive/contracts run build > /dev/null" || { need=1; deps="$deps contracts-build-failed"; }
    deps="$deps contracts-build"
  fi
  if [ -f apps/bun.lock ] && ! git diff --quiet "$installed" -- apps/bun.lock; then
    bash "$heavy" --priority "cd apps && bun install --frozen-lockfile > /dev/null" || { need=1; deps="$deps bun-failed"; }
    deps="$deps bun"
  fi
  # Packages without a root lockfile (lib-packages.sh): each folder whose
  # lockfile changed and that was installed.
  . "$(dirname "${BASH_SOURCE[0]}")/lib-packages.sh"
  for d in $(package_dirs .); do
    [ -d "$d/node_modules" ] || continue
    git diff --quiet "$installed" -- "$d/package-lock.json" "$d/bun.lock" "$d/bun.lockb" "$d/pnpm-lock.yaml" "$d/yarn.lock" && continue
    bash "$heavy" --priority "cd '$d' && $(install_cmd "$(pm_of "$d")") > /dev/null" || { need=1; deps="$deps $d-failed"; }
    deps="$deps $d"
  done
  echo "DEPS ${deps:+reinstalled:}${deps:-unchanged}"
fi

exit $((need ? 4 : 0))
