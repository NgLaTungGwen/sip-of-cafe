# Approval and freeze

Read once the schedule is set, before asking for approval (SKILL.md, Step
4). `<skill>`, `<root>`, `<runs>`, `<slug>`, `<base>`, `<run branch>` and
`<agents>` mean what SKILL.md says.

## Step 4. The single approval

The user approves on the plan page ("Asking for approval: the plan page"
below), which shows everything listed here. The chat message and
`AskUserQuestion` are the fallback when the page can't be used.

**The intake summary:** the Goal, the Non-goals, the units table, the Mode
line and the Open risks, plus the Assumptions the question round applied by
default.

The units table has these columns: unit, ticket (`#id` reused, or `new
Task`), size, risk, owns (its touches), interfaces (what it provides or
consumes, from Shared interfaces), the ACs it delivers in brief, and **depends
on** (unit ids and the reason, or `-`). Above the table, give the story or
stories (`#id` reused, or `new User Story: <title>`). Approving also approves
creating the new tickets. Mark bug units with `(bug)` after their title.

Under it, paste the **Mode** line that `plan-waves.py` printed: the chosen
mode, every estimate with its p80, the wave order and the dependencies, for
example
`Mode: waves (≈450 min, p80 ≈720 min; lane ≈670 min, parallel not possible, waves ≈450 min). Order: {1,2} → {3,4,5}.`
Paste its **Critical path**, **Straggler risk**, **Chained**, **Long run** and
**Planner** lines with it, when it printed them. A **Planner** line appears only
when the project profile sets `"sonnet_planner": true` (off by default; turn it
on with `profile.py set "<root>" sonnet_planner true`): S units of low risk
then plan on Sonnet instead of Opus, a trial to compare in the dashboard
("Planner (Sonnet)"). This is information, not a question. The
user can still change the schedule, or a dependency, by choosing "adjust".
Write the same line into the run file. The plan file keeps the sizes and the
waves.

Combining tasks is the one way the split loses parallelism. If you put more
than one input task into a single unit, add a **Combined** line under the table
for each such unit: name the tasks and give the reason (a shared file, or an
interface that can't be fixed in advance). The user can then ask for a
different cut.

When `plan-waves.py` printed an **Advice** line, put it above the table and
offer **Build directly (Recommended)** as the first option, ahead of approve,
adjust and cancel. Building directly means:

- run `intake.py freeze` as below, then no synthesis agent;
- run section 2 (launch) with every unit in **one lane**, in dependency
  order, whatever mode the plan chose: `<iwt>` is
  `<root>/.claude/worktrees/<slug>` on `<run branch>` from `origin/<base>`
  (never the local `<base>`, which may be stale). Dispatch one
  `<agents>bmad-batch-worker` per unit, one at a time, with the lane prompts
  of `<skill>/references/worker.md` ("Lane mode"), and gate each unit as
  section 4 says;
- **the units keep the run's models.** Each worker runs on Sonnet, its
  planner on Opus, its coder on Haiku and its reviews on Sonnet, exactly as
  in a batch run. Never build or review a unit in this session, and never
  launch a subagent for one without a run agent type or a `model`: either
  runs the whole build on this session's model. The guard (section 6,
  "Safety guard") denies such an `Agent` call when its prompt names a batch
  worktree;
- after the last gate, verify `<iwt>` once, in the background, as
  `<skill>/references/synthesis.md` section 3 does, and check the intake's
  acceptance criteria and verification scenarios; then open one PR as
  section 4 of `synthesis.md` describes, link the tickets as section 5 of
  `synthesis.md` does unless `TICKETS off`, and report as in section 6.

Approving it still approves the new tickets.

Otherwise the choice is approve, adjust or cancel. With it, the **gate
policy** is asked once (on the page with `--gate`; in the fallback, in the same
`AskUserQuestion` call) (skip it for a single unit, or
when every unit is in one lane): `If a unit nothing depends on fails its gate,
what then?`, with **Fix it, then leave it out (Recommended)**, "A
worker fixes what the gate found, keeping its commits, up to twice; if it is
still not ready, its task stays open and out of the PR", **Merge unverified**, "Keep its code when it failed only on
review traces, the reproduction or the app check; the PR marks it", and **Ask
me**, "Stop and ask about each failed unit". Write the answer into the run file
as `Gate policy: <option>`. The open questions were settled in Step 3, so this
call holds no other question.

**Adjust** is the one way back: change the intake (it is not frozen yet), run
`check`, `to-plan`, `plan-waves.py` and the `Set mode` command again, and ask
again. Iterate until the user approves. The approval waits for a real answer
("How to ask" in SKILL.md). **Cancel** ends the run: record it (section 6).

### Asking for approval: the plan page

The user reviews the plan as a web page with C4 diagrams. They can comment on
any section, AC or unit, and they choose there. Build the page once the Mode
line is set:

