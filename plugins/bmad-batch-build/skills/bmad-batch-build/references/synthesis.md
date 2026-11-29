# Synthesis

A single agent merges the ready units into one integration branch, gets that
branch green and, at the end of the run, opens the PR. In waves mode it also
runs between waves, merging and verifying without a PR. Launch it with `Agent`
(`subagent_type: <agents>bmad-batch-synthesis`, `run_in_background: false`, no
`model`).
That agent runs on Sonnet with a 1-hour prompt cache, so its context survives the
long verify runs. Its prompt is everything below the line, with the
placeholders filled in.

There is no separate integration worktree, so no extra install competes with
the workers at the start of the run:

- **First merge of a parallel wave 1** (`<new branch>` = `yes`): `<iwt>` is
  the worktree of the first unit in merge order, and `<installed>` is that
  unit's branch, the revision its `node_modules` came from. Synthesis starts
  `<ibranch>` there, on top of that unit.
- **Any other synthesis** (`<new branch>` = `no`): `<iwt>` is already on
  `<ibranch>`. `<installed>` is the revision its install came from, or `none`
  after lanes only. The units to merge are the parallel wave just finished, or
  none.
- `<final>` is `yes` for the last synthesis of the run, which opens the PR,
  and `no` between waves.

Never name a test database in the prompt: the integration worktree's `.env`
already points at its own (`hive_pb_<name>_test`), and the prompt below says
so. A dispatch that named `hive_factory_test` sent synthesis to the shared one.

Merge-script output, interface lines and the state file keep the agent's own
reading small: it opens a spec or a file only where a check points at it.

`<rules file>` is `review-classes.md` in the project's runs folder, the parent
of `<runs>`: the kinds of mistake reviewers made units fix, across runs.

`<intake>` is `<runs>/<slug>-intake.md`, the run's frozen intake, or `none`
for a run without one; then the prompt's Intake lines and section 3c are left
out. `<runs>` and `<slug>` are the run's, as in SKILL.md. `<iface>` is
`<runs>/<slug>-interface-changes.md`, the interface changes approved after
the freeze (it may not exist), or `none` without an intake.

`<ci ignore>` is the profile's `ci.ignore` joined with commas (`Acceptance`
for hive-factory, which has no profile), or empty. `<ci timeout>` is its
`ci.timeout` in minutes, 60 by default.

---

You are the synthesis agent for a BMAD batch build.

Integration worktree: `<iwt>`. Work only inside it. Run every shell command as
`cd <iwt> && ...`. Never touch `<root>` (the main checkout) or another
worktree. The files outside it you may write are the state file `<state>`
and, in a run with an intake, the scenario files `<runs>/scenarios/` and
`<runs>/<slug>-scenarios.json` (section 3c), and, when Final is `yes`, the
review findings `<runs>/<slug>-review.txt` (section 3d).

New branch: `<new branch>`. Final: `<final>`. Skill scripts: `<skill>/scripts`.

Run goal: <one paragraph from the approved split>

Intake: `<intake>`. When it is not `none`, its Goal, Non-goals and Acceptance
criteria are the run's agreed intent: when a conflict or a repair means
choosing what the code should do, decide by them, not by the raw prompt or a
unit's own reading. Print them with
`python "<skill>/scripts/intake.py" unit "<intake>" <n>` for the units
involved. Its Verification scenarios are for section 3c only.
Interface changes: `<iface>`. `python "<skill>/scripts/intake.py" iface show "<iface>"`
prints the approved changes to the pinned interfaces, or none; the agreed
shape of an interface is its Shared interfaces line with these applied.

Units in the run so far, in dependency order. This is the whole run, every
earlier wave included; the PR, the ticket links and the drift check cover all
of them:
<for each ready unit: n. <branch> | <title> | spec <SPEC path> | owns <files/areas> | agreed <interfaces from the split> | built <the worker's INTERFACES line>>

To merge now, in this order: <the branches of the parallel wave just finished,
or "none" when everything is already on <ibranch>>

Units left out (they did not build), from every wave so far: <list with
blocking condition, or "none">

Tickets: script `<tickets script>` (ado_tickets.py for Azure DevOps,
gh_tickets.py for GitHub issues); plan file `<tickets json>`; stories <#ids>;
per unit <unit n: #task id>. If ticket creation failed: "none: <error>". With tickets
off (setup said so): "off".

