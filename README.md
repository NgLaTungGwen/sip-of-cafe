# sip-of-cafe

Claude Code skills.

## ado-eod-report

Writes your end-of-day report, and your weekly report, from your Azure DevOps
board, for leadership: each summarised by user story, yet naming every story,
task and PR with its status. The end-of-day report: It reads every
work item you changed that day, plus items assigned to you that someone else
moved, such as QA closing a bug, and the work items of every PR of yours that
merged that day, even when the board still shows them as New. It groups the
work by Azure DevOps project (or by your own sections), lists each task under its story, and
infers your upcoming tasks from what you did and what is still open. It lists
blockers, then puts the report on your clipboard as rich text, so it pastes
into Teams with its bold and bullets. It only reads from ADO.

### Install

```bash
claude plugin marketplace add NgLaTungGwen/sip-of-cafe
claude plugin install ado-eod-report@sip-of-cafe
```

or `npx skills add NgLaTungGwen/sip-of-cafe` and pick `ado-eod-report` and
`ado-weekly-report` (the weekly report runs the EOD skill's script, so install
both).

### Set up once

1. **Sign in**, with either of these:
   - **Azure CLI**: when there is no PAT, or Azure DevOps rejects it, the
     skill uses your `az login` session. The token comes from the
     organization's own tenant, which can differ from your default `az`
     account. If that tenant has no sign-in, the skill gives you the exact
     command:
     `az login --tenant <org tenant> --scope 499b84ac-1321-427f-aa17-267ca6975798/.default`.
     An organization not connected to Microsoft Entra ID (backed by Microsoft
     accounts) rejects `az login` tokens: use a PAT there.
   - **PAT**: create one at `https://dev.azure.com/<org>/_usersSettings/tokens`,
     with the scopes **Work Items: Read & write** and **Code: Read** (Code:
     Read is used for PR status). Store it in your own terminal, not in the
     chat: either `export AZURE_DEVOPS_EXT_PAT=<token>` in your shell profile,
     or run `python3 <skill>/scripts/ado_eod.py config --pat-stdin`, paste the
     token, press Enter, then Ctrl-D (in Windows cmd or PowerShell: Ctrl-Z,
     then Enter). It's saved to `~/.config/ado-eod-report/pat` with
     owner-only access.
2. **The organization** is read from the repository's ADO remote. Outside an
   ADO repository, run `config --org <org>` once; the skill asks you for it.
3. **Who you are**: on the first report, the skill confirms the signed-in
   account is yours and asks the name and role to put on the report. Change
   it later with `config --name "<name>" --role "<role>"`.

### Use

```
/ado-eod-report                     # today
/ado-eod-report yesterday
/ado-eod-report 2026-10-24 also paired with a teammate on the data import
```

(With the plugin install: `/ado-eod-report:ado-eod-report`.) Notes after the
date go into the report for work that ADO doesn't show.

The weekly report covers Monday to Sunday. It splits what was delivered from
what is in progress, and infers a plan for next week from what was
implemented:

```
/ado-weekly-report                  # this week (last week on a Monday)
/ado-weekly-report last
/ado-weekly-report 2026-10-28 also ran the product demo for the client
```

(With the plugin install: `/ado-eod-report:ado-weekly-report`.)

On Windows the report lands on your clipboard as rich text: click into the
Teams message box and press Ctrl+V. The headings stay bold and the tasks nest
under their stories. The same report is also printed as plain text, for other
places.

### Sections

Nothing is built in. By default each item goes to a section named after its
own Azure DevOps project, so the report shows whatever projects you actually
worked in. To group differently, set your own sections: an item goes to the
first one whose words appear in its project, area path, iteration path or
tags (as whole words, any case); everything else goes to the section with an
empty `match`. `"style": "plain"` makes a section use one-line entries
instead of story lines.

```bash
python3 <skill>/scripts/ado_eod.py config --sections \
  '[{"name":"Web","match":["WebApp","Checkout"]},{"name":"Support","match":["support"],"style":"plain"},
    {"name":"Others","match":[]}]'
```

`config --sections '[]'` goes back to one section per project.

### GitHub

When the `gh` CLI is signed in (`gh auth login`), both reports also include
your GitHub issues and PRs for the same day or week: issues with sub-issues
become stories, their sub-issues tasks, and merged PRs count like ADO PRs.
Each repo lands in the section `github.sections` maps it to, else a section
whose `match` words appear in the repo name or a label, else its own section.

```bash
python3 <skill>/scripts/ado_eod.py config --github-exclude owner/side-project,owner/dotfiles
python3 <skill>/scripts/ado_eod.py config --github-sections '{"owner/web-app":"Web"}'
python3 <skill>/scripts/ado_eod.py config --github off      # Azure DevOps only
```

`collect --no-github` leaves GitHub out for one run. When `gh` is missing or
signed out, the report still runs on Azure DevOps and says GitHub was left out.

`config --timezone Asia/Ho_Chi_Minh` sets which day counts as "today" when the
machine's clock zone is wrong; `config --show` prints the settings and where
the PAT comes from, never the PAT itself.

### Recent changes

- **0.23.1:** SKILL.md's sections run 0 to 7 (Launch 2, Run the waves 3,
  Gate 4, Synthesis 5, Report 6, deploys 7; they jumped from 1 to 4 after
  two were folded into section 1), with every pointer in the references, the
  split skill and the scripts moved along; a test checks the numbering and
  that every pointer names a section that exists. The big-file term is
  learned: each recorded unit keeps `big_lines` (its files' lines over 2500
  when planned), and once a project has 5 units with a big file its own rate
  replaces the 30 min per 1000 lines, moved off it as any prior. Rows from
  before load as 0.
  The guard also reads a script path set in a variable (`B=<skill>/scripts/bg.sh`),
  which it refused as another copy of the skill in the smoke run.
  A BMAD install that the project neither tracks nor ignores no longer shows
  in each worktree's status, where it failed every unit's gate on a dirty tree.
- **0.23.0:** the harness is project-agnostic: no script or prompt names a
  project's package or folder. `profile.py detect` now drafts the prebuild
  steps (shared workspace packages built to a gitignored folder, through
  turbo, nx, pnpm or lerna, `tsc -b`, or per package; code generation) into
  `install` and `after_merge`, the package folders the suite doesn't reach
  (`other_packages`), and `hotspots`: `single_owner` (the intake's one-owner
  rule) and `force_full` (what makes a unit run the full suite). An
  `after_merge` or `install` step with `when_changed` re-runs after a merge
  only when those paths or a lockfile changed, and merge-units now reinstalls
  before it runs them. Without a profile the scripts run what detect would
  draft; the old one-project fallbacks are gone, and a legacy install gets
  its first profile from setup. A profile becomes stale when a prebuild input
  changes (workspace lists, `turbo.json`, `nx.json`, tsconfig references).
  New fields are optional. Tested on six repository shapes, one of them laid
  out like the old fallback, which picks the same commands as 0.22.4.
- **0.22.6:** every agent names its tools; the worker, synthesis and the
  enhancer no longer just block MCP tools, so they lose WebFetch, WebSearch
  and anything Claude Code adds later. Worker and synthesis get Read, Grep,
  Glob, Bash, PowerShell, Write, Edit and Agent; the enhancer the same
  without Agent. The planner and the Haiku coder gain PowerShell, so every
  agent with a shell has one on Windows without Git Bash. Waiting through
  `bg.sh` for background commands and
  subagents was checked with these lists, with fork mode on and off. A
  layout test keeps the web and connectors out unless it names a reason.
- **0.22.5:** the self-test can no longer touch the developer's own setup.
  Every test module runs with a throwaway HOME, an empty global git config
  and no system config (`tests/isolation.py`), and `self-test.sh` gives the
  tests the same. It also compares the repository the skill lives in before
  and after the tests (config, hooks, info/exclude, worktrees, branches;
  `scripts/repo-state.sh`) and fails, listing the change, if anything moved.
- **0.22.4:** SKILL.md becomes a short spine, 1230 lines down to 319. It
  keeps the flow, the rules every phase needs and each section's heading;
  each phase's instructions (set-up, intake, schedule and tickets, approval
  and freeze, launch and waves, gate, synthesis, report) moved word for word
  to `references/` and load when the run reaches that phase, so the
  orchestrator no longer carries all of them through the run. The holdout
  scenario writer's cost has its own role ("scenario") in the cost report,
  the journal and the dashboard, instead of "other".
