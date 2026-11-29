#!/usr/bin/env bash
# Step 0 of every run: resolve what this machine and project need, fix what can
# be fixed without the user, and report the rest. The run starts unless a line
# says BLOCKED.
#
# usage: setup.sh <main-root>
#
# Prints one line per item, then SETUP ok|blocked:
#   PYTHON <command>          the Python 3 to type for <skill>/scripts/*.py
#   UV ok|installed           uv, which workers need; installed when missing
#   BMAD ...                  ensure-bmad.sh: BMAD present or installed
#   AGENTS plugin|project|copied
#                             copied = written to <root>/.claude/agents just now;
#                             this session can't see them until a restart, so
#                             the run uses general-purpose agents instead, with
#                             reduced limits (fallback mode, SKILL.md)
#   GUARD ok|off|BLOCKED      the plugin's guard denies a test force push by a
#                             run agent (ok), there is no plugin hook (off: a
#                             copied install), or it can't run (BLOCKED)
#   IGNORE ok|added           .claude/worktrees kept out of git status
#   BASE <branch>             the default branch (when there is no profile)
#   PROFILE written ...       a legacy install got its first profile (detect,
#                             plus its old database defaults); review it
#   REMOTE ado|github|other|none
#   TICKETS ado|gh|off (<why>)
#                             Azure DevOps tickets with an ADO remote and az;
#                             GitHub issues with a GitHub remote and gh
#   PR az|gh|none (<why>)     the CLI synthesis opens the PR with
#   MACHINE <os>: ...         what heavy.sh can measure here (heavy.sh --machine);
#                             "pressure none" means stalls are not checked
#   FORK off|on (<fix>)       Claude Code's fork mode (CLAUDE_CODE_FORK_SUBAGENT,
#                             on unless it is 0) starts subagents in the
#                             background, so workers and synthesis must wait
#                             on bg.sh instead of their Agent calls; a warning,
#                             never a block
# A BLOCKED line says what the user must install; nothing else stops a run.
set -uo pipefail