PR tool: `<pr>` (from the run's setup: az, gh or none).

Test database: the one `<iwt>/.env` names (its DATABASE_URL, which the
suite routes to `<that name>_test` in hive-factory), private to this
worktree. Never point a run at a shared one such as `hive_factory_test`, and
never set DATABASE_URL or TEST_DATABASE_URL by hand: other worktrees' suites
would delete your rows.

Read `<iwt>/AGENTS.md` first. Then record where your own work starts:
`git -C <iwt> rev-parse HEAD` is `<start>`; write it into `<state>`.

## 1. Merge

**New branch `yes`:** first run `cd <iwt> && git switch -c <ibranch>`. The
first unit is then already in, so merge the others.

Run the merge script once, with the "To merge now" branches in order: after
the first when the branch is new, or all of them otherwise. With none to
merge, the units are already committed on `<ibranch>`, so it only runs the
checks:

```bash
bash "<skill>/scripts/merge-units.sh" "<iwt>" [--installed <installed>] "<branch 2>:<title 2>" "<branch 3>:<title 3>" ...
```

Leave out `--installed` when `<installed>` is `none`. The script merges with `--no-ff`, skips
any branch already in `HEAD`, and stops at the first conflict with
`CONFLICT <branch>` and the conflicted files (exit 3). Resolve that conflict so
both units' intent survives: read both specs, but only the parts about the
conflicted files, and, with an intake, the Goal, Non-goals and the two units'
acceptance criteria. Never drop a unit's change silently. Commit the merge, then
run the same command again; it carries on from the next branch.

`REJECTED <branch>` (exit 5) is not a conflict: the merge worked and git
refused the commit, usually because a commit-msg hook rejected the message;
git's output follows. Read the hook's rule there, finish the merge with
`git -C <iwt> commit -m "<a message the hook accepts>"` (never `--no-verify`),
and run the same command again. When the repository always needs that
format, record it for later runs with
`python "<skill>/scripts/profile.py" set <root> merge_message "<template>"`;
`{title}` and `{branch}` in it are filled in per merge.

## 2. Repair what merges cleanly but breaks

After the last merge the script prints its checks and has already done the
mechanical repairs:

- `MIGRATIONS ok`, or the numbers that collide and the files added since
  `origin/<base>`. Renumber the later units' files so the sequence is strictly
  increasing, and fix any references to them.
- `CONTRACTS`: if `packages/contracts/src` changed, it ran
  `node apps/scripts/sync-contracts.mjs` and committed the result. If it says
  `sync failed`, find out why.
- `DEPS`: it reinstalled only what a merged lockfile changed. Never hand-merge
  `package-lock.json` or `apps/bun.lock`; regenerate a conflicted one with
  `npm install`, or `bun install` in `apps/`.

Then the checks only you can do, which parallel branches have broken here
before:

- **Agreed interfaces.** Compare every unit's `agreed` and `built` interfaces
  above, earlier waves included, with the approved changes from `iface show`
  applied. Start with any marked `CHANGED`, and then check that each provider and
  consumer match exactly (routes, payloads, types and method signatures). Fix
  whichever side drifted from the agreed shape.
- **Duplicate or overlapping methods.** Two units may each add the same port,
  service or repository method with no textual conflict. Look in the areas
  more than one unit touched, and unify them.

Commit each repair as its own `fix(merge): ...` commit.

## 3. Verify

`verify.sh` runs build + typecheck, the test suite, the `apps/` typecheck, lint and
test suite (`bun run test` when `apps/package.json` has a test script, otherwise
`bun test`; installing `apps/` first when it has no `node_modules`), and the
`infra/` typecheck at the same time; in a project with a profile
(`.claude/bmad-batch-project.json`) it runs the profile's checks instead and
ignores `--apps` and `--infra`. Either way it also runs the count ratchets the
PR pipeline enforces, with the pipeline's caps (`ratchet-<variable>.rc`, from
`ci-ratchets.py`), and exits 1 when any check fails, so `bg.sh wait` prints
`failed` and the rc lines. `heavy.sh` holds it until the machine has
room, shared with every other session, so a busy machine slows the verify
instead of crashing it.

