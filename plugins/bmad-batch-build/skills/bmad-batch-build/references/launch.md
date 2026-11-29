# Launch and run the waves

Read after the freeze, before anything is created (SKILL.md sections 4 and 5).
`<skill>`, `<root>`, `<runs>`, `<slug>`, `<base>`, `<run branch>` and
`<agents>` mean what SKILL.md says.

## 4. Launch

The run's integration branch is `<ibranch>` = `<run branch>`. Its
worktree `<iwt>` is the first worktree that holds it:

- When wave 1 is a lane, `<iwt>` is `<root>/.claude/worktrees/<slug>`, which
  the first unit's worker prepares on `<ibranch>`.
- When wave 1 is parallel, `<iwt>` is the first unit's worktree. Synthesis
  creates `<ibranch>` there when it merges wave 1. Plain parallel mode is this
  case with one wave.

There is never a separate integration worktree, so no extra install competes
with the workers.

Before any ticket or worktree is created, the intake must be frozen as
approved:

```bash
python "<skill>/scripts/intake.py" verify "<runs>/<slug>-intake.md"
```

It must print `FROZEN ok`. On `NOT FROZEN` the approval never froze it: go
back to section 1, Step 5. On `FROZEN changed` the approved text was edited:
create nothing; show the user the change and ask whether to restore the
approved intake or approve the new one (a real failure, so it may ask).

0. Preflight, in one Bash call, before anything is created:
   `bash "<skill>/scripts/preflight.sh" "<root>"`. It checks Docker and the
   test database's Postgres only when the project gets per-worktree test
   databases, and prints `skip` with the reason otherwise; pass a `postgres
   skip` line that says the suite may need the database on to the user. If
   Docker or Postgres is `DOWN`, notify and ask `Docker is down. Start it,
   then check again?` (or Postgres, or both in one sentence), with **Check
   again (Recommended)**, "I started it; run the check again", and **Stop**,
   "End the run; nothing was created yet". Check again before launching, and
   ask again while it is still down.
   `vitest BROKEN` means the limits the skill's scripts set stop Vitest from
   starting at all, so every unit's tests would fail before running. Do not
   launch: tell the user the error line; it is a fault in the skill, not in
   the project.
1. Fetch once with `git -C "<root>" fetch origin <base> --quiet`. Concurrent
   fetches into one `.git` race on `FETCH_HEAD`, which is why the scripts never
   fetch. Then make the run's template test database, once, in the
   foreground: `bash "<skill>/scripts/db-template.sh" "<root>" "<slug>"`. It
   prints `DB-TEMPLATE <template>`, which every worker's step 0a passes as
   `--db-template <template>`, or `DB-TEMPLATE none: <why>` (no database, no
   migrate command, a main checkout ahead of the base, Postgres down), after
   which the workers leave the flag out and fall back. Record the line in the
   run file. It never blocks the run.
2. In **one message**, send all of the following:
   - **The tickets** (skip with `TICKETS off`): write `<runs>/<slug>-tickets.json`
     in the format documented in `<skill>/scripts/<tickets script>`. Then make
     one Bash call with `run_in_background: true` and a long timeout:
     `python "<skill>/scripts/<tickets script>" "<runs>/<slug>-tickets.json"`.
     The IDs are written back into that file. If the call fails, re-run it, at most twice;
     it creates only what is still missing. If it still fails, write
     `TICKETS pending: <its last error line>` into the run file and carry on
     with the build (step 8 reconciles it). Tickets never block the code.
   - **Wave 1's workers:** one foreground `Agent` call per unit for a parallel
     wave, or the first unit's worker for a lane wave, using the prompts in
     `<skill>/references/worker.md`. Each worker runs `bmad-build-auto`, which
     starts its own review subagents, so the calls must stay in the foreground.
     Fill every worker's prompt, each lane unit's included, from the intake,
     with `<intake>` = `<runs>/<slug>-intake.md`, `<iface>` =
     `<runs>/<slug>-interface-changes.md` and `<n>` the unit's plan id (`1`
     for `U1`):
     - the lines `Unit: <n>`, `Size: <size>`, `Planner: <planner>` (the
       unit's `planner` in the plan file's `unit_estimates`), `Risk: <risk>` (the unit's
       risk in the intake), `Intake: <intake>` and
       `Interface changes: <iface>`;
     - in step 0a, `--intake "<intake>" --unit <n> --iface "<iface>"` on
       `prepare-worktree.sh`. A later lane unit skips step 0, so its own
       `Unit:` line is what tells it which unit it is;
     - as the intent, the output of
       `python "<skill>/scripts/intake.py" unit "<intake>" <n>`, word for
       word (after the lane line and the "Already on the branch" list, when
       `references/worker.md` adds them).
     Never paste the source prompt or the verification scenarios into a
     worker's prompt.

The ticket call finishes long before the workers; its notification may arrive
while they run. Just note it.

