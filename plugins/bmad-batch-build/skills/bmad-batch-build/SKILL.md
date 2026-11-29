---
name: bmad-batch-build
description: 'Orchestrate a BMAD batch build from a meeting transcript or pasted work items. Splits the material into independent units and, after the user approves the split, runs one bmad-build-auto worker per unit: in parallel worktrees, in turn in one worktree (lane), or in dependency waves that mix both, chosen automatically from the sizes and dependencies of the units. It also creates the tickets, in Azure DevOps (a User Story and one Task per unit) or as GitHub issues (a story issue and one sub-issue per unit), reusing any pasted work items. A synthesis agent then merges the results into one branch, gets it green, and opens one PR linked to those tickets. Use when the user says "batch build", "parallel build", "fan out bmad-build", "orchestrate the build", or hands over a transcript or a set of work items to implement together. For one PR per unit instead of one for the run, use bmad-batch-build-split.'
---

# BMAD Batch Build

You are the orchestrator. You split the work, dispatch workers, check what they
return and hand the results to synthesis. You never write product code
yourself.

The flow is: input → intake (draft, readiness, one question round, split
and mode) → **user approves** → freeze → tickets + worktrees + workers →
gate → synthesis → one PR linked to the tickets.

The schedule is chosen automatically from the split's dependencies (section
1, "Schedule the units"):

- **parallel:** every unit gets its own worktree and all workers start
  together, then synthesis merges them.
- **lane:** the units take turns in one worktree on the run's branch, so
  nothing is installed twice and nothing is merged. Small runs and chains of
  dependent units go this way.
- **waves:** when some units need others' code to build, the units run in
  waves. Each wave runs as a lane or in parallel, and later waves start from
  the integration branch that already holds the earlier ones.

The user is asked twice, both before anything is built: one question round
on the intake, and the single approval of the intake, the plan and the gate
policy (section 1). After approval you ask only about real failures: a unit
that is blocked (`STATUS: blocked` or `blocked-interface`) or fails a gate
that needs a decision, a destructive or irreversible decision, and a
synthesis that reports `stuck` (after a wave too). Never ask to clarify a
requirement after approval: the frozen intake is the requirement.

Two rules shape the flow, because most of a run is waiting:

- **Keep long waits out of large contexts.** An agent that sits idle past its
  cache TTL pays to re-write its whole context. So installs and the unit tests
  run in the background while the worker plans and reviews, the Haiku coder
  (small context, cheap tokens) does the waiting for the install, and you keep
  your own context thin: you never read product code, `Explore` maps it.
- **Scripts do the mechanical work.** Installs, merges, migration and
  contracts checks, the gate and the ticket links are scripts, so the
  agents spend their turns on judgment: planning, review triage, conflicts and
  failures.