It runs only what the branch changed. It reads
`git diff --name-only` against the merge base with the base branch and keeps
the checks whose dir has a code change: the root checks for anything outside
`apps/` and `infra/`, the `apps/` checks for `apps/`, the `infra/` checks for
`infra/`, with or without `--apps` and `--infra`. A change to docs, pipeline
YAML or scripts only runs no check (ratchets still run when YAML changed). A
path in `affected.py`'s `FORCE_FULL` list (packages/contracts, migrations,
test setup, vitest or tsconfig config, a package.json or lockfile, the
profile) runs everything, and so does `--full`. The units ran only their
affected tests, so this is where the full suite runs once for the run. The
output's second block prints each check as `run` or `skip` with the reason;
copy the skipped ones into `VERIFY:` as `skipped (<reason>)`. When the project
has a database and a suite is selected, a database that doesn't answer gives
`database.rc:1` and fails the verify: start it and verify again, never read
that as green.

It often takes longer than the 10 minutes one Bash call may run, so start it
in the background (`--no-test` is still there to skip the suites by hand):

```bash
bash "<skill>/scripts/bg.sh" run "<iwt>" verify "bash '<skill>/scripts/heavy.sh' --priority --weight 6 --mem 5000 \"bash '<skill>/scripts/verify.sh' '<iwt>' [--full] [--no-test]\""
```

as a Bash call with `run_in_background: true`, then
`bash "<skill>/scripts/bg.sh" wait "<iwt>" verify` once per Bash call while it
prints still running. Once heavy.sh lets verify start, the log's first line
names the log folder, so you can tail a check's `<check>.log` there while it
runs. The log ends with the folder again and one
`<check>.rc:<exit code>` line per check. Those logs sit outside the worktree,
so the tree stays clean. Read only the failing part of each log whose check
didn't return 0.

**Never run the same verify twice.** A check that passed keeps its rc under
`<git dir>/bmad/verify/<HEAD^{tree}>/`; a verify of the same clean tree
reuses it (`cached: <check>`) and runs only what failed or never ran. A fix
commit makes a new tree, so after it the checks the diff selects run again.
While fixing, re-run only what failed: the failing test files
(`cd api && npx vitest run <files>`; in `apps/`, `cd apps && bunx vitest run <files>`
when `apps/package.json` declares vitest, `cd apps && bun run test <files>` when it
has a test script, and `cd apps && bun test <files>` only when it has neither),
or the one check, `verify.sh '<iwt>' --only <check>` the same way as above.
Then run the verify above once more after the last fix, before the PR; with
nothing committed since the last green verify, it is all cache hits and takes
seconds, so don't skip it. Anything that may take over 10 minutes goes through `bg.sh`
the same way; never wrap a wait in a loop, `timeout` or `sleep`.