- **0.22.3:** per-project adaptive estimation (`estimate.py`). Each project
  learns its own unit times: a fixed cost measured from its installs and
  test runs, plus minutes per item of each kind (finding, ac, bug,
  refactor), fitted by median slopes once 8 units are recorded; the 8-minute
  cap is gone. Other projects count only when their profile stack and work
  kind match, and then as at most 3 units' weight. The Mode line names the
  estimate's state, recorded per run: cold (p80 2.5x, mode chosen on p80s,
  budgets never cut a unit), warming (budgets 1.25x wider), calibrated (over
  10 units and beating the project's median; the mode margin follows the
  spread). Estimates that lose to that median never cut, and drift retrains
  on the latest units. `plan-waves.py --recalibrate` refreshes later waves
  from finished units, and `--accuracy` reports each project against its
  baseline. Workers write heartbeats, and `straggler.py watch` lets the
  orchestrator see a running parallel wave.
- **0.22.2:** the unit gate checks quality, not just traces
  (`gate_quality.py`). baseline_revision must be a real commit on the
  branch. Every review finding needs a disposition: a reject gives its
  reason, a defer has a ticket or a `deferred:` entry. Every AC of the unit
  must be named by a test the unit changed (skipped in projects without
  tests). A fresh lcov must cover at least 80% of the changed lines. Holdout
  scenarios now come from a separate Sonnet scenario writer
  (`bmad-batch-scenario-writer`) that sees only the prompt, before any AC is
  drafted; the intake isn't ready until its scenarios match that writer's
  file, and workers still never see them. Synthesis escapes show in the
  journal as gate escapes.
- **0.22.1:** portable by default. The Postgres server, container, database
  prefix and suffix, grants and branch naming are profile keys
  (`database.*`, `branch_pattern`, `profile.py branch`); projects without a
  profile keep the old defaults. Every batch worktree gets its own pre-push
  hook that refuses force pushes, remote deletions and pushes to protected
  branches, then runs the project's own hooks (`"push_hook": false` turns it
  off); the README describes the server-side protection and token scopes
  that hold beyond both layers. heavy.sh measures memory and CPU stalls on
  macOS, and setup.sh prints a MACHINE line. A PowerShell-only session pipes
  commands to `ps-bash.sh` instead of hand-quoting `bash -c`. Incident
  history moved out of the prompts into RATIONALE.md.
- **0.22.0:** ships can be undone, and failures leave a trail.
  `ship-enhancement.sh --rollback [<version>]` brings an earlier release
  back as a new version, through the same self-test, push and install, and
  `releases.jsonl` records every ship and rollback and the version each
  project runs. When the ticket script still fails after its re-runs, the
  run file says `TICKETS pending`, the PR says `Tickets: not linked
  (<why>)`, and `--link-only` later creates and links only what is missing.
  In fallback mode the guard knows the run's general-purpose agents by a
  repo marker and lets them push and open PRs only from a prepared worktree,
  and the run states its reduced limits. The cost report shows the
  orchestrator's own cache writes and idle re-writes, and later steps start
  in a new session. Tests no longer inherit GIT_* variables.
- **0.21.9:** a thinner SKILL.md. The reviews after the PR opens, the
  deploy check, the enhance step and the clean-up moved to
  `references/after-the-run.md`. SKILL.md says when to read each one, so the
  orchestrator no longer carries them through the whole run. The preflight
  before launch is now `scripts/preflight.sh`. It checks Docker and Postgres
  only when the project gets per-worktree test databases, and it reads a
  profiled project's host and port from its `DATABASE_URL` instead of
  assuming `127.0.0.1:55432`. The two empty section stubs (2 and 3) are one
  line. The scripts that read the project profile now use the first Python 3
  that runs (`python3`, `python`, `py`). Before this, a broken `python` ahead
  of `python3` made them ignore the profile.
- **0.21.8:** run limits.
  - A failing test still has no fixed round limit, but two fix rounds in a
    row that leave the same tests failing with the same error stop the
    loop. The coder, the worker or synthesis then reports it with a
    diagnosis: the code, the environment, a flaky test, or a test the spec
    contradicts. Before this change, a test that failed because of the
    environment or a flake used up the unit's whole budget. Tests are still
    never weakened.
  - The parallel cap comes from Claude Code's subagent limit: a worker and
    its four reviewers hold 5 slots, so 20 slots allow 4 workers. The cap
    follows `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` when it is set lower.
  - `cost-report.py --record` prints a `WARNING:` line when the agents wrote
    no 1-hour cache, which happens if Claude Code renames or drops
    `experimental.cacheTtl`. The final report passes that line on.
- **0.21.7:** the guard fails closed, and the run's agents get no
  connectors.
  - The hook ran `python` directly, so on a machine with only `python3` it
    failed with "command not found", which Claude Code doesn't treat as a
    block: every guard rule was off. It now runs `guard.sh`, which tries
    `python3`, `python` and `py`. When none works, or the guard fails on a
    call or can't read its input, a call by one of the run's agents is
    denied. Other sessions are still left alone. The guard reads its input
    as UTF-8; Windows Python read it as cp1252, so some non-ASCII commands
    went through unchecked.
  - `setup.sh` checks that the guard denies a test force push before a run
    starts (`GUARD ok`), and stops the run when it doesn't (`GUARD
    BLOCKED`). A copied install says `GUARD off`.
  - The planner gets only Read, Grep, Glob, Bash, Write, Edit and Agent. The
    worker, synthesis and the enhancer get no MCP tools (`disallowedTools:
    mcp__*`), because they read untrusted transcripts, tickets and code.
- **0.21.6:** one version. `VERSION` had stayed at 0.17.3 since 0.18.0
  while `plugin.json` moved on, so every recorded run said 0.17.3, the guard
  took every cached plugin copy for the running one, and the enhancer's ship
  left `plugin.json` behind. Both files now say the same version (a test
  checks it), and the ship sets both from the higher one. `runs.jsonl` keeps
  its rows; `runs-summary.py` and the dashboard show a 0.17.3 run recorded
  after 0.18.0's release as "0.17.3+" (0.17.3 or later).
- **0.21.5:** a failed unit is fixed in place, never rebuilt, and a failing
  test is fixed until it passes. The gate policy is now "Fix it, then leave
  it out": a worker fixes only what the gate found, on the unit's own
  worktree, branch, commits and spec (the same worker within 50 minutes,
  else a fresh one with a fix-in-place prompt), at most twice; "Ask me" and
  the lane question offer **Fix it** instead of a rebuild. A failing test has
  no round limit in the coder, the worker or synthesis (only the unit's
  budget, or synthesis's turns, stop it), and the test is never weakened,
  skipped or deleted to pass. Everything else still stops after 2 retries.
- **0.21.4:** two retries, then stop, everywhere in a run. A failing test,
  check or gate reason gets 2 fix rounds (the Haiku coder and the worker), a
  unit that fails its gate 2 re-dispatches (the default gate policy is now
  "Re-dispatch twice, then leave it out"), a handed-back worker or synthesis 2
  resumes, and the ticket script 2 re-runs; synthesis, CI and the enhancer
  already stopped at 2. After the second retry it is reported as a failure,
  never tried a third time.
- **0.21.3:** a Sonnet planner for small, low-risk units, as a trial that is
  off by default. With `"sonnet_planner": true` in the project profile
  (`profile.py set <root> sonnet_planner true`), `plan-waves.py` gives every
  S unit of low risk a Sonnet planner and prints a **Planner** line; every
  other unit, and every unit of a run without an intake, keeps Opus. The
  dashboard shows its cost as its own role, "Planner (Sonnet)", so the trial
  can be compared before it becomes a default. The dashboard also gets the
  colour slots its last roles were missing.
- **0.21.2:** Build directly keeps the run's models. It built every unit in
  the orchestrator session, and its general-purpose subagents had no
  `model`, so the whole build ran on the session's Opus. Now it runs the
  units as one lane of `bmad-batch-worker` dispatches (Sonnet worker, Opus
  planner, Haiku coder, Sonnet reviews), then verify and one PR, with no
  synthesis agent. The guard now also checks `Agent` calls: one whose prompt
  names a batch worktree must use a run agent type or pass a `model`.
- **0.21.1:** the plan page fits a real plan (dast-gate-fixes).
  - Its C4 diagrams are drawn as C4-styled flowcharts: the same intake
    blocks, colours and shapes, with boundaries as dashed groups and the C4
    source one click away. Mermaid's C4 renderer drew edge labels over the
    boxes.
  - A component view of more than 8 units keeps its natural size and
    scrolls sideways.
  - Each unit is a card: chips for size, risk, kind, branch, ticket,
    dependencies, ACs and estimate; one row per field (`Now:`, `Should:`,
    `Tests:`, `Unchanged behaviour:` ...); its files grouped by folder.
  - `serve` reads the page on every load, so a page rendered again shows on
    a refresh.
- **0.21.0:** the plan has its own agent. A new `bmad-batch-planner` (Opus)
  writes each unit's spec and halts at `ready-for-dev`; the worker, now on
  Sonnet, resumes from that spec, implements, verifies and triages the review.
  Before it replies, the worker runs `check-unit.sh` on its own unit and goes
  back to the review step when the review pass is missing.
- **0.20.4:** the scored PR review runs at most 2 rounds. A higher number for
  a run is passed as 2, and `review-pack.py pack` refuses a `review-3` folder.
- **0.20.3:** only the plan uses Opus. The enhancer and every review layer
  (edge case and verification gap too) run on Sonnet; the worker stays on Opus
  because it writes the plan.
- **0.20.2:** the synthesis agent and the reviewers it starts run on Sonnet
  instead of Opus. Merging, verifying, ticket checks and PR write-ups don't need
  Opus; workers and the enhancer stay on Opus.
- **0.20.0:** the plan is approved on a web page with C4 diagrams and
  comments, instead of a markdown table and a question.
  - The intake has a required `## Architecture (C4)` section: Mermaid
    `C4Context` and `C4Container` diagrams of what the run changes.
  - `plan-review.py render` builds one page from the intake: the goal, ACs,
    interfaces, units, mode and scenarios. It draws those diagrams plus a C4
    component view of the units (a boundary per folder, an arrow per
    dependency). Every section, AC and unit has a comment box, and drafts
    are kept in the browser.
  - `plan-review.py serve` serves the page on 127.0.0.1 behind a token. Send
    writes `<slug>-plan-review.json` (decision, gate policy, comments) and
    exits, which wakes the run. "Request changes" applies the comments and
    shows the page again, with a note of what changed. `AskUserQuestion` is
    the fallback when the page can't be opened.
