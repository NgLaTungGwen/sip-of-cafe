#!/usr/bin/env bash
# usage: repo-state.sh <dir>
#
# Prints what a stray test write would change in the repository that holds
# <dir>: its local config, hooks, info/exclude, worktrees and local branches.
# self-test.sh prints it before and after the tests and fails if it differs.
# A test run inside `git rebase --exec` once wrote fixture config into the
# developer's own repository and nothing noticed.
#
# From a linked worktree it reads the main repository, where config, hooks
# and branches live. Outside git it prints nothing.
set -u
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_COMMON_DIR
dir=${1:?usage: repo-state.sh <dir>}
common=$(git -C "$dir" rev-parse --git-common-dir 2>/dev/null) || exit 0
common=$(cd "$dir" && cd "$common" && pwd -P) || exit 0
g=(git --git-dir="$common")
echo "repository: $common"
echo "== config"
"${g[@]}" config --local --list
echo "== hooks"
for f in "$common"/hooks/*; do
  [ -e "$f" ] && case $f in *.sample) ;; *) basename "$f" ;; esac
done
echo "== info/exclude"
cat "$common/info/exclude" 2>/dev/null
echo "== worktrees"
# Without the HEAD lines: a commit made meanwhile in another worktree is the
# developer's work, not a test's.
"${g[@]}" worktree list --porcelain | grep -v '^HEAD '
echo "== branches"
"${g[@]}" for-each-ref --format='%(refname:short)' refs/heads