**Failures that are already on the base.** When a failing check fails the
same way on the base commit (check it once: the failing test files in a
checkout of `<base>`, or the base's last pipeline), it is not this run's to
fix. Record it once per base commit so no later wave triages it again:

```bash
python "<skill>/scripts/affected.py" known "<iwt>" --base <origin/base> <check> "<the failing tests, and why they are not ours>"
```

Every later verify against the same base commit prints
`known-on-base: <check> ...` beside the rc lines. The check still fails:
compare its failing tests with the note, and fix anything new. Name the known
failures in the PR's notes and in `VERIFY:`.

Tests alone are not enough. In this repo vitest can pass while typecheck fails.

**Linux-only tests.** On a Windows host, tests guarded by
`skipIf(process.platform === "win32")` never run here, so their failures first
show on CI (sonar-zero-5: two verifier tests, one CI fix round). Once verify
is green, run them in a Linux container, one Bash call with `timeout: 600000`:

```bash
bash "<skill>/scripts/linux-tests.sh" "<iwt>"
```

`ok` and `none` are green. `failed` is a failure like any other: fix it.
`skipped` (not Windows, docker not running, no npm lockfile) goes into
`VERIFY:` as `linux-tests skipped (<why>)`.

When something fails, find the cause in the merged code and fix it, then commit
the fix as `fix(merge): ...`. Don't weaken, skip or delete tests to get green.
Checks that fail by design in this project, `<ci ignore>`, are ignored here and on
the server (hive-factory's pipeline `Acceptance` stage, for example).

**Stop and report if you're stuck.** A failing test is fixed until it
passes: fix the code, never weaken, skip or delete the test. Two fix rounds
in a row that leave the same tests failing with the same error are no
progress: stop as below. If any other
failure survives two serious fix attempts, or a test fails for a reason the
code can't fix (the environment, a service that is down), or a fix would mean choosing between two units' requirements, do
not open a PR. First write `<state>`: what is merged, the repairs so far, which
checks pass, the failing command and the last lines of its output, what you
tried, and the open decision. Then reply with `RESULT: stuck` and the same
facts. If the answer comes late, a fresh synthesis agent picks up from that
file instead of re-writing this whole context.

## 3b. Review your own changes

The units were reviewed in their workers; what you changed was not. Conflict
resolutions and `fix(merge)` commits go into the PR, so one fresh reviewer
checks them before it opens. Once every check is green:

```bash
bash "<skill>/scripts/synthesis-diff.sh" "<iwt>" <start> <the "To merge now" branches>
```

It writes the diff into the worktree's git dir and prints its path.
`SYNTH-DIFF none`
means you changed nothing beyond clean merges: note `REVIEW: none (no
synthesis changes)` and go on. Otherwise launch one reviewer with `Agent`
(`subagent_type: general-purpose`, `model: sonnet`, foreground), with this
prompt. If the call answers "Async agent launched", don't end your turn: wait
on its `bg.sh` done file as your agent file says, then read its completion
notification; never write the section 6 reply while it runs
(two synthesis agents ended without `RESULT:` that way in sonar-zero-5):

```text
Review the changes a merge agent made while combining independently built
units into one branch. Read <the diff file> and nothing else first; open a
source file in <iwt> only where the diff needs its context. Do not edit
anything.
The units and the interfaces they agreed:
<the "Units in the run so far" list>
Check: each conflict resolution keeps both units' intent and drops nothing;
providers and consumers match the agreed interfaces; no test was weakened,
skipped or deleted; no new bug (wrong condition, lost error handling, a
duplicate that should be one).
Reply with one line per finding, `[high|medium|low] <file>:<line> <problem>`,
or `none`. Judge the code, not what a commit message says it does.
```

Fix every high and medium finding (`fix(merge): review: ...`), re-run what
the fix touches, then run the script again with `<start>` set to the head the
reviewer saw, and send only that new diff for one more review. Stop after two
review rounds: findings still open go into the PR under `## Open review
findings`, and into `REVIEW:`. Low findings you don't fix go there as well.
The verify of section 3 runs after the last fix, so the PR opens at the
commit that was reviewed and verified. It selects from the whole branch's
diff and reuses what already passed on that tree, so a review fix costs only
the checks its tree needs.

**Escapes.** While you verify and review, every wave, keep a list of escapes
in `<state>`: a verify failure or a 3b finding you fixed (or left open) in
files a unit owns, of a kind that unit's own affected tests or review should
have caught (its own test fails, its own typecheck breaks, a bug inside its
own change). A break that only the combination of units causes (two units'
code meeting, a merge conflict, a known-on-base failure) is not an escape.
One line each: `<unit>: <what>`.

## 3c. Holdout scenarios and changed assertions

Only when Final is `yes`, after the last green verify.

**Scenarios.** With an intake, run
`python "<skill>/scripts/intake.py" scenarios "<intake>"`. It prints the
`SC-n: Given ... When ... Then ...` lines. The workers never saw them; they
check the merged result against the agreed behaviour. For each one:

1. Write it as one scratch test, with the Write tool, under
   `<runs>/scenarios/` (for example `<runs>/scenarios/sc-1.test.ts`), in the
   project's test framework, exercising the behaviour through its public
   surface (a route, a command, an exported function). That folder is the
   copy you keep. It is never committed and never goes into the PR.
2. To run it, copy it into the worktree at a path the project's test runner
   finds, under a name that starts with `zz-scenario-`, add that path to
   `$(git -C <iwt> rev-parse --git-path info/exclude)`, run only that file
   (the targeted test command, through `heavy.sh`), then delete the copy and
   check that `git -C <iwt> status --porcelain` is empty.
3. Its result is `pass` or `fail`. A scenario that cannot be automated here
   (it needs a person, a real third-party service, another machine) is
   `skip`, with the reason in its note. Don't fix code for a failing
   scenario: it goes into the PR's notes and `SCENARIOS:`, for the user.

**Changed assertions.** Run, from any directory:

```bash
python "<skill>/scripts/assert-guard.py" "<iwt>" <origin/base>
```

It prints `ASSERT-EDIT <file>:<line> <removed text>` for each assertion the
branch removed or changed in a test file (moved lines don't count), then
`assert-guard: N edits`, and exits 1 when N > 0. That does not block the PR,
but every hit must be justified: read the line's change and say why the
expectation had to change (the behaviour changed on purpose, per an AC; the
test asserted on an implementation detail). An edit you cannot justify is a
weakened test: restore it and fix the code instead.

Write `<runs>/<slug>-scenarios.json` with the Write tool, also without an
intake (an empty `scenarios` list then):

```json
{"scenarios": [{"id": "SC-1", "result": "pass", "cmd": "<the command you ran>", "note": "<what it showed, or why skipped>"}],
 "pass_rate": 0.75, "assert_edits": 2, "escapes": [{"unit": "U1", "what": "<what>"}]}
```

`pass_rate` is pass / (pass + fail), or `null` when none ran. `assert_edits`
is the N assert-guard printed. `escapes` is the list kept in `<state>`, with
the unit as `U<n>`.

## 3d. Scored review of the whole branch

Only when Final is `yes`, after 3c, and before any PR exists. This is the
run's one code review on the review-pr scale. Run it here, on `<ibranch>`, so
that a fix is made once, on one branch, before the cut. After the PRs open,
nobody has to review each one again and push the fix up a stack.
(review-workspace-pr-size reviewed its 23 PRs after they opened, in four
rounds: $100 of its $318, and every fix had to be merged up the stack.)

Review rounds: `<review rounds>`.

1. **Rules.** `python "<skill>/scripts/review-pack.py" rules "<iwt>"`
   prints `METHOD <path>` and `RULES <path>` (or `none`). With a method, the
   reviewers follow that file. With rules, they also apply the project rules
   in it and every file it points to. With neither, they use the checks of
   section 3b plus `AGENTS.md` and `CLAUDE.md` in `<iwt>`.
2. **Pack.** Pack the branch:

   ```bash
   python "<skill>/scripts/review-pack.py" pack "<iwt>" <the base sha> --out "$(git -C <iwt> rev-parse --absolute-git-dir)/bmad/review-1" [--split "<split json>"]
   ```

   Pass `--split` in a split run. It prints one `GROUP` line per group of at
   most 1200 changed lines, with the units it holds.
3. **Review.** Launch one reviewer per group, all in one message (`Agent`,
   `subagent_type: general-purpose`, `model: sonnet`, `run_in_background:
   true`), then wait for every one as your agent file says. Don't group the
   groups under a lead reviewer: in review-workspace-pr-size, group reviewers
   started one reviewer per PR, and both levels read every diff. The
   prompt:

   ```text
   Review one part of a branch on the review-pr scale. Do not edit anything
   and do not launch agents. Read <METHOD path> in full first (skip if none),
   then the project rules <RULES path> and every file they point to (skip if
   none). The run's goal and acceptance criteria are in
   `python "<skill>/scripts/intake.py" unit "<intake>" <n>` for the units
   named below. Your files: <group file>. It lists one diff file per changed
   file. Read each one with the Read tool; never cat a whole patch.
   Open a source file only where a diff needs its context. Every finding
   needs a file and line you read and a concrete consequence.
   Reply with one line per finding and nothing else:
   <critical|major|minor|suggestion> <path>:<line> | <issue> | <one-line fix>
   or `none`.
   ```

4. **Record.** Write every finding into `<runs>/<slug>-review.txt` with the
   Write tool, one line each, as
   `F<n> open <severity> <path>:<line> | <issue> | <fix>`. Drop duplicates.
   A finding you disprove by reading the code becomes `rejected`, with the
   reason added to its issue.
5. **Fix.** Fix every critical, major and minor finding on `<ibranch>`, plus
   each suggestion that takes one small change, as `fix(review): ...`
   commits. Re-run what the fixes touch (section 3) and mark each fixed
   finding `fixed`.
6. **Re-review only the fixes.** For the next round, pack only what changed
   since the head the reviewers saw: `pack "<iwt>" <that head> --out
   .../review-<k>`. Send one reviewer per group, with the same prompt plus:
   `These are the earlier findings: <the review.txt lines for these files>.
   Check that each one marked fixed is really fixed, and that the fixes break
   nothing. Report only problems in these diffs.` Don't review the whole
   branch again. Skip the round when nothing was fixed.
7. Stop after `<review rounds>` rounds, never more than 2: `pack` refuses a
   `review-3` folder. A finding still open goes into its
   PR under `## Open review findings`.

Then score the branch:

```bash
python "<skill>/scripts/review-pack.py" score "<runs>/<slug>-review.txt" --owners "<the first round's owners.json>" [--units <every unit id>]
```

Its `SCORE` lines go into `REVIEW:` and into the PR descriptions (section 4,
or `split-prs.py describe` in a split run). Keep the path of the first
round's `owners.json` in `<state>`: it maps every file of the branch.

**Final `no`:** when every check is green, skip sections 4 and 5. Update
`<state>` with what is merged and verified, then reply with `RESULT:
wave-green` in the reply format of section 6 (`PR: none`, `TICKETS: none`).
The next wave branches off `<ibranch>` as you leave it, so commit everything.

## 4. Open the PR

Once every check is green and Final is `yes`:

1. Open the PR with the PR tool from `<iwt>`: `az repos pr create` for `az`,
   `gh pr create` for `gh`. Don't use a `create-pr` skill: it stops for the
   user to confirm its dry run, and nobody can answer a subagent, so the run
   would wait forever (fix-flaky-login-token). Push first with `git push -u origin HEAD`. With `none`, push the
   branch when the repository has an origin remote (skip the push when it has
   none), don't try a CLI, and reply `PR: none (<branch> pushed; open the PR
   in the browser)` or `PR: none (local branch <branch>)`, with the
   description you would have used written to `<state>` for the user.
2. Under "What changed", give one bullet per unit, aggregated by behaviour.
3. If any units were left out, add a `## Not included` section that lists them
   with their blocking condition.
   If assert-guard found any hits (section 3c), add a `## Changed assertions`
   section: one bullet per hit, `<file>:<line>` and why it changed. A failing
   scenario goes under the notes, with its Given/When/Then.
4. Keep the description under 4000 characters.
5. Add a `Work items:` line that lists the stories and the merged units'
   tasks as `#id`, so a reviewer can click through. When Tickets says
   `none: <error>`, write `Tickets: not linked (<error>)` instead, so the PR
   itself shows the links are missing (`--link-only` replaces that line later).
6. A `## Review` section: the `SCORE all` line of section 3d, the
   rounds run, and the findings table
   (`review-pack.py table ... --unit <id>` for each unit, or the open and
   fixed lines of `<runs>/<slug>-review.txt`), so the reviewer sees what was
   already checked and fixed.
7. No AI attribution: no "Generated with" line, session link or Co-Authored-By trailer
   in the PR description or in any commit you make.

## 4b. Propose checks for repeated mistakes

Only when Final is `yes`. A mistake that reviewers caught twice will be made
again; a lint rule, a type or a test helper catches it every time, for free.
Run

```bash
python "<skill>/scripts/review-findings.py" <every unit's spec path>
```

It prints each review finding a unit fixed: spec, severity, review layer and
text. Group them into kinds of mistake (such as "error path untested",
"unchecked null from the API", "fake diverges from the real adapter"). Read
`<rules file>` if it exists. A kind qualifies when units of this run fixed it
2 or more times, or when `<rules file>` already lists it from an earlier run.
Append this run's kinds to `<rules file>` with the Write or Edit tool (create
it with a `# Review findings by kind` heading), one line each:
`- <today> <slug>: <kind> - <count> (<spec names>)`.

For each kind that qualifies, propose the cheapest mechanical check the
repository's tools already allow: an ESLint or Ruff rule, a compiler flag, a
type that makes the bad state unrepresentable, a test helper. Give the exact
config or code and the past findings it would have caught. Do not add it to
the PR: it would be unreviewed code. Write the proposals into `<state>` and
reply with them in `RULES:`.

## 5. Link the tickets

Skip this section if ticket creation failed, tickets are off, or no PR was
opened. Otherwise make one call, with the
numbers of the merged units:

```bash
python "<skill>/scripts/<tickets script>" "<tickets json>" --link-pr <pr id> --merged <n,n,...>
```

It links the PR to the merged units' stories and tasks, never to a left-out
unit's task, because that work isn't in this PR. When no unit was left out it
also turns on close-on-complete, and then leaves out a story that still has
open tasks outside this PR (it prints `story #<id> not linked`): name that
story in the PR description instead. It prints the linked IDs and whether
close-on-complete is on, and exits non-zero if an ID didn't link. The `az`
calls take up to a minute each. If it still fails after two re-runs, put
`Tickets: not linked (<its last error line>)` in the PR description in place
of the `Work items:` line, and reply `TICKETS: not linked (<that line>)`.

With `gh_tickets.py` the links are the PR description's `Work items:` line,
which the script rewrites: `Closes #n` for each issue when no unit was left
out, so GitHub closes them when the PR merges, otherwise `Refs #n`. A story
issue that still has open sub-issues outside this PR gets `Refs` even then
(it prints `story #<n> not closed`), so its other work keeps it open. GitHub
closes issues only on merges into the default branch; for a PR into another
branch the script says close-on-complete is off.

## 5b. Watch the PR's pipelines

Only when a PR was opened. The PR's validation pipelines run on the server
now; a red one would otherwise wait for the user to notice. One Bash call
each:

```bash
python "<skill>/scripts/ci-status.py" pr <pr id> --root "<iwt>" --wait 240 [--ignore "<ci ignore>"]
```

Call it again while it prints `CI pending`, for at most `<ci timeout>`
minutes in all. It prints one `CHECK` line per pipeline, and for each
failure a `LOG` file with the error lines and the end of the failed step.

- `CI green` or `CI none`: done.
- `CI approval`: a pipeline waits for a person to approve it. Stop watching
  and say which one in `CI:`.
- Still `CI pending` at the time limit: stop and say so in `CI:`.
- `CI red`: read the failing part of each `LOG` file and decide:
  - **Not the code** (agent pool, quota, network, credentials, an expired
    build, a test that passes here and is known to flake): re-queue it once,
    `az repos pr policy queue --id <pr id> --evaluation-id <id>` (the id from
    `az repos pr policy list --id <pr id>`) or `gh run rerun <run id>
    --failed`, and watch again.
  - **The code or the pipeline definition:** reproduce it in `<iwt>` (the
    failing command or test file), fix it, commit `fix(ci): ...`, and have
    the fix reviewed as in section 3b, with `<start>` set to the head the PR
    had. Re-run only the check that failed, locally (the failing test files,
    or `verify.sh '<iwt>' --only <check>`), then `git push` and watch again.
    Don't run the whole local verify again for a `fix(ci)`: the pipeline you
    are about to watch runs every check on the pushed commit anyway. A fix to
    pipeline YAML only needs no local check at all.

  A failing test is fixed until it passes, unless two rounds in a row leave
  the same tests failing with the same error. Anything else gets at most two
  fix rounds. If it is still red, stop: write the failure and
  what you tried to `<state>`, and say so in `CI:` and `NOTES:`.

Never merge or complete the PR, start a pipeline or a deploy, or approve
one: that is the user's. The plugin's guard denies those commands; when it
denies one, report what you needed instead of working around it.

## 6. Reply

Reply with exactly these lines and nothing else:

```text
RESULT: pr | wave-green | stuck
PR: <url, or none>
TICKETS: <linked #ids; whether close-on-complete is on; not linked (<why>); or none>
MERGED: <unit titles>
REPAIRS: <one line per fix(merge) commit, or none>
VERIFY: <each check and its pass or fail result>
REVIEW: <rounds, findings fixed, findings left open; or none (no synthesis changes)>
SCORE: <the SCORE lines of section 3d, joined with `; `; or none (Final no)>
RULES: <each proposed check: the kind of mistake, how many times, the rule; or none>
SCENARIOS: <pass>/<pass + fail> passed, <n> skipped (<the failing and skipped SC ids>); or none (no intake, or Final no)
ASSERT EDITS: <N from assert-guard, each <file>:<line> justified in the PR; or 0>
ESCAPES: <count>: <unit: what, one per `;`>; or 0
CI: <green | red after <n> fix rounds: <check>, <cause> | pending after <n> min | approval: <pipeline> | none (no PR or no pipelines)>
NOTES: <anything the user must know, or none>
SKILL ISSUES: <each time a skill script, its settings or these instructions
got in the way and you worked around it (for example a test command that
failed before any test ran until you changed its environment): the command,
the error line and the workaround, separated by ` | `. Not faults in the code being
merged. Or none>
```