- **0.19.0:** `split-prs.py describe` writes the parts of each split PR's
  description that the split decides. Hand-written versions were most of
  review-workspace-pr-size's first-round findings.
  - It marks every AC as `here` or `part here; rest in U<x> (!<pr>)`, and
    gives the PR's place in its stack, the merge order, and its changed
    lines with a note when they're over the budget.
  - It adds the PR's score and findings from the branch review.
  - `cut` saves each unit's files in the split file, so a finding in a file
    only synthesis touched goes to the right PR.
- **0.18.0:** the code is reviewed once, on the integration branch, before
  any PR opens. In review-workspace-pr-size, reviews and fix rounds on the 23
  PRs after they opened cost $100 of the run's $318.
  - The final synthesis gives the whole branch a scored review on the
    review-pr scale (synthesis section 3d), using the review-pr method and
    the project's rules when they are installed. It fixes the findings on
    the branch and re-reviews only the fixes, for `Review rounds` rounds
    (2 by default).
  - `review-pack.py pack` writes one diff per file and groups the files per
    unit (or folder) up to 1200 changed lines, leaving out lock, generated
    and binary files. There is one reviewer per group, never nested, and it
    reads diffs from disk.
  - `review-pack.py score` scores the branch and each PR from the findings
    file. The score goes into the PR descriptions, the reply (`SCORE:`) and
    the run report, so no PR needs reviewing again. "Reviews after the PR
    opens" in SKILL.md keeps a later review to one agent per PR, on the
    delta only.
