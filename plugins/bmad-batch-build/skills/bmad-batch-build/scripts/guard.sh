#!/usr/bin/env bash
# PreToolUse launcher for guard.py (hooks/hooks.json runs this, not Python).
#
# A hook only blocks a tool call by saying "deny" (or exiting 2). Until 0.21.7
# the hook ran `python` directly, and on a machine with only python3 (macOS,
# many Linux installs) that failed with "command not found", which Claude Code
# treats as a non-blocking error: every rule of the guard was silently off.
#
# This tries python3, python and py, and uses the first that runs guard.py
# (Python 2, or the Windows Store stub of python3, fails and the next is
# tried). guard.py always exits 0, with its deny on stdout or nothing.
#
# When no Python runs it, nothing can be checked: a call by one of the run's
# agents, or by a subagent inside a prepared batch worktree, is denied (fail
# closed), and so is an Agent call that names a batch worktree without a run
# agent type or a model (guard.py's check_agent, which also covers the user's
# own session). Any other call goes through.
input=$(cat)
# Split on / after turning \ into it: CLAUDE_PLUGIN_ROOT can arrive as a
# Windows path, and dirname doesn't split on backslashes.
here=${BASH_SOURCE[0]//\\//}
case $here in */*) here=${here%/*} ;; *) here=. ;; esac

for py in python3 python py; do
  command -v "$py" >/dev/null 2>&1 || continue
  if out=$(printf '%s' "$input" | "$py" "$here/guard.py" 2>/dev/null); then
    [ -n "$out" ] && printf '%s\n' "$out"
    exit 0
  fi
done

deny() {
  printf '{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": "bmad-batch-build guard: %s. Stop and report it as a blocking condition for the user."}}\n' "$1"
  exit 0
}
why="no Python 3 could run the guard (tried python3, python, py), so it cannot check this call; install Python 3.9 or later"

agents='bmad-batch-worker|bmad-batch-planner|bmad-batch-synthesis|haiku-implementer|bmad-batch-enhancer|bmad-batch-scenario-writer'
re_agent="\"agent_type\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9_.-]+:)?($agents)\""
[[ $input =~ $re_agent ]] && deny "$why"

# An Agent call for a batch worktree that would inherit the session's model.
re_tool='"tool_name"[[:space:]]*:[[:space:]]*"(Agent|Task)"'
re_typed="\"subagent_type\"[[:space:]]*:[[:space:]]*\"([A-Za-z0-9_.-]+:)?($agents)\""
if [[ $input =~ $re_tool ]] && [[ ${input//\\\\//} == */.claude/worktrees/* ]] && \
   ! [[ $input =~ $re_typed ]] && ! [[ $input =~ \"model\"[[:space:]]*:[[:space:]]*\"[^\"] ]]; then
  deny "$why"
fi

# Any other subagent working in a prepared batch worktree (a worker's
# reviewers), and a general-purpose subagent in a repository whose run is in
# fallback mode (guard.py's FALLBACK marker; its age is not checked here).
re_id='"agent_id"[[:space:]]*:[[:space:]]*"[^"]'
re_cwd='"cwd"[[:space:]]*:[[:space:]]*"([^"]*)"'
re_gp='"agent_type"[[:space:]]*:[[:space:]]*"general-purpose"'
if [[ $input =~ $re_id ]] && [[ $input =~ $re_cwd ]]; then
  cwd=${BASH_REMATCH[1]//\\\\//}
  if [[ $cwd/ =~ ^(.*/\.claude/worktrees/[^/]+)/ ]] && [ -f "${BASH_REMATCH[1]}/_bmad/custom/bmad-build-auto.toml" ]; then
    deny "$why"
  fi
  if [[ $input =~ $re_gp ]]; then
    top=${cwd%%/.claude/worktrees/*}
    common=$(git -C "$cwd" rev-parse --path-format=absolute --git-common-dir 2>/dev/null) && \
      [[ $common == */.git ]] && top=${common%/.git}
    [ -f "$top/.claude/worktrees/.bmad-fallback" ] && deny "$why"
  fi
fi
exit 0