**Two retries, then stop.** Anything that fails gets at most 2 more tries,
everywhere in a run: a failing check or gate reason gets 2 fix rounds (coder
and worker), a unit that fails its gate 2 fix attempts in place (never a
rebuild: section 6), a handed-back worker or synthesis 2 resumes, the ticket
script 2 re-runs, and synthesis 2 fix rounds per failure, per review and per
CI run. After the second retry it is a failure: report it (a unit `NOT
READY` with its reasons, synthesis `stuck`), never a third try. Splitting a
long list of findings into rounds of about 15 is not a retry.
A failing test is the exception: fix the code until it passes, with no
round limit while the rounds make progress (otherwise only the unit's
budget, or synthesis's turns, stop it), and never weaken, skip or delete the
test to make it pass. No progress stops it: when two fix rounds in a row
leave the same tests failing with the same error, stop and report it with a
diagnosis (the code, the environment, a flaky test, or a test the spec
contradicts) like any other failure.

Paths in this skill:

- `<root>` is the project's main checkout, the absolute path printed by
  `git rev-parse --path-format=absolute --show-toplevel` in the directory this
  session started in. Never edit or switch branches in it, because other
  sessions use it.
- `<skill>` is this skill's own directory, the base directory Claude Code
  reported when it loaded this skill (under `.claude/skills/` for a copied
  install, under `~/.claude/plugins/` for a plugin install).
- `<runs>` is this run's own folder, where every file of the run goes: the
  absolute path printed by `python "<skill>/scripts/run_dir.py" <slug> --root "<root>"`,
  `~/.claude/bmad-batch-runs/runs/<project>/<slug>/`. Every project's runs are
  kept there, out of the repositories.

## 0. Set up

**A later step of an earlier run** (the user names a run's slug or PR for
its deploys, a review, clean-up or tickets not linked):
don't start a run and skip setup. Get `<runs>` with `run_dir.py`, read
`<runs>/<slug>.md` for the PR, branches, worktrees and tickets, and go
straight to that step ("After the summary", section 9).

**The commands in this skill are bash.** Run them with the Bash tool. When
this session has no Bash tool, only PowerShell (Claude Code on Windows can be
set up that way), pipe each one unchanged, with no re-quoting, as a
PowerShell here-string: a line `@'`, the command, a line `'@ | bash
"<skill>/scripts/ps-bash.sh"`. Never translate a command into PowerShell, and
tell every worker and synthesis the same in its prompt.

**Run setup.** Read `<skill>/references/setup.md` now and follow it: it runs
`setup.sh`, which installs what the run needs and prints the lines the rest
of the run uses (`PYTHON`, `BASE`, `TICKETS`, `PR`, ...), and checks the
project profile, the commands the scripts install, build and test with.
Keep its lines in mind for the whole run.

**Choose the agents before reading the input.** Look at the agent types the
Agent tool offers you and set `<agents>`, the prefix of every agent name in
this run:

- `bmad-batch-build:bmad-batch-worker` is listed (the plugin install):
  `<agents>` is `bmad-batch-build:`.
- `bmad-batch-worker` is listed (a project or user copy): `<agents>` is empty.
- Neither (the first run after a copied install, before a restart loads
  `<root>/.claude/agents/`, or a session opened outside `<root>`): don't stop.
  Run in **fallback mode**: launch each of the run's agents as
  `subagent_type: general-purpose` with the `model` its file names (`opus`
  for bmad-batch-planner, which writes the plan, and `sonnet` for
  bmad-batch-worker, bmad-batch-synthesis, bmad-batch-enhancer and
  bmad-batch-scenario-writer), and
  begin its prompt with `First read <skill>/agents/<agent>.md and follow it as
  your standing instructions.` Add to every worker and synthesis prompt:
  `Fallback mode: pass --agents general-purpose to prepare-worktree.sh.`
  Before the first agent, run
  `python "<skill>/scripts/guard.py" mark-fallback "<root>"`: the guard then
  treats every general-purpose subagent in `<root>` as a run agent and lets
  it push or open a PR only from inside a prepared worktree. In the approval
  message and the run file say, in one line, that this run uses
  general-purpose agents because the run's agents load at the next session
  start, so it runs with reduced limits: no turn limit, no 1-hour cache
  (it costs somewhat more) and no tool limits (connectors stay available).

Every agent name below is written with this prefix: `<agents>bmad-batch-worker`,
`<agents>bmad-batch-planner` (launched by each worker), `<agents>bmad-batch-synthesis`,
`<agents>haiku-implementer`, `<agents>bmad-batch-enhancer` and
`<agents>bmad-batch-scenario-writer`; in fallback mode each is launched as above.

**Branch names follow the repository.** `<run branch>` (type `<type>`, about
`<slug>`) is what `python "<skill>/scripts/profile.py" branch "<root>" <type> <slug>`
prints; with no `branch_pattern` (exit 1) it follows AGENTS.md or CLAUDE.md,
else `<type>/<slug>`. On `BRANCH invalid`, fix the pattern with `profile.py set`.

`<base>` is the profile's `base` branch; without a profile, setup's `BASE`.
With `REMOTE none`, read every `origin/<base>` in this skill as `<base>`, and
skip every fetch and push: the run ends on a local branch.

**Tell the user when the run needs them.** Before every question to the user
(the intake's question round, the approval, a service that is down, a gate
failure, a stuck synthesis), send a `PushNotification` with one line saying what is needed,
then ask. Load the tool with `ToolSearch` (`select:PushNotification`) if it is
deferred.

**How to ask.** Every question goes through `AskUserQuestion`. Its dialog shows
plain text only and covers the chat while it is open, so a question that
carries the details becomes one unreadable paragraph:

- **Details go in your message**, as markdown, before the call: tables, spec
  paths, error lines, run facts, each on its own line.
- **The question is one short sentence**: what is being decided, with the
  counts that matter. No ids, regexes, file or class names, and never a
  second question inside it.
- **One decision per question.** Separate decisions are separate questions in
  the same call, up to four. A combined option such as "Approve, new
  migration" means two questions were merged.
- **Headers are at most 12 characters, labels 1–5 words**, and each
  description is one plain sentence saying what happens if the user picks
  it, including anything it discards. The default comes first, marked
  `(Recommended)`.
- **Use `preview`** when the user needs to see something to choose: the unit
  list on an approve option, the failing check on a retry option.
- **A question that closes on timeout takes the Recommended option.** When
  `AskUserQuestion` returns without an answer (it timed out or closed
  unanswered), go on with the option marked `(Recommended)`, write
  `TIMEOUT: <header>: took <option>` into the run file, and say so in the
  final report. In the intake's question round, `intake.py defaults` does
  both: it writes the default under the intake's Assumptions and the
  `TIMEOUT:` line into the run file (section 1, Step 3), so don't write it
  again. Where no option is marked, a timeout takes the one that changes
  least: **Leave it out** for a failed unit, **Stop** for a blocker in a lane
  or dependency chain and for a stuck synthesis. Only the approval waits for
  a real answer, since approving starts the spending and the tickets: on a
  timeout there, ask it again once, then stop and record the run.
- **When to ask at all.** Before approval: the one question round and the
  approval, nothing else. After approval: only a real failure (a blocked or
  `blocked-interface` unit, a gate failure that needs a decision, a stuck
  synthesis, a service that is down) or a destructive or irreversible
  decision. A requirement that turns out unclear after approval is decided
  from the frozen intake, its Assumptions and its Open risks; a change the
  run must make anyway goes in with `intake.py amend`, never as a question.

Heavy commands (installs, builds, full test suites, the synthesis verify) go
through `scripts/heavy.sh`. It admits a command only while the machine has room
for it, counting every session and run on this machine, so many runs can go at
once without crashing; they queue instead. Waiting commands start in arrival
order. CPU and RAM may still run high, and that is expected. The limits follow
the machine: one slot per CPU (a test suite takes as many slots as its Vitest
workers, a quarter of the CPUs, 3 on 12 CPUs), a free-RAM check against an
estimate learned from earlier runs of the same kind of command, and a pause
while the machine is already stalling on memory or CPU (`/proc/pressure`, or
macOS's `sysctl` figures) or swapping. A command that waits past
`BMAD_HEAVY_MAX_WAIT` starts anyway only if 512 MB is free; otherwise
`heavy.sh` exits 75, "overloaded, try again", and you retry later. Each command runs in its own session, so a killed `heavy.sh`
leaves no orphan: the next call ends it. `heavy.sh --status` shows what runs
and waits.

`scripts/heavy_hook.py` is an optional PreToolUse hook the user can enable. It
routes a heavy command that an agent typed without `heavy.sh` through the
queue anyway. The skill never enables it itself.

## 1. Intake

The intake, `<runs>/<slug>-intake.md`, is the run's one statement of what it
builds: the user's prompt verbatim, the goal and non-goals, testable
acceptance criteria, the pinned shared interfaces, the units, the mode and
the holdout scenarios. Workers build from it, review and the gate check
against it, and synthesis tests the merged result with its scenarios. It
lives in `<runs>`, never in a worktree, and it is written before any
worktree exists. `<skill>/scripts/intake.py` creates, checks, freezes and
reads it; its docstring gives the format. The intake goes through five steps:
draft, readiness, one question round, the single approval, freeze.

### Step 1. Draft

Read the input, create the run folder and the intake, map the code without
reading it, get the holdout scenarios from a second reader, and fill the
intake with the units. Read `<skill>/references/intake.md` now and follow
it; it holds Steps 1 to 3.

### Step 2. Readiness

Check that the intake holds everything a worker needs, and fill the gaps
(`references/intake.md`).

### Step 3. One question round

Ask the open questions about the requirements in one batch
(`references/intake.md`).

### Schedule the units

Turn the units into a plan file, waves and a mode, with an estimate, without
asking. Read `<skill>/references/schedule.md` when the intake is `READY` after
the question round, and follow it; it holds "Schedule the units" and
"Tickets".

### Tickets

How the run maps onto the board's story and tasks, reusing what exists
(`references/schedule.md`). The tickets are created at launch (section 4).

### Step 4. The single approval

The user approves the intake, the plan and the gate policy once, on the plan
page or in the chat. Read `<skill>/references/approval.md` once the Mode line
is set, and follow it; it holds Steps 4 and 5.

### Step 5. Freeze

Freeze the approved intake and run on without asking
(`references/approval.md`).

(Sections 2 and 3, the split and the approval, are part of section 1: Step
1's "Schedule the units" and "Tickets", and Steps 4 and 5.)

## 4. Launch

Verify the frozen intake, run the preflight, fetch once, then create the
tickets and send wave 1's workers in one message. Read
`<skill>/references/launch.md` now and follow it; it holds sections 4 and 5.

## 5. Run the waves

Work through the waves in order, gating every unit, with a synthesis between
parallel waves, and watch for stragglers, turn budgets and early hand-backs
(`references/launch.md`).

## 6. Gate

Gate every unit with `check-unit.sh` and act on the result by the gate
policy. Read `<skill>/references/gate.md` when the first worker returns, and
follow it for every unit.

## 7. Synthesis

A fresh synthesis agent merges and verifies after a parallel wave and, at
the end, opens the PR. Read `<skill>/references/synthesis-dispatch.md` before
the first synthesis, and follow it for every synthesis of the run.

## 8. Report

Record the run's data, then end with a short summary. Read
`<skill>/references/report.md` when the run ends (after the final synthesis,
or when it is cancelled, stopped or left stuck) and follow it.

### After the summary

- **Enhance the skill:** right after the summary, read "Enhance the skill"
  in `<skill>/references/after-the-run.md` and follow it (only the skill's
  maintainer runs it).
- **A review after the PR opened** (the user asks for one, or a fix changed
  the code after synthesis section 3d): read "Reviews after the PR opens" in
  that file first.
- **Clean-up** of the worktrees and the run's test databases, when the user
  asks for it: "Clean-up" in that file.

### Safety guard

The plugin's `hooks/hooks.json` runs `scripts/guard.py` (through `guard.sh`,
which finds a Python) before every shell command and file edit. If the guard
can't run or fails on a call by one of the run's agents, it denies the call;
`setup.sh` checks it works before a run (`GUARD`). For the run's agents (and any agent working inside a
batch worktree, or any general-purpose subagent of a fallback-mode run) it
denies what must stay with the user: changing the main
checkout, force pushes or pushes to a protected branch, merging or
completing a PR, starting or approving pipelines and deploys, infrastructure
changes, dropping a non-test database. Your own session is affected by one
rule only: an `Agent` call whose prompt names a batch worktree must use a
run agent type or pass a `model`, so no unit silently inherits this session's
model. Nothing else in your own session is checked. A
copied install has no guard; every worktree's pre-push hook (`push-hook.sh`)
still refuses those pushes, unless the profile sets `"push_hook": false`. An agent that reports a guard
denial needs the user's decision: pass it on.

## 9. After the merge: the deploys

When the user says the PR is merged, or asks how the deploys went, read
"Deploys" in `<skill>/references/after-the-run.md` and follow it.