- **0.17.0:** an Intake stage before planning (PRs #15–#17).
  - Every run starts by writing `<runs>/<slug>-intake.md` (`intake.py`): the
    prompt word for word, the goal, non-goals, testable ACs, pinned shared
    interfaces, the units with size, risk and ACs, the coupling, the mode and
    holdout scenarios. It is written before any worktree exists.
  - A readiness check stops a vague prompt and lists what is missing. All open
    questions are asked in one round, each with a recommended default that is
    applied if the question times out. Then comes one approval, covering the
    intake, the plan and the gate policy. After that the intake is frozen:
    later changes are added only under "Changes after approval".
  - Workers build from `intake.py unit`. They never change a pinned interface
    (`STATUS: blocked-interface`). An approved exception goes into
    `interface-changes.md`, which every worker reads before each verify, and the
    gate rejects an unrecorded change.
  - Review layers follow the unit's risk, and the intent auditor checks against
    the unit's ACs, the goal and the non-goals. Every triage row carries its
    review layer's tag.
  - Synthesis runs the holdout scenarios as tests that stay out of the PR,
    flags edited or deleted assertions (`assert-guard.py`), and records escapes.
  - Metrics: `intake_min`, questions and wait split at the approval, the intent
    auditor's reject rate, scenario pass rate, assertion edits and escapes.
- **0.16.0:** fixes from an eval of 64 runs (PRs #8–#12).
  - Each unit runs only the tests its change affects (`affected-tests.sh`), and the
    full suite runs once, in synthesis. Changes to contracts, migrations, config or
    lockfiles still force a full suite. `verify.sh` runs only the checks for code
    that changed, caches results by tree, and fails when the test database is down.
  - Every worktree gets its own test database, cloned from a template made once per
    run (`db-template.sh`), and it is dropped when the worktree is removed.
  - Review is sized by risk: the blind hunter has no minimum finding count, the
    intent auditor runs only for L units or changed interfaces, and both run on
    Sonnet.
  - `heavy.sh`: `--priority` for synthesis, ticket heartbeats, backfill with aging,
    no double-counted memory, and on Windows it ends orphaned process trees.
    Parallel width is capped by RAM.
  - Lane estimates include synthesis. The p80 comes from recorded runs per mode.
  - Workers wait for their subagents (`bg.sh expect/done`) instead of handing back,
    and `setup.sh` warns when fork mode is on. You set a gate policy once, at
    approval. User wait is split into `min_ask` and `min_typed`.
  - Metrics rows are keyed by (session, slug), so a session with several runs keeps
    one row per run.
  - Self-test is green on Windows. Parked fixes: apps vitest runner, and stories are
    not closed while they have open children, in both ADO and GitHub.
- **0.15.4:** the plan's time estimate (sonar-zero-5 was estimated at 6 h and
  took 13.4 h).
  - A unit with `items` takes 40 min plus 2.2 per item plus 30 per 1000 lines
    of a file over 2500; recorded runs correct every number from the first
    one on, per project, not only after five per size.
  - Every estimate comes with a p80 and a **Critical path**; a **Straggler
    risk** line names a unit that would dominate the run; a **Long run** line
    suggests shipping the first wave on its own.
  - Units are scheduled in rounds, longest chain first, so similar units share
    a wave; a parallel wave is stretched when its suites would queue for the
    CPUs (`heavy.sh`).
  - Units that share a file are chained (`Chained` line), not run side by side.
  - Every unit has a budget (twice its estimate). Workers get it, start no new
    fix round past it and list what is left under `REMAINING:`;
    `straggler.py` compares a running unit with it. The orchestrator builds
    the remaining items as a later unit. This part is instructions to the
    agents and has not been run in a real build.
  - Advice also compares a 4 h or longer batch with building directly (an
    assumed 35% per-unit overhead, not yet measured).
  - `plan-waves.py --accuracy` compares recorded units and runs with their
    estimates; `cost-report.py` now records each unit's items and estimate.
- **0.15.3:** `heavy.sh` admits by measured load as well as declared slots.
  - A test suite weighs as many slots as its Vitest workers (it weighed 1, so a
    12-CPU machine admitted twelve suites of three workers).
  - It holds a command while memory or CPU pressure (`/proc/pressure`) is high
    or swap is in use with little RAM left. After `BMAD_HEAVY_MAX_WAIT` it
    starts anyway only with 512 MB free, and exits 75 after twice that wait.
  - Estimates learn from earlier runs: the command runs in a systemd user
    scope with a memory cap, which reports its peak. More kinds (e2e, builds),
    and `classes.conf` for your own.
  - Each command has its own session. A killed `heavy.sh` ends it, and the next
    call ends one it left behind.
  - `flock` replaces the mkdir lock where available; `--status`, `--count` and
    `--explain` show the state and the estimate; macOS reads `vm_stat`.
- **0.6.0:** reports name who they are for: the first run confirms the
  signed-in account and asks your name and role (`config --name/--role`).
  Tasks are written as plain sentences saying what was done, with the IDs
  after them, instead of ID and label lists. The weekly report follows the
  team template: a two-column table (Planned and Accomplished, Plan for Next
  Week, People Manager's comments left empty) with plain activity lines per
  project and theme, and it asks for personal learning and other notes.
- **0.5.0:** GitHub as a second source: your issues (with sub-issues as
  tasks) and PRs for the window, through the `gh` CLI's sign-in, in the same
  sections and counts. `github.exclude` and `github.sections` in the config.
- **0.4.1:** no project names are built in. Sections default to one per
  Azure DevOps project you worked in; your own `config --sections` still
  wins. A config the old version saved with the fixed PXP/SXP/Timetable
  sections, without you choosing them, is reset to by-project on the next run.
  The rules both reports share moved out of the EOD SKILL.md into
  `ado-eod-report/references/` (`access.md`, `data.md`, `report-rules.md`,
  `clipboard.md`), so each rule is written once. Each SKILL.md keeps only its
  own layout and follow-ups, and a test checks every `<eod>/...` path they name.
- **0.4.0:** the weekly report (`ado-weekly-report`), Monday to Sunday, from
  the same script: `collect --week this|last|YYYY-MM-DD`, and `--days N` for
  any window. Both reports are summarised by user story for leadership, and
  each story shows how many of its tasks are done, counting tasks nobody
  touched in the window.
- **0.3.0:** the work items of your PRs merged that day are listed and count
  as done, even when the board still shows them as New; merged PRs with no
  work item get their own line. Each task gets its own line under its story.
  On Windows the report is copied as rich text for Teams. The sign-in check
  asks for the `7.1-preview` API version that `connectionData` requires.
- **0.2.0:** sign in with `az login` when there is no PAT, or when the PAT is
  rejected. The token comes from the organization's own tenant, and the error
  names the `az login --tenant ...` command when that tenant has no sign-in.
- **0.1.0:** first version.

## bmad-batch-build

Turns a meeting transcript or a list of work items into one reviewed pull
request. It splits the material into units and shows you the plan. Once you
approve it, the skill runs one `bmad-build-auto` worker per unit in its own git
worktree, creates the tickets (Azure DevOps work items or GitHub issues),
and has a synthesis agent merge
everything into one branch, get it green and open one PR.

It adapts to your repository. On the first run it works out how your project
installs, builds and tests, shows you those commands with the plan, and
remembers them once you confirm.

### How it keeps quality up

The PR gets human review. Before it gets there, the skill relies on evidence
from running the code, not on an agent saying it is done:

- **Every unit is planned and reviewed.** Each worker writes a spec before any
  code and runs up to four review layers on the result. The gate
  (`check-unit.sh`) rejects a unit whose spec shows a skipped plan or review.
- **Bugs are reproduced first.** A unit of kind `bug` must show its
  reproduction failing before the fix (`RED:`) and passing after it
  (`GREEN:`), and its intent lists the behaviour that must not change. The
  gate rejects a bug unit without both lines.
- **The app is checked running** (opt-in, with `app` in the project profile).
  The worker writes a drive script that exercises each acceptance criterion
  against the live app, with curl or Playwright. `app-check.sh` starts the app
  on the worktree's own port, runs the script and stops the app. The gate
  rejects a unit whose check failed, never ran, or ran before a later code
  change.
- **The holdout scenarios are an independent reading.** A separate Sonnet
  agent writes them from your prompt alone, before any acceptance criterion
  is drafted, so one misreading of the prompt can't land in both. The intake
  isn't ready until its scenarios match that agent's file, and workers never
  see them. Synthesis runs them on the merged result.
- **What synthesis changes is reviewed too.** Conflict resolutions and
  `fix(merge)` commits get a fresh reviewer, which sees only that diff
  (`synthesis-diff.sh`) and the agreed interfaces. That review runs at most
  two rounds, and findings still open are listed in the PR.
- **Repeated mistakes become checks.** The final synthesis groups the review
  findings the units fixed (`review-findings.py`) and keeps a per-project tally
  across runs. A kind of mistake that comes back gets a proposed lint rule, type
  or test helper. These proposals appear in the run report; nothing is added
  to the PR.
- **Synthesis stops early.** It reports `stuck` after two failed fix attempts
  on the same failure, instead of grinding on.
- **The PR's pipelines are watched.** After opening the PR, synthesis follows
  its validation pipelines with `ci-status.py` (Azure DevOps build policies or
  GitHub checks). When one fails, it reads the failed step's log. If the
  failure isn't in the code (agent pool, quota, flaky test), it re-queues the
  pipeline once. If it is, synthesis fixes it, has the fix reviewed and
  pushes, for at most two rounds.
- **Deploys are checked after the merge.** When you say the PR is merged,
  `ci-status.py deploy` finds the pipelines that ran on the target branch for
  its merge commit. A failed deploy shows you its error lines and offers a
  follow-up fix PR. Re-running the deploy stays with you.
- **A guard blocks destructive actions.** The plugin's hook
  (`hooks/hooks.json` running `guard.sh` and `guard.py`) denies these to the
  run's agents, and denies all of their calls when it can't run:
  - changing the main checkout;
  - force pushes, and pushes to a protected branch;
  - merging or completing a PR;
  - starting or approving pipelines and deploys;
  - infrastructure changes such as terraform, pulumi, kubectl and az deletes;
  - dropping a database that isn't a test database.

  The agent reports the denial instead of working around it. Your own
  sessions aren't affected.
- **A pre-push hook backs the guard up.** The guard reads only the commands
  an agent types. Every batch worktree also gets a git `pre-push` hook
  (`scripts/push-hook.sh`, set through that worktree's own `core.hooksPath`,
  so the main checkout is untouched) that refuses force pushes, remote
  branch deletions and pushes to `main`, `master`, `develop`, `trunk`,
  `release/*` and the profile's base, whatever started the push. It then runs
  the project's own hook, and every other hook still runs as before. The
  first worktree turns on `extensions.worktreeConfig` in the repository
  (needs Git 2.26 or later). `"push_hook": false` in the project profile
  turns the hook off: no worktree gets it and `extensions.worktreeConfig` is
  left alone, so only the guard and the server below remain.

#### Recommended server-side protection

Both layers run on your machine and an agent can, in principle, get around
them. The server is the layer that holds. Set it up once per repository:

- **GitHub** (Settings, Rules, Rulesets, or Branches): a ruleset on the
  default branch and `release/*` with "Restrict deletions", "Block force
  pushes", "Require a pull request before merging" (at least 1 approval,
  dismiss stale approvals), "Require status checks to pass", and no bypass
  for the account the runs use.
- **Azure DevOps** (Repos, Branches, the branch's Branch policies): "Require
  a minimum number of reviewers" (1 or more, "Allow requestors to approve
  their own changes" off), "Build validation", and, under Security, deny
  "Force push (rewrite history, delete branches and tags)" and "Bypass
  policies when completing pull requests" for the runs' identity.
- **The token the runs use:** a GitHub fine-grained token for only the
  repositories involved, with Contents, Pull requests and Issues read and
  write, and no Actions, Administration, Workflows or Environments write.
  An Azure DevOps PAT with Code (Read & write), Work Items (Read & write) and
  nothing for Build (execute), Release or Environments. With branch policies
  in place, such a token can open a PR but never merge or deploy it.

Formerly `bmad-parallel-build` (renamed in 0.6.0). If you still have the old
plugin, uninstall `bmad-parallel-build@sip-of-cafe` and install
`bmad-batch-build@sip-of-cafe`. You can delete old `bmad-pb-*` agent copies in
`.claude/agents/`.

### Install

As a Claude Code plugin (recommended; the agents come with it):

```bash
claude plugin marketplace add NgLaTungGwen/sip-of-cafe
claude plugin install bmad-batch-build@sip-of-cafe
```

With npx (copies the skill folder into the project, or with `-g` into your
user folder):

```bash
npx skills add NgLaTungGwen/sip-of-cafe
npx skills add NgLaTungGwen/sip-of-cafe -g
```

The repository has four skills: `bmad-batch-build`, `bmad-batch-build-split`
and `bmad-batch-dashboard` (take all three for batch builds; the split one
needs `bmad-batch-build` beside it), and `ado-eod-report` (see below).

Nothing else to set up. The first step of every run, `scripts/setup.sh`,
resolves the rest on its own:
- it installs BMAD when the project has none, and copies the run's agents
  into `<repo>/.claude/agents/`;
- it keeps `.claude/worktrees/` out of git status;
- it finds Python (`python3` or `python`) and the default branch, and
  installs `uv` when it is missing (workers run BMAD's scripts with it);
- it decides where tickets and the PR go: Azure DevOps tickets with an ADO
  remote and a signed-in `az`, GitHub issues with a GitHub remote and a
  signed-in `gh`, and the PR through `az`, `gh` or, without either, a pushed
  branch.

It stops only for what it can't install itself: Git, Python 3.9+, or
Node.js when BMAD still has to be installed. Optional: `az` (signed in) for
Azure DevOps tickets and PRs, `gh` for GitHub issues and PRs, Docker for projects whose
tests need a database. Claude Code loads a new `.claude/agents` folder at
the next session start, so the first run after an npx install uses
general-purpose agents with the same instructions instead of stopping
(fallback mode). Those run with reduced limits, which the run states: no turn
limit, no 1-hour cache (it costs a little more) and no tool limits. Where the
plugin's guard is installed, it treats every general-purpose subagent in the
repository as one of the run's agents while the run lasts, and lets it push
or open a PR only from inside a prepared worktree.

### Update

Check your version first: the `VERSION` file in the skill folder
(`.claude/skills/bmad-batch-build/VERSION` for an npx install) shows the
installed version; the latest is under "Recent changes" below.

**Plugin install:**

```bash
claude plugin marketplace update sip-of-cafe
claude plugin update bmad-batch-build@sip-of-cafe
```

then restart Claude Code. The agents update with the plugin.

**npx install:** run the command you installed with again; it replaces the
skill folder.

```bash
npx skills add NgLaTungGwen/sip-of-cafe        # installed into the project
npx skills add NgLaTungGwen/sip-of-cafe -g     # installed user-wide
```

then start a new Claude Code session. If you ran the skill before, also
delete the agents its first run copied into your repository, once:

```
.claude/agents/bmad-batch-worker.md
.claude/agents/bmad-batch-planner.md
.claude/agents/bmad-batch-synthesis.md
.claude/agents/haiku-implementer.md
.claude/agents/bmad-batch-enhancer.md
```

A run keeps a project's own copy of an agent when it differs from the shipped
one (setup prints `AGENTS note: kept the project's ...`), so without this step
the old agents stay. The next run copies in the new ones and works with
general-purpose agents until the session after it loads them.

Nothing else changes on update: the next run's setup installs whatever the
new version needs.

### Use

Open Claude Code in the repository and run:

```
/bmad-batch-build <paste the transcript or the work items>
```

(With the plugin install the command is `/bmad-batch-build:bmad-batch-build`.)

**One PR per unit.** To end the run in one PR per unit instead of one PR
for the whole run, use

```
/bmad-batch-build-split <paste the transcript or the work items>
```

(`/bmad-batch-build:bmad-batch-build-split` with the plugin install.) The run
is the same up to a merged, reviewed and fully verified integration branch.
Then `scripts/split-prs.py` cuts it into one branch per unit: independent
units each get a PR into the base branch, and units that depend on each other
(or touch the same file) form a stack, each PR targeting the branch of the PR
below it so it shows only its own unit. Every PR branch is built and
typechecked on its own, each PR links and closes its own task, and the story
stays open until the last PR merges. The approval table shows where each PR
will go. Merge a stack bottom-up; on Azure DevOps, retarget the next PR to the
base branch by hand after the one below completes.

### Dashboard

To see every run's metrics as charts, run:

```
/bmad-batch-dashboard
```

(With the plugin install: `/bmad-batch-build:bmad-batch-dashboard`.) It
records any finished run not yet recorded, then opens one page in your
browser, `~/.claude/bmad-batch-runs/dashboard.html`, with d3 charts: cost per
run by role, wall time, problems from the run journals, cost and time by skill
version, how long installs, tests and typechecks took, unit times by size and
context per turn, plus a table of runs. Filter by date range, project,
machine and skill version.

- **Quick view:** `/bmad-batch-dashboard quick` skips the refresh and opens
  the data as last recorded.
- **Other machines:** someone runs
  `python <skill>/scripts/metrics.py export` and sends you the file (it holds
  numbers only, no paths or project names); then
  `/bmad-batch-dashboard import <file>` adds their runs.

The dashboard needs at least one finished batch build on the machine.

The skill checks its agents first and stops early if they are missing. It
maps the code, splits the work into units, and shows one approval table: the
units, their sizes and dependencies, the time estimate for each mode, the
tickets, and the project commands on a first run. After you approve, it runs
to the end without asking again, unless a unit fails the gate or synthesis
gets stuck. At the end you get the PR link, the tickets, the verification
results, and a "What happened" section that lists anything that failed.

### Adapting to your project

The commands the skill runs live in a project profile,
`<repo>/.claude/bmad-batch-project.json`:

```json
{
  "base": "main",
  "install":  [{"dir": "app", "cmd": "npm ci --no-audit --no-fund --loglevel=error"}],
  "checks":   [{"name": "app-typecheck", "dir": "app", "cmd": "npm run typecheck"},
               {"name": "app-test", "dir": "app", "cmd": "npm run test"}],
  "suite":    {"dir": "app", "cmd": "npm run test"},
  "targeted": {"dir": "app", "test": "npx vitest run <files> --reporter=dot",
               "typecheck": "npm run typecheck"},
  "after_merge": [],
  "database": null,
  "app": {"dir": "app", "start": "npm run dev -- --port {port}",
          "url": "http://127.0.0.1:{port}/", "timeout": 180},
  "ci": {"ignore": ["Acceptance"], "timeout": 60}
}
```

`ci` is optional. `ignore` names pipelines, stages, jobs or tasks that fail by
design. `timeout` is how many minutes synthesis waits for the PR's pipelines
(60 by default).

`app` is optional, and `detect` never fills it in. Set it for a web app or an
API that a script can drive, and every unit is then checked in the running app.
The `{port}` placeholder (also available as `$APP_PORT` and `$PORT`) is the
worktree's own port, so units running in parallel never collide. The skill
waits until `url` answers.

- **First run:** `scripts/profile.py detect` drafts the profile from your
  files:
  - the base branch, from `origin/HEAD`;
  - one install per folder with a lockfile (npm, bun, pnpm or yarn);
  - build, typecheck, lint and test checks from the package scripts;
  - the full test suite, and the targeted test and typecheck commands. The
    test runner is found in workspace members too.
  - the prebuild steps a fresh worktree needs before typecheck or tests:
    shared workspace packages built to a gitignored folder (through turbo,
    nx, pnpm or lerna when you use one, `tsc -b` for project references, or
    one build per package in dependency order), and code generation
    (codegen scripts, prisma, graphql-codegen, buf, go generate, a Makefile
    `codegen` target). They run after the install and again after a merge,
    but only when the paths in their `when_changed`, or a lockfile, changed.
  - `other_packages`: folders with their own lockfile that the main suite
    doesn't reach (a bun app beside an npm workspace), checked with their own
    commands, with their suites added to the full suite.
  - `hotspots`: `single_owner` paths only one unit may change in a run (the
    shared packages and migrations folders), and `force_full` paths that make
    a unit run the full suite (those, plus lockfiles and test and TypeScript
    configs).
  - whether `.env` names a database.

  Python, Go, Rust and .NET projects get basic defaults. The orchestrator then
  corrects the draft from your AGENTS.md, CLAUDE.md and README: for example, a
  rule like "use bun, never npm" changes every command. You confirm the result
  in the approval table, prebuild steps and hotspots included, and correct
  any of it with `profile.py set` (for example
  `set . hotspots.single_owner '["db/migrations/**"]'`).
- **Later runs:** the confirmed profile is reused. If a lockfile, a package
  script or a prebuild input (workspace lists, `turbo.json`, `nx.json`,
  tsconfig references) changes, the profile is marked stale and shown to you
  again. Every field added in 0.23.0 is optional: an older profile gets its
  hotspots detected, and its steps run as they did.
- **How the commands are used:**
  - **Workers:** install with `install`, and run `targeted` after every change
    and `suite` once per unit.
  - **Synthesis:** runs every `checks` entry at once and `after_merge` after
    merging (prebuild and code generation; a step with `when_changed` only
    when its paths or a lockfile changed). Its changes are committed.
- **No tests:** a project whose rules forbid running tests (no `suite`, no
  `targeted.test`) gets instructions to match. Workers skip the full suite, the
  coder runs only typechecks, and test-based workflow steps are met by tracing
  each requirement to the code.
- **Editing:** edit the file by hand whenever you like. Every command is a plain
  string run from its `dir`, so any stack works.

No project's install, build or test commands, packages or folders are
written into the scripts or prompts. Without a profile file, the scripts run
what `profile.py detect` would draft for the repository. Only the test
database keeps its old defaults there (`lib-db.sh`): a per-worktree Postgres
database at `127.0.0.1:55432`, with that setup's grants. A profile's `database`
sets its own `host`, `port`, `container`, `test_prefix`, `test_suffix` and
grants SQL, and `branch_pattern` names the run's branches (see
`scripts/profile.py`).

### Lane, parallel or waves, chosen automatically

At the split, every unit gets a size and a `depends_on` list: the units whose
code it needs to build or test, each with a reason. `scripts/plan-waves.py`
sorts the units into waves. A wave holds the units whose dependencies are all
in earlier waves, and each wave runs whichever way is faster for it:

- **lane:** units take turns in one worktree on the run's branch. Nothing is
  installed twice and nothing is merged.
- **parallel:** each unit gets its own worktree, branched from the run's
  branch as the earlier waves left it. Synthesis merges and verifies the wave
  before the next one starts.

Independent units usually run in parallel, and a chain or a few small units
run as a lane; anything else becomes waves. For example, a chart kit and new
contract fields that three other units import make two parallel waves,
{1, 2} then {3, 4, 5}: about 450 minutes, against 670 as a lane.

The approval table shows each estimate and how far it can be trusted. Each
project learns its own unit times: a fixed cost measured from its installs and
test runs, plus minutes per item of each kind (finding, AC, bug, refactor).
Other projects count only when they use the same stack, and then only a
little. A new project starts **cold**: wide estimates, and nothing is ever
stopped for running over one. Budgets start to bite once its estimates are
measured and beat a plain median. Estimates are refreshed before each wave
from the units that finished, and you can see a parallel wave's progress
while it runs.

No parallel wave has more than 4 workers: 3 when one other run is active on
the machine, and 2 when more are. A larger group of independent units becomes
several waves in a row. Each worker brings a coder and up to four reviewers,
and Claude Code allows 20 subagents at once per session. Larger waves got
launches refused and stalled the machine's build queue.

Branches follow your repository's convention when its AGENTS.md or CLAUDE.md
states one, and `<type>/<slug>` otherwise.

### Models and agents

| Step | Model |
|---|---|
| Split and orchestration | your session's model |
| Code mapping during the split | Sonnet (`Explore`) |
| Holdout scenarios, from the prompt alone | Sonnet (`bmad-batch-scenario-writer`) |
| Worktree setup, install, build | scripts, no model |
| Worker: spec, verification, review triage | Opus (`bmad-batch-worker`) |
| Review layers | the worker's model, as bmad-build-auto requires |
| Code, from the spec | Haiku (`haiku-implementer`) |
| Synthesis: merge, fix, open the PR | Opus (`bmad-batch-synthesis`) |

- **Why Opus for the worker:** Sonnet workers skipped the review step in 31 of
  47 measured units, against 5 of 67 on Opus.
- **Cache:** the worker and synthesis agents keep a 1-hour prompt cache, so
  their context survives long installs and test suites. This needs Claude Code
  v2.1.248 or later.
- **Turn budgets:** each agent has a `maxTurns` budget (worker 300, coder 300,
  synthesis 400), so a stuck agent stops instead of running up the bill.
- **Agent names:** with the plugin, the agents are named
  `bmad-batch-build:<agent>`; with a copied install they are plain
  `<agent>`. The skill detects which one applies. To customise an agent, edit
  its copy in `.claude/agents/`.

### Speed: keeping waits off the critical path

- **Installs:** each worker starts its install in the background and plans
  while it runs.
- **Full test suite:** the worker starts it in the background as soon as the
  code is written, and runs the review alongside it.
- **One owner per check:**
  - the Haiku coder runs the targeted tests and typechecks;
  - the worker runs only the full suite, once;
  - only synthesis builds.
- **Bounded waits:** Claude Code stops any single command after 10 minutes. So
  everything that can take longer, such as a suite, a build or the final
  verify, runs through `bg.sh run` in the background. Agents wait with one
  `bg.sh wait` per call, which returns within 100 s (before the Bash tool moves a call to the background), never with loops,
  `timeout` or `sleep`.
- **Review fixes:** each fix round goes to a fresh coder in the foreground,
  so a worker never hands back while fixes are still landing.
- **No extra install for synthesis:** synthesis builds the run's branch in the
  first unit's worktree.
- **Scripts do the mechanical work:**
  - `merge-units.sh` handles merges, migration-number checks and reinstalls;
  - `ado_tickets.py` (Azure DevOps) or `gh_tickets.py` (GitHub) creates and
    links the tickets.

### Many runs on one machine

`scripts/heavy.sh` queues every heavy command across all sessions on the
machine: installs, builds, full test suites, typechecks and the final verify.
A command starts only when a slot and enough free RAM are available. Vitest is
capped at a quarter of the CPUs per suite.

| Variable | Default | Meaning |
|---|---|---|
| `BMAD_HEAVY_SLOTS` | CPU count | Commands allowed at once |
| `BMAD_HEAVY_FLOOR_MB` | 2048 | RAM to keep free |
| `BMAD_HEAVY_MAX_WAIT` | 1500 s | Real time a command waits before it starts anyway |
| `BMAD_HEAVY_TIMEOUT` | 2700 s | A command running longer is stopped, so a hung install can't block the machine |
| `BMAD_HEAVY_DIR` | `~/.cache/bmad-heavy` | Where the queue is recorded |

Each command reserves memory by kind unless `--mem` is given: about 1 GB for a
typecheck or lint, 1.5 GB for an install, and 2.5 GB for anything else.
Waiting commands check the queue every 10–14 seconds.

Inside one worktree, test commands (vitest, `bun test`, `npm test`, anything
with `--coverage`) also run one at a time. Parallel coders in a worktree share
its coverage folder and its private test database, so they used to overwrite
each other's lcov and trip over each other's rows.

An optional hook routes heavy commands that agents type without `heavy.sh`
through the queue. The skill never turns it on. To enable it, add this to
`.claude/settings.local.json`, using the path to your install:

```json
{
  "hooks": {
    "PreToolUse": [
      { "matcher": "^Bash$",
        "hooks": [{ "type": "command", "command": "python \"<skill dir>/scripts/heavy_hook.py\"" }] }
    ]
  }
}
```

It only rewrites `cd <worktree> && <install | build | full test | typecheck>`.
Any other command goes through your normal permission rules.

### What each run records

- **Gate:** `check-unit.sh` rejects a unit whose spec shows the workflow
  didn't run: no baseline revision (or one that is no commit on the branch),
  no intent contract, or no review pass. `gate_quality.py` then checks the
  work itself where the data exists: every triage finding has a disposition,
  every AC of the unit is named by a test the unit changed, and a fresh lcov
  covers at least 80% of the changed lines. You then choose to re-dispatch it, merge it marked unreviewed, or leave it
  out.
- **Preflight:** before anything is created, `check-test-env.sh` runs one
  trivial test through the queue. A broken test setup stops the run in
  seconds.
- **Cost and time:** `cost-report.py --record` writes the run's cost, time,
  cache use and review coverage, with the orchestrator's own cache writes and
  its re-writes after idle gaps apart (it has no 1-hour cache, so later steps
  such as the deploy check are cheaper in a new session). It adds one row per run to
  `~/.claude/bmad-batch-runs/runs.jsonl`, across all projects and with the
  machine's CPUs and RAM. It also sweeps up any run that wasn't recorded, and
  keeps gzipped logs, because Claude Code deletes transcripts after 30 days.
- **Journal:** `~/.claude/bmad-batch-runs/runs/<repo>/<slug>/<slug>-journal.md` records what
  happened, failures first:
  - units blocked at the gate;
  - agents that ran out of turns or had to be resumed;
  - commands that failed, including inside the queue, where an agent might
    never see the failure;
  - classifier denials, blocked calls and shell errors;
  - synthesis repairs;
  - the problems the agents report about the skill itself.

  The final summary shows it as "What happened".
- **Comparisons:** `runs-summary.py` compares runs by skill version, and
  `runs-summary.py --problems` lists the problems that recur across runs.
- **Sharing metrics:** nothing leaves your machine on its own. To share
  your runs with the skill's maintainer, run
  `python <skill>/scripts/metrics.py export`. It writes one JSON file of
  numbers: cost, time, tokens, workers, review and failure counts, skill
  version, CPUs and RAM, and how long each heavy command took. It holds no
  host name, paths, commands, branch names or PR links, and project names are
  hashed. `--include-text` adds the agents' reports about the skill, with
  paths, branches and project names replaced. Read the file, then send it.
  The maintainer runs `metrics.py import <file>...`, which merges every
  machine into `~/.claude/bmad-batch-runs/metrics/`; the fields are listed in
  `references/metrics.md`.
- **Dashboard:** `/bmad-batch-dashboard` (`/bmad-batch-build:bmad-batch-dashboard`
  from the plugin) records any runs not yet recorded, refreshes the dataset
  and opens one page of d3 charts: cost per run by role, wall time,
  problems from the journals, cost and time by skill version, heavy command
  times and failures, unit times by size, context per turn, and a table of
  runs. Filters for date range, project, machine and skill version. Files
  from other machines are added with
  `dashboard.py --import <file>...`. The page is
  `~/.claude/bmad-batch-runs/dashboard.html`; it holds its own data and needs
  the network only for d3. `install-skill.py` also copies the dashboard to
  `~/.claude/skills`, so it works in every project.
- **System map:** when `docs/architecture/system-map.md` exists, the split
  reads it, and `check-map.py` first checks that every path it names still
  exists.

### Requirements

- Git, bash (Git Bash on Windows), Python 3 and `uv`. The guard hook runs
  through bash and uses `python3`, `python` or `py`, whichever works.
- Linux, macOS or Windows. `setup.sh` prints a `MACHINE` line with what the
  machine-wide queue can measure: memory and CPU stalls from
  `/proc/pressure` on Linux, from `sysctl` (an approximation) on macOS, and
  not at all on Windows, where only CPU slots and free RAM are checked. A
  session with only PowerShell pipes each command to `scripts/ps-bash.sh` as
  a here-string, so no command needs re-quoting.
- BMAD: the first run installs `bmad-method` 6.12.0 into the project if it
  isn't there. An existing install is left alone. Set `BMAD_VERSION` to pin
  another release.
- Tickets and PR:
  - Azure DevOps tickets need the Azure CLI with the `azure-devops`
    extension and `az devops configure` defaults. GitHub issues need `gh`
    signed in (`gh auth login`) with write access to the repository. If
    ticket creation still fails after two re-runs, the run carries on: the
    run file says `TICKETS pending`, the PR says `Tickets: not linked (<why>)`,
    and the summary gives the `--link-only` command that creates what is
    missing and links it to the PR once the cause is fixed.
  - The PR opens on Azure DevOps (`az repos pr`) or GitHub (`gh pr`).

### Troubleshooting

- **"batch-build did not launch" or "agents are missing":** versions before
  0.12.5 stopped when the session hadn't loaded the run's agents (every
  first run after an npx install). Update; the run now goes ahead with
  general-purpose agents and the next session loads the real ones. Plugin
  versions before 0.10.7 didn't ship their agents at all.
- **A `SETUP blocked` line:** install what it names (Python 3.9+, or Node.js
  20+ for the BMAD install) and run the skill again.
- **No tickets:** they need an Azure DevOps remote and `az login`; setup says
  `TICKETS off (...)` with the reason, and the run carries on without them.
- **`npx skills add` finds no skills:** you have a version between 0.9.0 and
  0.10.3, whose SKILL.md header wasn't valid YAML. Update.
- **Commands wait for a long time:** check `~/.cache/bmad-heavy`.
  - `run.<pid>` files are commands holding a slot; `wait.*` files are queued
    commands.
  - A hung command now stops at `BMAD_HEAVY_TIMEOUT`.
- **A command in the profile is wrong:** edit
  `.claude/bmad-batch-project.json`, or delete it to have it detected again on
  the next run.

### For the maintainer: the improvement loop

This part only runs on a machine with `~/.claude/bmad-batch-runs/install/installs.json`.
Everyone else skips it.

1. **Draft:** after each run, the `bmad-batch-enhancer` agent reads the journal
   and the recurring problems. It drafts at most one fix to the skill in its own
   worktree of the source clone (`~/.claude/bmad-batch-runs/src/sip-of-cafe`).
   That fix must pass `scripts/self-test.sh`, which runs:
   - a syntax check of every script;
   - strict YAML parsing of SKILL.md and the agents;
   - the unit and layout tests;
   - a real Vitest run through the queue.
2. **Ship:** you reply "ship it". `scripts/ship-enhancement.sh <branch>` then:
   - takes a lock;
   - squashes the draft onto the latest `main` and sets the next version;
   - re-runs the self-test;
   - pushes;
   - installs the new version with `install-skill.py`.
3. **Install:** with the plugin installed at user scope, `install-skill.py`
   runs `claude plugin marketplace update` and `claude plugin update`, and
   copies nothing. The projects in `installs.json` are then only used by the
   self-test's Vitest run and for the `"legacy": true` flag: such a project,
   which used to run without a profile, gets one written by `setup.sh` on its
   next run (detected commands plus its old database defaults), shown to you
   for approval. It warns about a project that still has an old
   copy in `.claude/skills/`, because that copy loads alongside the plugin.
   Without the plugin, it copies the skill into every listed project, skipping
   one where a session ran the skill in the last 15 minutes (`--force`
   overrides that); `--copy` forces copying even when the plugin is
   installed. Start a new session after a ship to load the new version.
4. **Roll back:** a bad release is undone with
   `scripts/ship-enhancement.sh --rollback [<version>]` (the ship prints the
   exact command). It restores the plugin as the release before the current
   one (or `<version>`) left it, as a new, higher version, never rewriting
   history, then self-tests, pushes and installs it like a ship. A second
   rollback goes one release further back.

The decisions are logged in `~/.claude/bmad-batch-runs/enhance-log.md`, and
every ship and rollback in `~/.claude/bmad-batch-runs/releases.jsonl`: version,
commit, date, the user-scope plugin's version and the version copied into each
project in `installs.json`.

### Recent changes

- **0.15.2:** fixes from the sonar-zero-5 run (13.4 h for an estimated 6).
  - `plan-waves.py` prints a **Split** line for a unit with more than 50 items
    or a file over 2500 lines among others; the orchestrator splits it before
    approval. The run's slowest unit had 64 findings and a 6500-line file.
  - `verify.sh` exits 1 when a check fails (it printed `ok` with `apps.rc:2`),
    installs `apps/` when it has no `node_modules`, lints `apps/`, and runs the
    PR pipeline's count ratchets with their caps (`ci-ratchets.py`:
    `--max-warnings $(API_MAX_WARNINGS)` and the like).
  - Synthesis runs the changed Linux-only tests in a node container on a
    Windows host (`linux-tests.sh`), and waits for its reviewer.
  - `ci-status.py` puts the failed tests a build published (file, name,
    message, stack) at the top of the failure log.
  - `heavy.sh` runs one test command per worktree at a time.
  - The guard refuses another copy's scripts (an old plugin version, a
    backup, another project), a redirect to a file outside the worktree, and
    no longer refuses `rm -r ../x` that stays inside the worktree.
  - Every subagent prompt names the current `heavy.sh`, `bg.sh` and the new
    `lcov-gaps.py`, which reads vitest's and bun's lcov (CRLF, backslash
    paths, no branch data) and exits 2 on an empty one. Coders don't commit
    or call TaskStop; fix rounds hold at most about 15 findings.
  - Worktrees get the main checkout's untracked code graph
    (`graphify-out/graph.json`).
  - `bg.sh wait` returns within 100 s, under the Bash tool's 120 s default.
  - The orchestrator resumes a worker or synthesis that was handed back early
    instead of gating it.
  - Earlier drafts shipped with it: setup.sh checks the az sign-in with a
    token; heavy.sh runs every word of a command given as separate
    arguments; the handoff checks `apps/` files with bun inside `apps/`;
    `verify.sh --apps` runs the apps test suite.
