#!/usr/bin/env bash
# Install a worktree's dependencies through the machine-wide queue.
#
# usage: install-deps.sh <worktree> [--apps]
#
# Runs the project profile's install steps, in order: each package folder's
# dependency install, then the prebuild steps (a shared package's build, code
# generation) that detect put after them. A project without a profile runs
# the steps detect would draft for it (profile_eff), so no project's layout
# is written in here. --apps is accepted for older prompts and ignored: the
# profile installs every package folder. Each step is retried once, because
# parallel installs hit EBUSY on Windows. Workers start it through
# `bg.sh run <wt> install ...` right after checkout, so the install runs
# while the worker plans instead of before.
set -uo pipefail

wt=${1:?usage: install-deps.sh <worktree> [--apps]}
heavy="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/heavy.sh"

step() {
  bash "$heavy" "$1" && return 0
  echo "install-deps: retrying: $1" >&2
  bash "$heavy" "$1"
}

. "$(dirname "${BASH_SOURCE[0]}")/lib-profile.sh"

[ -n "$PROFILE_PY" ] || { echo "install-deps: no Python 3 to read the project profile with; install one (setup.sh says how)" >&2; exit 1; }
installs=$(profile_eff "$wt" install) || installs=""
[ -n "$installs" ] || { echo "install-deps: the project profile lists no install step for $wt; nothing to install"; exit 0; }
while IFS=$'\t' read -r d cmd; do
  [ -n "$cmd" ] || continue
  step "cd '$wt/$d' && $cmd" || exit 1
done <<< "$installs"
echo "install-deps: done (profile)"
