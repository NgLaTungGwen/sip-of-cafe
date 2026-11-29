#!/usr/bin/env bash
# usage: ship-enhancement.sh <enhance branch>
#        ship-enhancement.sh --rollback [<version>]
#
# Publishes a fix the enhancer drafted, once the user has said "ship it".
# Several sessions share the source clone (~/.claude/bmad-batch-runs/src/
# sip-of-cafe), so this never switches its branch: it takes a lock, builds the
# release in a temporary worktree on top of origin/main, squashes the draft in
# (its own version bump, if any, gives way to origin/main's), sets the next
# patch version, runs the self-test against every installed project, pushes
# main, installs it (install-skill.py: with the plugin installed at user scope
# it updates the plugin; otherwise it copies into every project in
# install/installs.json), and notes it in enhance-log.md. Stops before the push on any failure.
#
# --rollback undoes a bad release without rewriting history: the same steps,
# but instead of a draft it restores the whole plugin folder as it was at an
# earlier release (releases.py target: the one before the current release, or
# <version>), released as a new, higher version.
#
# Every ship and rollback is also logged, machine-readably, in
# releases.jsonl (releases.py record: version, commit, date and what each
# installed place runs now).
set -uo pipefail
# Bash reads a script while it runs it, and the fast-forward of the source
# clone at the end can rewrite this very file, so the script is one block,
# parsed whole before it starts.
{
usage="usage: ship-enhancement.sh <enhance branch> | --rollback [<version>]"
branch=${1:?$usage} restore=""
if [ "$branch" = --rollback ]; then
  restore=${2:-latest}
  [ $# -le 2 ] && [[ $restore == latest || $restore =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "$usage"; exit 1; }
fi
store="${BMAD_RUNS_DIR:-$HOME/.claude/bmad-batch-runs}"
src="$store/src/sip-of-cafe"
rel="plugins/bmad-batch-build"
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
# The first Python 3 that runs (python3 can be the Windows Store stub, python
# can be Python 2).
py=""
for c in python3 python py; do
  command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(sys.version_info[0] < 3)' 2>/dev/null && { py=$c; break; }
done
[ -n "$py" ] || { echo "ship: no Python 3 found (tried python3, python, py)"; exit 1; }

git -C "$src" rev-parse --git-dir >/dev/null 2>&1 || { echo "ship: no source clone at $src"; exit 1; }
[ -n "$restore" ] || git -C "$src" rev-parse --verify -q "$branch" >/dev/null || { echo "ship: no branch $branch"; exit 1; }

# One ship at a time; a lock older than an hour belongs to a dead ship.
lock="$store/ship.lock"
if ! mkdir "$lock" 2>/dev/null; then
  if [ -n "$(find "$lock" -maxdepth 0 -mmin +60 2>/dev/null)" ]; then rmdir "$lock"; mkdir "$lock"
  else echo "ship: another ship is running ($lock); try again in a few minutes"; exit 1; fi
fi
wt="$store/src/wt-ship-$$"
cleanup() { cd "$store"; git -C "$src" worktree remove --force "$wt" 2>/dev/null; rmdir "$lock" 2>/dev/null; }
trap cleanup EXIT

git -C "$src" fetch -q origin || { echo "ship: fetch failed"; exit 1; }
git -C "$src" worktree add -q --detach "$wt" origin/main || { echo "ship: could not create the release worktree"; exit 1; }
cd "$wt" || exit 1

if [ -n "$restore" ]; then
  # The plugin folder as the earlier release left it: files added since are
  # deleted, so it is that release's content exactly, apart from the version.
  want=()
  [ "$restore" = latest ] || want=("$restore")
  if ! found=$("$py" "$here/releases.py" target "$wt" "$rel" ${want[@]+"${want[@]}"} | tr -d '\r'); then
    echo "ship: ${found:-releases.py failed}; nothing pushed"; exit 1
  fi
  read -r restore commit <<< "$found"
  git rm -r -q -- "$rel" && git checkout -q "$commit" -- "$rel" || { echo "ship: could not restore $restore; nothing pushed"; exit 1; }
  msg="revert(bmad-batch-build): roll back to $restore

Restores $restore.

The plugin folder as release $restore ($(git rev-parse --short "$commit")) left it."
else
  # The draft's changes as one commit on the latest main. Its version files are
  # taken from main: the version is set below, so two drafts never collide on it.
  msg=$(git log --format='%B' "origin/main..$branch")
  [ -n "$msg" ] || { echo "ship: $branch has nothing that is not already on main"; exit 1; }
  if ! git merge -q --squash "$branch" 2>/dev/null; then
    git checkout -q --ours -- "$rel/.claude-plugin/plugin.json" "$rel/skills/bmad-batch-build/VERSION" 2>/dev/null
    git add -- "$rel/.claude-plugin/plugin.json" "$rel/skills/bmad-batch-build/VERSION" 2>/dev/null
    if [ -n "$(git diff --name-only --diff-filter=U)" ]; then
      echo "ship: $branch conflicts with main in: $(git diff --name-only --diff-filter=U | tr '\n' ' ')"
      echo "ship: ask the enhancer to redo it on the current main; nothing pushed"
      exit 1
    fi
  fi
fi
git checkout -q origin/main -- "$rel/.claude-plugin/plugin.json" "$rel/skills/bmad-batch-build/VERSION"
# The higher of the two files' versions, so a drifted VERSION never sets the
# release below the version already published.
old=$("$py" -c "import json,sys
a = open(sys.argv[1]).read().split()[0]
b = json.load(open(sys.argv[2]))['version']
print(max(a, b, key=lambda v: tuple(int(x) for x in v.split('.'))))" \
  "$rel/skills/bmad-batch-build/VERSION" "$rel/.claude-plugin/plugin.json" | tr -d '\r')
[ -n "$old" ] || { echo "ship: could not read the current version; nothing pushed"; exit 1; }
new="${old%.*}.$(( ${old##*.} + 1 ))"
printf '%s %s\n' "$new" "$(date +%F)" > "$rel/skills/bmad-batch-build/VERSION"
# plugin.json gets the new version whatever it held: until 0.21.6 the two files
# drifted apart (VERSION 0.17.3, plugin.json 0.21.5) and an exact-match sed
# then left plugin.json behind.
"$py" - "$rel/.claude-plugin/plugin.json" "$new" <<'PY' || { echo "ship: could not set the version in plugin.json; nothing pushed"; exit 1; }
import json, sys
path, new = sys.argv[1], sys.argv[2]
data = json.load(open(path, encoding="utf-8"))
data["version"] = new
with open(path, "w", encoding="utf-8", newline="\n") as fh:
    fh.write(json.dumps(data, indent=2) + "\n")
PY

roots=()
if [ -f "$store/install/installs.json" ]; then
  # Python on Windows ends lines with \r\n, and a root ending in \r is a path
  # that doesn't exist, so the carriage returns go before bash reads the lines.
  while IFS= read -r r; do roots+=("$r"); done < <("$py" -c "import json,sys; [print(t['root']) for t in json.load(open(sys.argv[1]))['targets']]" "$store/install/installs.json" | tr -d '\r')
fi
bash "$wt/$rel/skills/bmad-batch-build/scripts/self-test.sh" "${roots[@]}" || { echo "ship: self-test failed; nothing pushed"; exit 1; }

git add -A && git commit -q -F - <<EOF || { echo "ship: commit failed"; exit 1; }
$msg

Released as $new.
EOF
git push -q origin HEAD:main || { echo "ship: push failed (main moved?); run it again"; exit 1; }
echo "ship: pushed $(git log --oneline -1) as $new"
[ -n "$restore" ] || git -C "$src" branch -q -D "$branch"

"$py" "$wt/$rel/skills/bmad-batch-build/scripts/install-skill.py"
code=$?
# Logged with this script's own releases.py: a rollback may restore a release
# that has none.
if [ -n "$restore" ]; then
  "$py" "$here/releases.py" record "$store" rollback "$new" "$(git rev-parse HEAD)" --restores "$restore" --install-exit "$code"
  printf -- '- rolled back to %s as %s (%s) on %s\n' "$restore" "$(git rev-parse --short HEAD)" "$new" "$(date +%F)" >> "$store/enhance-log.md"
else
  "$py" "$here/releases.py" record "$store" ship "$new" "$(git rev-parse HEAD)" --branch "$branch" --install-exit "$code"
  printf -- '- shipped %s as %s (%s) on %s\n' "$branch" "$(git rev-parse --short HEAD)" "$new" "$(date +%F)" >> "$store/enhance-log.md"
  echo "ship: to undo it: bash \"$src/$rel/skills/bmad-batch-build/scripts/ship-enhancement.sh\" --rollback"
fi

# Last, since it can rewrite this script and the releases.py beside it.
git -C "$src" fetch -q origin
if [ "$(git -C "$src" branch --show-current)" = main ] && [ -z "$(git -C "$src" status --porcelain)" ]; then
  git -C "$src" merge -q --ff-only origin/main 2>/dev/null || true
fi
exit $code
}
