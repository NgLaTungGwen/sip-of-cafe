# Rationale

Why some rules of this skill exist. Nothing here is loaded at run time: the
prompts (SKILL.md, `references/`, `agents/`) keep each rule with at most one
clause of why, and the evidence lives here. Add a `##` section of your own
for another topic rather than editing these.

## Incidents behind the run rules

Moved out of the runtime prompts in 0.22.1. Each entry names the rule, where
it lives now, and what happened. Run names are the slugs of the runs that
showed the problem.

### Planning and estimates (`references/schedule.md`, "Schedule the units")

- **At most 50 items per unit, and a file of more than 2500 lines gets its
  own unit.** In sonar-zero-5 a 64-finding unit with a 6500-line route file
  took 315 min and about 12 coder rounds, and held its whole wave.
- **The wave cap counts subagent slots.** On 2026-10-26, runs of 12, 9 and 5
  parallel workers at the same time got launches refused and stalled the
  build queue for hours.
- **40 min plus 2.2 min per item, plus 30 min per 1000 lines over 2500**
  (the fixed model before 0.22.3, replaced by "One model per project" below).
  Fitted on sonar-zero-5: 21 findings took 85 min, 46 took 140, and 64 with a
  6500-line file took 315.
- **Show the p80 with the estimate.** sonar-zero-5 was estimated at 6 h and
  took 13.4 h.
- **Stragglers become a unit of their own.** sonar-zero-5 had no such rule:
  its slowest unit ran 315 min and held its wave. The worker's budget rule
  (`references/worker.md`, step 2) comes from the same unit (about 12 coder
  rounds).

### Build directly keeps the run's models (`references/approval.md`, Step 4)

- **Never build or review a unit in the orchestrator's session, and never
  launch a unit's subagent without a run agent type or a `model`.** On
  2026-11-26 a Build directly run did, and the whole build ran on the
  session's model (Opus 5.5) instead of Sonnet workers and Haiku coders. The
  guard's `check_agent` rule enforces it.

### Agents ending their turn (agent files)

- **A worker never ends its turn while an agent it launched still runs.**
  sonar-zero-5 needed 14 resumes of handed-back workers.
- **Synthesis waits for its fresh reviewer.** Two synthesis agents in
  sonar-zero-5 replied without a `RESULT:` line because they ended their turn
  while the reviewer ran (`agents/bmad-batch-synthesis.md`,
  `references/synthesis.md` section 3b).

### Workers (references/worker.md)

- **The plan is the planner's (Opus).** Sonnet workers that also planned
  skipped the review in 31 of 47 units (2026-10-21/22), while Opus workers
  completed the workflow in 62 of 67.
- **At most about 15 findings or 3 files per coder round, one round at a
  time.** In sonar-zero-5 large rounds came back partial (the fact
  `prepare-worktree.sh` writes into each worktree).

### Synthesis (references/synthesis.md)

- **Never name a test database in the synthesis prompt.** A dispatch that
  named the project's shared `<db>_test` sent synthesis to it.
- **Run the Linux-only tests in a container on a Windows host.** In
  sonar-zero-5 two verifier tests guarded by `skipIf(win32)` failed first on
  CI and cost a CI fix round.
- **Review the whole branch once, before the PRs open (section 3d).**
  review-workspace-pr-size reviewed its 23 PRs after they opened, in four
  rounds: $100 of the run's $318, and every fix had to be merged up the stack.
- **Don't group review groups under a lead reviewer.** In
  review-workspace-pr-size the group reviewers started one reviewer per PR,
  and both levels read every diff.
- **Open the PR with the CLI, never a `create-pr` skill.** In
  fix-flaky-login-token the skill stopped for its dry-run confirmation, which
  nobody can answer inside a subagent.

### Split PRs and reviews after the PR (references/split-prs.md, after-the-run.md)