```bash
python "<skill>/scripts/plan-review.py" render "<runs>/<slug>-intake.md" --out "<runs>/<slug>-plan.html" --plan "<runs>/<slug>-plan.json" [--gate] [--note "<runs>/<slug>-plan-note.txt"]
```

`--gate` adds the gate-policy choice (leave it out for a single unit, or when
every unit is in one lane). The plan's Advice puts **Build directly** first.
Then serve it, as a Bash call with `run_in_background: true`:

```bash
python "<skill>/scripts/plan-review.py" serve "<runs>/<slug>-plan.html" --result "<runs>/<slug>-plan-review.json" --run "<runs>/<slug>.md" --open
```

It opens the browser and writes the page's URL to `<runs>/<slug>-plan.html.url`.
Read that file, and send a short message: the URL, the story line, the unit
count, the Mode line and the run facts (worktree, branch, base commit,
whether anything is pushed or written to the tracker). Leave the full table
and diagrams to the page. Send a `PushNotification` that the plan is waiting,
then end your turn. The server's exit wakes you, and its output is the
answer:

- `DECISION approve`: the comments, if any, are small changes. Write each
  into the intake (Assumptions, an AC's wording), run `check`, and go on to
  the freeze. A comment that changes a unit, an AC, a dependency or an
  interface makes it `adjust` instead.
- `DECISION adjust`: apply every comment to the intake, then run `check`,
  `to-plan`, `plan-waves.py` and `set-mode` again. Write one line per comment
  into `<runs>/<slug>-plan-note.txt`, saying what you changed or why you
  didn't. Render with `--note` and serve again.
- `DECISION build-directly` and `DECISION cancel`: as below.
- `GATE <option>`: write `Gate policy: <option>` into the run file.
- `TIMEOUT` (4 hours with no answer): ask once with `AskUserQuestion` as
  below. Without an answer, stop and record the run.

When the user answers in the chat instead (they type "approve", or paste the
`DECISION` lines the page copied when it couldn't reach the server), stop the
server with `TaskStop` and use that answer. When the page can't be opened at
all (a cloud session, or no browser), ask with `AskUserQuestion`.

### Asking for approval in the chat

The fallback, when the page can't be used. Follow "How to ask" in SKILL.md:

- **The message holds the plan**: the intake summary, the story line, the
  table, the Mode line, any Advice, Combined, map and "Project commands"
  lines, the intake's path, and the run facts (worktree, branch, base commit,
  and whether anything is pushed, opened as a PR or written to the ticket
  tracker).
- **The approval question** gives the counts, for example `Approve the split:
  2 units in one lane, about 230 min?`. Options: Approve, Adjust, Cancel,
  with **Build directly** first instead when there is Advice. A correction to
  the project commands comes in through Adjust or the free-text answer.
- **The Approve option's `preview`** has one line per unit, `<id>  <size>
  <risk>  <title>` plus `after <ids>` when it depends on another, then the
  Mode line.

For the run in the example above, the question round (Step 3) and the
approval would be:

```text
Round   Q1  [Migration]  The LiveCounts migration is not merged yet. Edit it or add a new one?
            Edit in place (Recommended) | Add a new migration
Approval Q1 [Split]      Approve the split: 2 units in one lane, about 230 min?
            Approve (Recommended) | Adjust | Cancel
            preview of Approve:
              U1  L  high  Count ids, metrics handler, nullable totals, migration
              U2  S  low   Visitor flow endpoints, 24 h cutoff        after U1
              Mode: lane (≈230 min). Order: 1 → 2.
```

(Both units are in one lane, so the approval has no gate-policy question. A
run with independent units adds it as one more question:
`Q2  [Gate]  If a unit nothing depends on fails its gate, what then?`.)

## Step 5. Freeze

On approval (Approve or Build directly):

```bash
python "<skill>/scripts/intake.py" freeze "<runs>/<slug>-intake.md"
```

It requires `READY`, hashes everything above `## Changes after approval` into
`<slug>-intake.md.sha256`, writes `INTAKE approved` into the run file and makes
the intake read-only. It runs once; a second freeze is refused. From here on
change the intake only with

```bash
python "<skill>/scripts/intake.py" amend "<runs>/<slug>-intake.md" --reason "<why>" --text "<what changed>"
```

which appends a dated line under Changes after approval and leaves the frozen
part, and its hash, as approved. Never Write or Edit the intake after the
freeze: `intake.py verify` then prints `FROZEN changed`.

**After approval** run to the end without asking, except for the real failures
that "How to ask" in SKILL.md names: a blocked or `blocked-interface` unit, a
failed unit that later units build on (section 4), a failed unit under **Ask
me**, a destructive or irreversible decision, and a stuck synthesis (section
7). Never ask to
clarify a requirement: decide it from the intake, and record a change the run
must make anyway with `amend`.
