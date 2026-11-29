# Schedule and tickets

Read when the intake is READY after the question round (SKILL.md section 1).
`<skill>`, `<root>`, `<runs>`, `<slug>`, `<base>`, `<run branch>` and
`<agents>` mean what SKILL.md says.

## Schedule the units

Decide it yourself from the units; don't ask. Write the plan file
`<runs>/<slug>-plan.json` from the intake:

```bash
python "<skill>/scripts/intake.py" to-plan "<runs>/<slug>-intake.md" "<runs>/<slug>-plan.json"
```

It writes each unit's id, title, size, risk, `depends_on` with the reasons,
`items`, `files` and ACs, in the format documented in
`<skill>/scripts/plan-waves.py`, and keeps the plan's other keys. Then run
plan-waves, adding `--busy` when the machine is busy and `--no-tests` when
the profile has no `suite` or the repository's instructions ban tests:

```bash
n=$(bash "<skill>/scripts/heavy.sh" --count); [ "$n" -ge $(( $(nproc) / 3 )) ] && b=--busy || b=
python "<skill>/scripts/plan-waves.py" "<runs>/<slug>-plan.json" $b [--no-tests] --root "<root>"
```

It ends with a **Set mode:** line, a ready-to-paste `intake.py set-mode`
command with the Mode line and the reason for it. Run it (one Bash call, the
command after `Set mode: `); it fills the intake's Mode decision. Every time
you change the units, run `to-plan`, `plan-waves.py` and the `Set mode`
command again.

When it prints a **Split** line, split that unit as the line says (by file or
by area, each part with its own unit line, ACs and ticket), in the intake,
then run the three commands again, before you show the split for approval.
Parts that edit the same file never run side by side, because they would
conflict at the merge: give each later part a `depends on` the one before, so
they run as a lane. A unit that is only one big file and cannot be cut
further stays one unit: show its Split line in the approval table with the
reason, instead of splitting it.

It also reads each unit's `files` and chains units that share one: the later
gets a `depends_on` on the earlier (a **Chained** line says so), because two
units editing one file cannot be merged side by side. Write the chain into
the intake's unit line too.

It schedules the units in rounds. A round holds up to 4 ready units (all their
dependencies are in earlier rounds), the unit with the longest chain of work
behind it first and then the longest unit, so units of similar length share a
wave and a short unit does not wait behind a long one. A wave's `Agent` calls
return together, so a unit cannot join a wave that is already running. Each
wave then runs as a lane or in parallel, whichever is faster for that wave by
more than a margin. The margin is 20 min, or 40 min on a busy machine, and a
tie goes to lane, because lane costs less and merges nothing. A parallel wave
is stretched by the queue for the machine: its suites wait for `heavy.sh` when
the workers together want more CPUs than there are. The script estimates
whole-run times for lane, parallel (only when no unit depends on another) and
waves, and picks the mode:

- **parallel:** one wave, run in parallel. No unit depends on another.
- **lane:** every wave runs as a lane: one unit, small units, or a chain.
- **waves:** anything else.

No parallel wave has more than 4 workers, 3 when one other run is active on
the machine and 2 when more are, and fewer when the free RAM can't hold that
many units; a larger group of independent units becomes several waves in a
row. A worker and its up to four reviewers hold 5 of Claude Code's 20
subagent slots (a lower `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` lowers the cap);
past the limit launches are refused. The script prints the cap it used.

Give every unit `items`, `touches` and its `kind` line: the estimate is
built from them. Each project has its own model (`scripts/estimate.py`): a
fixed cost per unit, measured from the repository's installs and suites, plus
minutes per item of the unit's kind; sizes S 50, M 100, L 160 without items.
Only this project's recorded units train it; projects with the same profile
stack give at most a weak prior. The **Mode** line names the estimate's state:

- **cold** (under 3 units measured here): p80 2.5x, the mode compares p80s,
  and budgets are notes only (`cut: false`): no estimate stops a unit.
- **warming:** budgets 1.25x wider; cuts only while the estimates don't lose
  to the project's median (`--accuracy`).
- **calibrated** (over 10 units and beating that median): full budgets, and
  the mode margin scales with the measured spread.

Show the p80 and the state with the estimate. The script also prints a
**Critical path** (the least the run can take), a **Straggler risk** line for
a unit that would dominate the run, and each unit's budget in the plan file
under `unit_estimates`. It writes the schedule back into the plan file and
prints the **Mode** line for the approval table. Recording the run keeps each
unit's minutes, kind, phases and estimate, so the model calibrates itself;
`python "<skill>/scripts/plan-waves.py" --accuracy` says how far off it was.
Why these numbers: `<skill>/RATIONALE.md`.

A worked example: units 1 (chart kit) and 2 (contract fields) are
independent, and units 3, 4 and 5 import both. That makes two parallel waves,
{1, 2} then {3, 4, 5}: about 450 min, against 670 min for lane.

**Is a batch run worth it?** Every unit pays a fixed cost (worktree, install,
spec, plan, coder, reviewers, gate), and every parallel wave pays a merge and a
verify. That only pays off when units really run side by side. When the work
is a chain, runs at most 2 units at once over 3 or more waves, or has no tests
to verify and runs at most 3 at once, one session that keeps the whole design
in view builds it faster, as does a run of 4 h or more whose units, built one
after another in one session, would take about as long. `plan-waves.py` then
prints an **Advice** line with the reasons. A run whose p80 is 6 h or more also
gets a **Long run** line: offer to run the first wave as a run of its own. Units that share hotspot files (navigation, store, registries,
generated route trees) and so all hang off one foundation unit are the usual
sign.

## Tickets

Only with `TICKETS ado` or `TICKETS gh` from setup; with `TICKETS off` the
run has no tickets and the table's ticket column says `off`.

On GitHub the same pattern uses issues: the story is an issue and each Task
is a sub-issue of it. Below, "User Story" and "Task" mean those issues, and
an existing issue's role follows the rule under "Pasted work items" in
`<skill>/references/intake.md`.

The house pattern on the board is a User Story, such as "Story 7.7 - ...", with
one Task per piece of work. The PR links to the story and its tasks. Map the
run onto that pattern, and **reuse what already exists**:

- **The story.**
  - An existing User Story among the inputs is the story for the units that
    came from it. Several existing stories are fine.
  - Units with no existing story share one new User Story for the run.
  - A transcript always gets one new story.
- **A unit's ticket.**
  - If the unit came from an existing Task or Bug, that item is its ticket. It
    is never edited or re-parented.
  - Otherwise a new Task is created under the unit's story.
- **Don't attach an Epic.** The user links stories to epics by hand.

A new story's title is a plain behaviour statement, like the board's existing
ones. Its description is a short HTML summary of the intake's Goal and the
list of units. A new Task's title is the unit title, and its description is
the unit's `intake.py unit` output as HTML. With `TICKETS gh`, write both
descriptions in Markdown instead.