- **0.15.0:** `bmad-batch-build-split`, the same batch build ending in one
  PR per unit (stacked where units depend on each other).
  - `split-prs.py` cuts the verified integration branch into per-unit PR
    branches and checks that together they hold exactly the integration
    branch; `split-prs.py stacks` shows the PR shape at the approval.
  - `ado_tickets.py` and `gh_tickets.py` take `--unit-pr`: the PR links and
    closes only its unit's task.
  - `references/split-prs.md` is the final synthesis's ending for this mode.
- **0.14.0:** safety guard and server pipelines.
  - Plugin hook `guard.py` blocks destructive actions by the run's agents
    (see "How it keeps quality up"). It also reads commands run through
    PowerShell, and was tested live in Claude Code.
  - `ci-status.py` reads the PR's validation pipelines and, after the merge,
    the deploy pipelines (Azure DevOps or GitHub), with the failed step's log.
  - Synthesis watches the PR's pipelines and fixes failures, re-queuing
    infrastructure failures once and fixing code failures in at most two
    rounds. The synthesis reply has a new `CI:` line.
  - New section 9: check the deploys after the merge, and open a follow-up
    fix PR for a failed one.
  - The profile has an optional `ci` key (`ignore`, `timeout`).
- **0.13.1:** shipping with the plugin installed updates the plugin
  (`claude plugin update`) and no longer copies the skill back into the
  projects in `installs.json`. Copies loaded alongside the plugin. A project
  still holding an old copy gets a warning.