Each worktree gets its own `.env` that points at a private test database
(named from the profile's `database.test_prefix`; see `profile.py`), cloned
from the template (or, when that failed, created and migrated by the test
setup). Workers and synthesis then run the DB suites side by side without
deleting each other's rows. Never `cd` your own shell into a worktree.

## 5. Run the waves

Work through the waves in order. Within a wave:

- **Parallel wave:** all its `Agent` calls go in one message and return
  together. Record each worker's reply in the run file, its `INTERFACES` line
  included: synthesis checks those against the intake's Shared interfaces and
  the interface broadcast (`intake.py iface show
  "<runs>/<slug>-interface-changes.md"`), where a worker that had to change
  an agreed interface recorded it. Copy every
  `SKILL ISSUES` entry other than `none`, from workers and synthesis alike, to
  its own run-file line `SKILL ISSUE: <unit or synthesis>: <entry>`; step 8
  records them for fixing the skill. Then gate
  every unit (section 6) against the wave's base.
- **Lane wave:** send one worker at a time in `<iwt>`, with the lane prompt.
  When a worker returns, record its reply and gate its unit straight away
  (section 6, with its base) before sending the next.

A wave's **base** is where its units start. For wave 1 that is `origin/<base>`.
For a later wave it is `<ibranch>` as the previous wave left it: record
`git -C <iwt> rev-parse HEAD` when the wave starts. Workers in a later
parallel wave prepare their worktree from that base (`--base <ibranch>` in
their step 0). Workers in any later wave get the "Already on the branch" list:
each earlier unit's title, spec path and `INTERFACES` line.

**Between waves.** Synthesis (section 7) runs with `<final>` = `no` after a
parallel wave, to merge it, and before a parallel wave, so that the wave
branches off a verified base. It merges what there is to merge, verifies
`<ibranch>` and replies `RESULT: wave-green`. One synthesis covers both cases
when a parallel wave follows another. Between two lane waves the unit gates
are enough, as in a plain lane run. If the wave synthesis replies `stuck`,
ask as section 7 describes before starting the next wave.

Before each wave after the first, re-estimate the units still to run from
the ones that finished, in one Bash call:
`python "<skill>/scripts/plan-waves.py" --recalibrate "<runs>/<slug>-plan.json" <next wave> <unit>=<minutes> ...`,
each finished unit with the minutes from its send time to its gate. It keeps
the waves and the mode, and gives the next wave's prompts new budgets.

After the last wave, run the final synthesis (`<final>` = `yes`), which opens
the PR.

**Stragglers.** Every unit has a budget in the plan file (`unit_estimates`). Write
the UTC time each worker is sent into the run file. Every worker writes
heartbeats beside the plan file (its `Plan:` line). With fork mode on, your
`Agent` calls return at once, so watch the running wave: start one Bash call
with `run_in_background: true`:
`python "<skill>/scripts/straggler.py" watch "<runs>/<slug>-plan.json"`.
It returns within 20 min, at the first new Slow, Straggler or Silent line or
when the wave is done; act on its lines and start it again while units still
run. With fork mode off, a wave's `Agent` calls block you until they all
return, so the worker's own rule applies (`references/worker.md`: past its
budget it starts no new fix round and lists what is left under
`REMAINING:`); there, in a lane, and whenever you resume a handed-back worker, run
`python "<skill>/scripts/straggler.py" "<runs>/<slug>-plan.json" <unit>=<minutes
since it was sent>`. A **Slow** line is only a note in the run file; a cold
project's units (`cut: false`) only ever get Slow lines. A **Silent** line
(no heartbeat for an hour) means look at that worktree's `bg.sh` logs before
deciding anything. After a **Straggler** line (exit 1), tell that worker with `SendMessage`: "Budget
reached: finish the round you are in, start no other, and reply with what is
left under REMAINING." A reply whose `REMAINING:` is not `none` is not a failed
unit: gate it as usual, then add the remaining items to the plan file as a new
unit (`items`, `files`, `depends_on` the finished unit, and the finished
unit's `risk` and `acs`), run `plan-waves.py` again, and build it in a later
wave, with the finished unit's `intake.py unit` output plus the remaining
items as its intent. Record it with `intake.py amend` (`--reason "straggler
remainder"`). It is inside the scope the user approved; list it in the final
message.

**Turn budgets.** Each agent has a `maxTurns` budget in its agent file: worker
300, Haiku coder 300, synthesis 400, about twice the longest run that
finished. A budget stops a stuck agent; it isn't meant to be hit. A worker
reply without its `SPEC:`/`STATUS:` lines means the worker ran out. Gate the
unit anyway, because its branch may hold usable commits, and record "turn
budget" as the reason. Section 6 then decides what happens next.

**Background agents and early hand-backs.** With fork mode on (setup's
`FORK on`), Claude Code starts every subagent in the background, so your
`Agent` calls answer "Async agent launched" and each worker's and synthesis's
reply arrives as its own task notification. For you that is fine: end your
turn and wait for those notifications; never poll for them. For a worker or
synthesis it is not, because a subagent that ends its turn is handed back.
So they never end their turn while an agent they launched still runs: they
wait on a `bg.sh expect`/`done`/`wait` file instead (`references/worker.md`
step 2, and the synthesis agent file). A hand-back should now be rare.
When one still comes (a reply that says `blocked` or `in progress` because a
coder or reviewer it launched is still running, or a synthesis reply without
a `RESULT:` line), it is not a failed unit. Don't gate it and don't ask the
user: wait for the notifications of the agents it says are still running,
then continue it with `SendMessage`, giving it their reports word for word
and what it still has to do, and wait again. Gate only a reply that says
`done` or `ready`, or one that names a real blocking condition. Note each
resume in the run file as `RESUME: <unit or synthesis>: <why>`; the journal
counts them. Resume one agent at most twice: a third hand-back is a failure,
gated as `NOT READY` (a worker) or handled as `stuck` (synthesis).
