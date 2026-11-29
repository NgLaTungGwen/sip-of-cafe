#!/usr/bin/env bash
# The push check inside every batch worktree: a git pre-push hook, a second
# layer under guard.py that also holds for a command the guard cannot see
# (one inside a script, or a session without the plugin's hooks).
#
# usage: push-hook.sh install <worktree> <protected branch>...
#
# install copies this file into <worktree's private git dir>/bmad/hooks/
# under every hook name, writes the protected branches beside it, and points
# that worktree alone at the folder (core.hooksPath in its config.worktree,
# which needs extensions.worktreeConfig in the repository; install turns it
# on). The main checkout and other worktrees keep their hooks.
#
# Run as pre-push, it refuses, for every ref pushed: deleting a remote ref, a
# push to a protected branch (the ones given at install, and release/*), and
# a push that is not a fast-forward (a force push), and then runs the
# project's own pre-push hook with the same input. Run under any other hook
# name it only runs the project's hook of that name. The project's hooks
# folder is read at every call (its core.hooksPath from any scope but this
# worktree's, else the shared .git/hooks), so hooks a later install sets up,
# such as husky's, run too. --no-verify skips every hook, which is why the
# guard blocks it.
set -uo pipefail

self=$(basename "$0")

# The hook names git runs on a client. reference-transaction and
# post-index-change are left out: they fire on every ref or index update,
# and a project that uses them gets them anyway (install adds any name its
# hooks folder has).
HOOKS="applypatch-msg pre-applypatch post-applypatch pre-commit pre-merge-commit prepare-commit-msg commit-msg post-commit pre-rebase post-checkout post-merge pre-push pre-auto-gc post-rewrite sendemail-validate"

# project_hooks: the folder the project's own hooks are in.
project_hooks() {
  local d
  d=$(git config --show-scope --get-all core.hooksPath 2>/dev/null | awk -F'\t' '$1 != "worktree" {v = $2} END {print v}')
  case $d in
    '') d="$(git rev-parse --path-format=absolute --git-common-dir)/hooks" ;;
    '~/'*) d="$HOME/${d#'~/'}" ;;
  esac
  printf '%s\n' "$d"
}

if [ "$self" = push-hook.sh ]; then
  [ "${1:-}" = install ] && [ $# -ge 2 ] || { echo "usage: push-hook.sh install <worktree> <protected branch>..." >&2; exit 2; }
  wt=$2; shift 2
  hooks="$(git -C "$wt" rev-parse --absolute-git-dir)/bmad/hooks"
  mkdir -p "$hooks" || exit 1
  names=$HOOKS
  existing=$(cd "$wt" && project_hooks)
  for f in "$existing"/*; do
    [ -f "$f" ] && [ -x "$f" ] && case $f in *.sample) ;; *) names="$names $(basename "$f")" ;; esac
  done
  for n in $names; do
    cp "${BASH_SOURCE[0]}" "$hooks/$n" && chmod +x "$hooks/$n" || exit 1
  done
  printf '%s\n' "$@" > "$hooks/protected"
  if [ "$(git -C "$wt" config --bool extensions.worktreeConfig)" != true ]; then
    git -C "$wt" config extensions.worktreeConfig true || exit 1
    echo "push hook: turned on extensions.worktreeConfig in the repository (per-worktree settings)" >&2
  fi
  git -C "$wt" config --worktree core.hooksPath "$hooks" || exit 1
  echo "push hook: $wt refuses force pushes and pushes to $(echo "$@" | tr ' ' ','),release/*" >&2
  exit 0
fi

# The project's own hook of the name this copy runs under; none when the
# project's folder is this one, which would call itself forever.
own=$(project_hooks)/$self
[ "$(dirname "$own")" -ef "$(dirname "$0")" ] && own=""

if [ "$self" != pre-push ]; then
  [ -x "$own" ] || exit 0
  exec "$own" "$@"
fi

refuse() {
  echo "push hook: refused: $1. This is a bmad-batch-build worktree: push the run's own branch with a fast-forward and open a PR." >&2
  exit 1
}
input=$(cat)
here=$(dirname "$0")
while read -r lref lsha rref rsha; do
  [ -n "${rref:-}" ] || continue
  [[ $lsha =~ ^0+$ ]] && refuse "deleting $rref"
  b=${rref#refs/heads/}
  if [ "$b" != "$rref" ]; then
    case $b in release/*) refuse "pushing to the protected branch $b" ;; esac
    grep -qxF -- "$b" "$here/protected" 2>/dev/null && refuse "pushing to the protected branch $b"
  fi
  if ! [[ $rsha =~ ^0+$ ]] && ! git merge-base --is-ancestor "$rsha" "$lsha" 2>/dev/null; then
    refuse "$rref is not a fast-forward of the remote (a force push)"
  fi
done <<< "$input"

# A here-string, not a pipe: a hook that exits without reading its input
# would fail the push with SIGPIPE.
[ -x "$own" ] || exit 0
if [ -n "$input" ]; then "$own" "$@" <<< "$input"; else "$own" "$@" < /dev/null; fi