- **Use the generated PR descriptions as written.** In
  review-workspace-pr-size most first-round findings were AC claims, stack
  notes and sizes written by hand.
- **Keep reviews after the PR small.** In review-workspace-pr-size four
  rounds of per-PR reviews cost $100 of the run's $318.

## Gate and scenarios

**The gate checks quality, not only presence.** `check-unit.sh` used to pass a
spec with any `baseline_revision`, any `<intent-contract>` and any non-empty
`## Review Triage Log`. Those prove the workflow touched the spec, not that the
work is good. `scripts/gate_quality.py` adds the checks a script can make
reliably, each one only where its data exists, so older runs, projects
without tests and projects without coverage are not failed for data they
never had:

- **baseline_revision is a real start point.** It must be a commit and an
  ancestor of the branch. A made-up value was the cheapest way to pass the
  trace check after coding first.
- **Every triage finding has a disposition.** A row with no route was never
  decided. A reject needs its reason, so a reviewer can check the refutation.
  A defer must be tracked: by the spec's `deferred:` list, which
  bmad-build-auto step 04 already writes for each one, or by a ticket. Workers
  can't create tickets, so the list counts as tracking; the orchestrator
  turns budget-deferred findings into a remainder unit. An `intent_gap` or
  `bad_spec` in the last pass means the code or the intent changed after the
  last review.