- **0.13.0:** verification ideas from Lauren Tan's pstack, Stripe's Minions
  and Kiro (see "How it keeps quality up").
  - Check in the running app: the profile's optional `app`, `app-check.sh`,
    and a gate that requires a pass at the unit's final code.
  - Bug units (`Kind: bug`) must record a `RED:` and a `GREEN:` reproduction;
    their intents list the behaviour that must not change. The gate takes the
    new `--bug` flag.
  - A fresh reviewer checks the code synthesis wrote itself (`synthesis-diff.sh`),
    at most two rounds, before the PR opens. The synthesis reply has a new
    `REVIEW:` line.
  - Synthesis stops as `stuck` after two failed fix attempts instead of three.
  - Final synthesis proposes lint, type or test checks for review findings
    that recur (`review-findings.py`, `review-classes.md` per project). The
    synthesis reply has a new `RULES:` line, and the run report has a "Checks
    to add" section.
- **0.12.13:** fixes from user run reports.
  - A merge that a commit-msg hook refuses prints `REJECTED <branch>`
    (exit 5) instead of a false `CONFLICT`. The profile's optional
    `merge_message` (for example `chore(merge): {title}`) sets the message.
  - A project that tracks `_bmad` or `.claude/skills` in git no longer gets
    `_bmad/_bmad` or `.claude/skills/skills` in its worktrees. Only untracked
    files such as `config.user.toml` are copied in, and the tree stays clean.
  - Scripts print on a Windows cp1252 console without `UnicodeEncodeError`.
  - Each unit's build session is told: no heredoc scripts; a fix round always
    launches a new coder (this overrides step-04's re-engage); the diff file
    may stay in the system temp folder.
  - The cost report and dashboard count a worker's general-purpose coder as
    `implementer` (column `$impl`). It was counted as `reviewer`, which
    overstated review cost.
- **0.12.11:** tickets on GitHub. With a GitHub remote and `gh` signed in,
  the run creates a story issue and one sub-issue per unit (assigned to you,
  labelled `bmad-parallel-build`), reuses pasted issues, and writes the PR's
  `Work items:` line as `Closes #n` (or `Refs #n` when a unit was left out),
  as it does with Azure DevOps work items.
- **0.12.10:** every run's files are kept in one place,
  `~/.claude/bmad-batch-runs/runs/<project>/<slug>/` (the run file, plan,
  tickets, synthesis state, cost report and journal), instead of loose in each
  repository's `.claude/worktrees/_runs/`. `scripts/run_dir.py` creates and
  prints the folder; older runs are still read from `_runs/`.
- **0.12.9:** every question to the user is easier to read. Details go in
  the message; the dialog asks one short question per decision, with
  labelled options, the default first and a preview where it helps (the
  unit list on the split approval). Gate, preflight and stuck-synthesis
  questions now name their options.
- **0.12.8:** the plan says when a batch run isn't worth it. When the units
  form a chain, run at most 2 at once over 3 or more waves, or have no tests
  and run at most 3 at once, `plan-waves.py` prints an Advice line and the
  approval offers **Build directly** first: one session, one worktree from a
  fresh `origin/<base>`, one PR.
- **0.12.6:** `uv` is installed when missing; a new small project works on
  the first run: a `package.json`
  without a lockfile is detected (targeted tests run as `npm test -- <files>`),
  the profile is corrected with `profile.py set` instead of an edit Claude
  Code would ask about, and a repository without a remote branches from its
  local base and skips fetch and push.
- **0.12.5:**
  - `setup.sh` sets up a new project on its own; the run no longer stops
    when its agents aren't loaded yet (fallback to general-purpose agents);
  - commands are bash everywhere; a Windows session with only PowerShell
    runs them as `bash -c '...'`;
  - tickets and the PR follow the remote: Azure DevOps (organization and
    project read from the remote), GitHub, or a pushed branch.
- **0.12.3:** the `bmad-batch-dashboard` skill. Viewing it no longer counts
  as a run when the installer checks for active runs, and runs started as a
  plugin skill (`/bmad-batch-build:bmad-batch-build`) are now recorded.
- **0.12.2:** `metrics.py export` and `import`: an anonymised metrics file
  to share, and one dataset of every machine's runs for a dashboard.
- **0.12.1:** the Haiku coder reads a file before editing it.
- **0.12.0:**
  - parallel waves are capped at 4 workers, and fewer when other runs are
    active;
  - review fixes go to a fresh foreground coder;
  - long commands always run in the background through `bg.sh`;
  - projects without tests are handled;
  - workarounds for BMAD's missing `baseline_revision`, a gitignored
    `_bmad-output/` and the `:!_bmad-output` pathspec;
  - `verify.sh --no-test`;
  - queue memory estimates per kind of command;
  - exact skill versions are recorded per run;
  - a Windows-style project path (`D:\Projects\...`) no longer breaks the
    workers' pinned settings.
- **0.11.1:** workers may build when the intent or AGENTS.md requires it.
- **0.11.0:**
  - project profile: detected, refined from your docs, confirmed once, then
    used by every script;
  - installs skip projects with an active run.
- **0.10.7:**
  - the plugin ships its agents, and the skill checks them before reading the
    input;
  - installs and checks follow the lockfiles;
  - the queue's wait limit counts real time, and commands have a time limit;
  - branch names follow the repository;
  - the PR step works without a `create-pr` skill.
- **0.10.4–0.10.6:**
  - the SKILL.md header is valid YAML again, so `npx skills add` works;
  - drafts work in their own worktrees;
  - targeted checks no longer assume an `api/` folder.
- **0.10.0:** run journal and the improvement loop.
- **0.9.x:** dependency waves; Vitest worker limits fixed; preflight test
  check.