root="${1:?usage: setup.sh <main-root>}"
root=${root//\\//}
skill="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
blocked=0

# Python: macOS and many Linux machines have only python3.
py=""
for c in python3 python py; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    py=$c; break
  fi
done
if [ -n "$py" ]; then echo "PYTHON $py"; else echo "PYTHON BLOCKED: install Python 3.9 or later"; blocked=1; fi

# uv: workers render bmad-build-auto with `uv run`, which also fetches the
# Python 3.11 that BMAD's scripts declare. Installed from PyPI when missing,
# else with Astral's installer; then made reachable on PATH without touching
# shell profiles, by copying it into a user folder that is already on PATH.
if command -v uv >/dev/null 2>&1; then
  echo "UV ok"
elif [ -n "$py" ]; then
  "$py" -m pip install --user --quiet --disable-pip-version-check uv >/dev/null 2>&1 || true
  sdir=$("$py" -c 'import sysconfig
try:
    s = sysconfig.get_preferred_scheme("user")
except AttributeError:
    import os; s = os.name + "_user"
print(sysconfig.get_path("scripts", s))' 2>/dev/null | tr -d '\r')
  if [ -n "$sdir" ] && [ ! -e "$sdir/uv" ] && [ ! -e "$sdir/uv.exe" ]; then
    # PyPI refused (an externally managed Python): Astral's own installer.
    case "$(uname -s)" in
      MINGW*|MSYS*|CYGWIN*) powershell.exe -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex" >/dev/null 2>&1 ;;
      *) curl -LsSf https://astral.sh/uv/install.sh 2>/dev/null | env UV_NO_MODIFY_PATH=1 sh >/dev/null 2>&1 ;;
    esac
    sdir="$HOME/.local/bin"
  fi
  if ! command -v uv >/dev/null 2>&1; then
    sdir=$(cygpath -u "$sdir" 2>/dev/null || printf '%s' "$sdir")
    IFS=: read -ra dirs <<< "$PATH"
    for d in "${dirs[@]}"; do
      case $d in "$HOME"/*) ;; *) continue ;; esac
      if [ -d "$d" ] && [ -w "$d" ]; then
        for f in "$sdir"/uv "$sdir"/uv.exe "$sdir"/uvx "$sdir"/uvx.exe; do [ -e "$f" ] && cp "$f" "$d/"; done
        break
      fi
    done
  fi
  hash -r
  if command -v uv >/dev/null 2>&1; then
    echo "UV installed ($(command -v uv))"
  else
    echo "UV BLOCKED: could not install uv; install it from https://docs.astral.sh/uv/ and run the skill again"
    blocked=1
  fi
fi

if ! git -C "$root" rev-parse --git-dir >/dev/null 2>&1; then
  echo "GIT BLOCKED: $root is not a git repository"
  echo "SETUP blocked"
  exit 1
fi

# BMAD and the agents. ensure-bmad.sh installs BMAD with npx, so it needs Node.
agents_before=0
[ -f "$root/.claude/agents/bmad-batch-worker.md" ] && agents_before=1
if [ ! -f "$root/_bmad/scripts/render_skill.py" ] && ! command -v npx >/dev/null 2>&1; then
  echo "BMAD BLOCKED: BMAD is not installed here and installing it needs Node.js (npx); install Node.js 20 or later"
  blocked=1
else
  out=$(bash "$skill/scripts/ensure-bmad.sh" "$root" 2>&1); rc=$?
  # A project copy of an agent that differs from the shipped one is kept; say so.
  printf '%s\n' "$out" | sed -n -e 's/^bmad: /BMAD /p' -e '/^agents: kept/s/^agents: /AGENTS note: /p'
  if [ $rc -ne 0 ]; then
    echo "BMAD BLOCKED: the install failed; its last lines:"
    printf '%s\n' "$out" | tail -5 | sed 's/^/  /'
    blocked=1
  fi
fi
if [ -f "$skill/../../agents/bmad-batch-worker.md" ] && [ -f "$skill/../../.claude-plugin/plugin.json" ]; then
  echo "AGENTS plugin"
elif [ "$agents_before" = 1 ]; then
  echo "AGENTS project"
else
  echo "AGENTS copied (loaded at the next session start; this run uses general-purpose agents, with no turn limit, no 1-hour cache and no tool limits)"
fi

# The guard (hooks/hooks.json -> guard.sh -> guard.py) blocks only by saying
# deny: one that can't run lets every call through. So it must deny a force
# push by a run agent before the run starts.
if [ -f "$skill/../../hooks/hooks.json" ]; then
  event=$(printf '{"tool_name": "Bash", "tool_input": {"command": "git push --force origin HEAD"}, "cwd": "%s", "agent_type": "bmad-batch-worker", "agent_id": "setup-check"}' "${root//\"/}")
  if printf '%s' "$event" | bash "$skill/scripts/guard.sh" 2>/dev/null | grep -q 'force pushes'; then
    echo "GUARD ok"
  else
    echo "GUARD BLOCKED: the guard did not deny a test force push, so it would let destructive commands through; see what it prints: echo '$event' | bash \"$skill/scripts/guard.sh\""
    blocked=1
  fi
else
  echo "GUARD off (copied install: no plugin hook, so nothing blocks destructive commands; install the plugin to get the guard)"
fi

# Worktrees live under .claude/worktrees; keep them out of git status even
# when the project's .gitignore doesn't mention them (local only, not committed).
if git -C "$root" check-ignore -q .claude/worktrees/x 2>/dev/null; then
  echo "IGNORE ok"
else
  ex="$(git -C "$root" rev-parse --git-path info/exclude)"
  case $ex in /*|?:*) ;; *) ex="$root/$ex" ;; esac
  mkdir -p "$(dirname "$ex")" && printf '\n# bmad-batch-build worktrees\n.claude/worktrees/\n' >> "$ex"
  echo "IGNORE added .claude/worktrees/ to .git/info/exclude"
fi

# The default branch, for projects without a profile.
base=$(git -C "$root" symbolic-ref --quiet --short refs/remotes/origin/HEAD 2>/dev/null | sed 's#^origin/##')
if [ -z "$base" ]; then
  for b in main master; do
    if git -C "$root" rev-parse --verify --quiet "refs/remotes/origin/$b" >/dev/null || \
       git -C "$root" rev-parse --verify --quiet "refs/heads/$b" >/dev/null; then base=$b; break; fi
  done
fi
# Neither: the branch the main checkout is on (a repo whose trunk has another name).
[ -n "$base" ] || base=$(git -C "$root" symbolic-ref --quiet --short HEAD 2>/dev/null)
echo "BASE ${base:-main}"

# A legacy install (installs.json lists the root with "legacy": true) ran
# without a profile, on commands one project's layout had hard-coded in the
# scripts. Those are gone, so it gets the profile detect drafts, plus the
# database defaults it ran with (lib-db.sh's no-profile mode), written once;
# it shows in the approval table like any first run's. Never fails the run.
if [ -n "$py" ] && [ ! -f "$root/.claude/bmad-batch-project.json" ] && "$py" -c '
import json, os, sys
store = os.environ.get("BMAD_RUNS_DIR") or os.path.expanduser("~/.claude/bmad-batch-runs")
path = os.path.join(store, "install", "installs.json")
try:
    targets = json.load(open(path, encoding="utf-8")).get("targets") or []
except (OSError, ValueError, AttributeError):
    targets = []
same = lambda p: os.path.normcase(os.path.realpath(p))
sys.exit(0 if any(isinstance(t, dict) and t.get("legacy") and same(str(t.get("root", ""))) == same(sys.argv[1])
                  for t in targets) else 1)' "$root" 2>/dev/null; then
  . "$skill/scripts/lib-profile.sh"
  . "$skill/scripts/lib-db.sh"
  dbmode=$(db_mode "$root")
  if "$py" "$skill/scripts/profile.py" detect "$root" --write > /dev/null 2>&1; then
    if [ "$dbmode" = hive ]; then
      for k in host port test_suffix template_sql clone_sql; do
        v=$(db_conf "$root" hive "$k") && [ -n "$v" ] && "$py" "$skill/scripts/profile.py" set "$root" "database.$k" "$v" > /dev/null 2>&1
      done
      grep -q '"db:migrate"' "$root/package.json" 2>/dev/null &&
        "$py" "$skill/scripts/profile.py" set "$root" database.migrate '{"dir": ".", "cmd": "npm run db:migrate"}' > /dev/null 2>&1
    fi
    echo "PROFILE written for this legacy install (detected commands$([ "$dbmode" = hive ] && echo ", plus its old database defaults")): show it in the approval table and confirm it"
  else
    echo "PROFILE not written for this legacy install (profile.py detect failed): the scripts use the detected commands"
  fi
fi

# Where tickets and the PR go.
url=$(git -C "$root" remote get-url origin 2>/dev/null || true)
case $url in
  *dev.azure.com*|*visualstudio.com*) remote=ado ;;
  *github.com*) remote=github ;;
  "") remote=none ;;
  *) remote=other ;;
esac
echo "REMOTE $remote"
az_ok=0
if command -v az >/dev/null 2>&1 || command -v az.cmd >/dev/null 2>&1; then
  # `az account show` reads the cached profile and still passes after the
  # sign-in has lapsed; a token for Azure DevOps fails then, as az boards will.
  az account get-access-token --resource 499b84ac-1321-427f-aa17-267ca6975798 \
    --query accessToken -o tsv --only-show-errors >/dev/null 2>&1 && az_ok=1
fi
if [ "$remote" = ado ] && [ "$az_ok" = 1 ]; then
  echo "TICKETS ado"
  echo "PR az"
elif [ "$remote" = ado ]; then
  echo "TICKETS off (Azure DevOps remote, but the az CLI is missing or not signed in: az login)"
  echo "PR none (push the branch and open the PR in the browser)"
elif [ "$remote" = github ] && command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
  echo "TICKETS gh"
  echo "PR gh"
elif [ "$remote" = github ]; then
  echo "TICKETS off (GitHub remote, but the gh CLI is missing or not signed in: gh auth login)"
  echo "PR none (push the branch and open the PR in the browser)"
else
  echo "TICKETS off ($remote remote)"
  if [ "$remote" = none ]; then
    echo "PR none (no origin remote: the run ends with a local branch)"
  else
    echo "PR none (push the branch and open the PR in the browser)"
  fi
fi

bash "$skill/scripts/heavy.sh" --machine

# Fork mode is on by default and starts every subagent in the background, so
# an agent that ends its turn to wait is handed back half done. Not
# CLAUDE_CODE_DISABLE_BACKGROUND_TASKS: that also turns off the background
# Bash calls bg.sh runs on.
if [ "${CLAUDE_CODE_FORK_SUBAGENT:-}" = 0 ]; then
  echo "FORK off"
else
  echo "FORK on (CLAUDE_CODE_FORK_SUBAGENT is ${CLAUDE_CODE_FORK_SUBAGENT:-unset}): subagents start in the background;" \
    "set \"env\": {\"CLAUDE_CODE_FORK_SUBAGENT\": \"0\"} in ~/.claude/settings.json and restart Claude Code for fewer hand-backs"
fi

if [ "$blocked" = 1 ]; then echo "SETUP blocked"; exit 1; fi
echo "SETUP ok"