- **Every AC maps to a changed test.** The intake gives each unit its ACs.
  The gate accepts a spec line that names the AC and a test file the unit
  changed (`## Acceptance Tests`), or the AC id in an added test line. It
  doesn't run the test: the worker's affected tests and synthesis's full suite
  do. It only stops a unit whose ACs no test claims. A worktree prepared for a
  project that runs no tests (`TESTS='0'` in scripts.env, from
  prepare-worktree.sh's existing no-tests rule) skips it. A straggler
  remainder unit is not in the intake and has no ACs of its own.
- **Changed-line coverage only from a fresh lcov.** The run doesn't produce
  coverage itself, so the check can't be required. An lcov older than the
  unit's last code commit describes other code, so it is ignored rather than
  trusted. The 80% floor is SonarQube's default quality gate for new code. It
  is a ratio, not every line, so a defensive branch nobody can reach doesn't
  send a unit back on its own.
- **A check that can't run fails the unit.** gate_quality.py exits 3 on an
  error. Exit 1 means "reasons found", so a crash must not read as a pass or
  as reasons.

**Escapes measure the gate.** Synthesis already records an escape for each
defect in a unit's own files that the unit's own checks should have caught,
and cost-report.py keeps their number (`escape_count`). Each escape is a
unit the gate passed when it shouldn't have, so the journal lists each one
as a `gate_escape` problem. The enhancer reads the journal and the recurring
problems, and the answer to a recurring escape is a gate check, not a looser
rule.

**Holdout scenarios come from a second reader.** The orchestrator wrote the
ACs and the scenarios in one pass, so a misreading of the prompt landed in
both and the holdout passed on it. Now `bmad-batch-scenario-writer` writes
them from the source prompt alone:

- **Timing, not trust, keeps it independent.** It is launched in the same
  message as the Explore call, before any AC exists. It has only Read and
  Write, and its prompt names only the prompt file and its output.
- **Sonnet is enough.** Scenarios restate what the user asked for, in
  Given/When/Then. That is reading, not design, and Sonnet already does the
  code map at the same stage.
- **The intake can't drift from it.** `intake.py check` compares the
  Verification scenarios with the writer's `<slug>-holdout.md`, entry for
  entry, and is NOT READY when they differ. So a section written or edited
  by hand is caught before freeze. `scenarios-set` is refused after freeze,
  so the sha256 freeze covers the scenarios as before.
- **The user's own words can update it.** When the question round or the
  plan page changes the scope, the writer runs again with the user's answers
  verbatim, but never with the ACs or the units.
- **Workers still never see the scenarios.** They read `intake.py unit`,
  which leaves them out, and the holdout file lives in the run folder, which
  no worker prompt names.

## One model per project

Every run on a machine lands in one `runs.jsonl`. The estimator used to blend
all projects first and this project second, so the project with the most runs
(sonar-zero-5, many small lint findings) pulled every new project toward its
numbers. A feature project of 5 ACs per unit, about 60 min of install and
suite and about 15 min per AC, takes about 135 min a unit; the old model said
51, cut the unit at its 112-min budget, and after one run, clamped at 8 min
per item, still said about 80.

Now only a project's own units train its model. Other projects help only when
they are similar, meaning the same profile stack (package manager, full-suite
command, test runner) and the same kind of item, and then they move a prior by at
most as much as 3 units would (`POOL_WEIGHT`), never more than half way. An
unknown stack is never similar. The stacks live in
`<run store>/models/<project>.json`, per machine, not in the committed profile:
they describe the machine's measurements, not the repository.

## Item kinds

A lint finding, a feature AC and a bug fix take very different times. Each
unit carries a `kind`, and each kind has its own rate. Only `finding` (2.2
min) was measured, on sonar-zero-5 (21 findings took 85 min, 46 took 140).
`ac` 10, `bug` 8 and `refactor` 5 are first guesses, chosen on the slow side.
A project's own units replace them from the first one on. A unit without a
kind is `ac`, so an old plan's units and an old project's units default the
same way, and a new project errs toward a longer estimate.

## Fixed cost and fitted base

The minutes before the first item used to be a constant 40, and the per-item
rate was derived against it, so any error in the base leaked into the rate.
The base is now measured: the median of the repository's latest 5 worker
installs (`bg:install`) plus 2 full-suite runs (the baseline and the final
verify) plus 20 min of spec and plan. It comes from `events.jsonl`, which
`heavy.sh` and `bg.sh` already write for every install and suite, so measuring
costs nothing and runs nothing extra at setup. When the profile's fingerprint
changes (re-detected after `PROFILE stale`), only commands logged after the
change count.

From 8 measured units with items on, the project's own base and rates are
fitted: each kind's rate is the median slope between pairs of its units with
different item counts (Theil-Sen), and the base is the median residual.
Medians, not least squares: one stuck unit must not move the model. The fit
uses the latest 60 such units, which also keeps the pairwise slopes cheap.

The old 8 min/item cap is gone: it made a 15 min/item project unlearnable.
Rates keep a floor of 0.5 min. The big-file term (30 min per 1000 lines over
2500) is a prior: since 0.23.1 each recorded unit keeps its `big_lines`, and
once a project has 5 units with items and a big file, its own rate is the
median slope of what the items leave unexplained against `big_lines`, moved
off the 30 as any prior is ((n x fitted + 3 x 30) / (n + 3)). Fewer than 5
units with a big file would be one or two odd units, not the project. Rows
from before have no `big_lines`, load as 0 and don't count toward the 5.
Units with a big file are left out of the base and item-rate fit, whose
minutes would otherwise soak up part of the big-file term.

## Confidence states and the accuracy gate

An estimate drives three decisions: the mode, each unit's budget, and the
straggler cut. They are earned:

- **cold**, under 3 measured units: the p80 is 2.5x (sonar-zero-5 ran 2.2x its
  estimate, and lane runs measured up to 4.75x), the mode compares p80s, and
  budgets are notes only. No data must never stop a unit.
- **warming**: the project's own spread, budgets 1.25x wider.
- **calibrated**: more than 10 units, and the recorded estimates beat a naive
  baseline. Then the mode margin (20 min, 40 busy, set when the p80 factor was
  1.6) scales with the measured spread.

The baseline for each unit is the median of the project's units measured
before it, so the comparison is out of sample on both sides. The error is the
mean |log(actual/estimate)|, which treats 2x over and 2x under alike. With 5
or more comparable units, a model that does not beat the baseline gets
`cut: false` in any state: an estimator that is worse than a median must not
stop work. Both thresholds were the user's choice: warming to calibrated
needs more than 10 units *and* beating the baseline.

The planner's own complexity estimate is not an input. It is one more LLM
number, and nothing could calibrate it.

## Drift

When the latest 5 estimates erred 1.5x more, on average, than the ones
before, the project has changed (a new test suite, a new kind of work). The
model then trains on its latest 8 units only, and the project cannot be
calibrated until the drift is gone.

## Within a run

`plan-waves.py --recalibrate` adds each finished unit's minutes to the model
before the next wave, and re-estimates only the units that have not run.
The waves and the mode stay as they are: the user approved them. cost-report
also keeps each unit's minutes per phase (plan, code, review) for later
per-phase calibration.

## Watching a wave

A wave's `Agent` calls return together, so with workers in the foreground
the orchestrator cannot look in. With fork mode on they run in the
background. Workers write heartbeats beside the plan, and a background
`straggler.py watch` returns at the first new alert, which wakes the
orchestrator. Silent means no heartbeat for 60 min: a coder round with a long
suite can be quiet that long, so it is a prompt to look, not a cut.

## Tools: allowlist, not denylist

Every agent file names its tools (`tools:`). Until 0.22.6 the worker,
synthesis and the enhancer only blocked MCP tools (`disallowedTools:
mcp__*`), which left them WebFetch, WebSearch and every tool a later Claude
Code adds. The run reads untrusted transcripts, tickets, AGENTS.md and repo
files, and a prompt injection could send code or secrets out through
WebFetch without a Bash call for the guard to see. No role needs the web:
CI logs, tickets and PRs come through `gh` and `az` in Bash.

The lists keep what waiting needs. bg.sh runs in Bash, a background
command's output file is read with Read, and subagents are launched with
Agent; with fork mode on or off, a worker restricted to these ran a
background command and a subagent and waited for both through bg.sh with
no denial (Claude Code 2.1.332). It needs no TaskStop, Monitor or
SendMessage: subagent prompts forbid the first two, and fix rounds start a
fresh implementation subagent rather than resuming one. PowerShell stays:
on Windows without Git Bash it is the only shell tool, and the commands
reach bash through `ps-bash.sh`. A name the running Claude Code doesn't have
(PowerShell on Linux, Grep and Glob in builds without them) is ignored.

The lists bind only the agent itself. A general-purpose reviewer it
launches has that agent type's own tools.

## Harness code is generic, project facts live in the profile

Up to 0.22.4 the scripts and prompts carried one project's layout: a
shared contracts package built after every install and merge, a bun app
folder checked with its own commands, a fixed migrations folder, and that
package named in the force-full list, the intake's split rule and the
worker's suite text. Every other repository paid for it: its own shared
packages were never built (a fresh worktree failed its typecheck), its
migrations and shared code were not protected by the split rule, and the
prompts named paths it did not have.

Since 0.23.0 nothing in the scripts or prompts names a project's package or
folder. `profile.py detect` reads the repository (workspace lists, entry
points against .gitignore, turbo, nx, pnpm, lerna, tsconfig references,
codegen scripts, migrations folders, lockfiles, test configs) and writes
the prebuild steps, the other package folders and the hotspots into the
profile, which the user confirms once at approval and corrects with
`profile.py set`. Detection is deterministic: no model guesses inside it;
the orchestrator reads AGENTS.md and corrects the draft, as before. A
project without a profile runs what detect would write, so the old
no-profile layout is reproduced by detection, not by code: a fixture of
that project's shape in `tests/test_project_shapes.py` checks that it
chooses the same install, prebuild, affected-test and full-suite
commands as 0.22.4. Every new profile field is optional; a profile without
`hotspots` gets them detected, and a step without `when_changed` runs as it
did.
