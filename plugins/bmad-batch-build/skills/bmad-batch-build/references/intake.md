# Intake: draft, readiness, questions

Read when the run reaches SKILL.md section 1, before the draft. `<skill>`,
`<root>`, `<runs>`, `<slug>`, `<base>`, `<run branch>` and `<agents>` mean
what SKILL.md says.

## Step 1. Draft

**Read the input.** The user provides one of two things:

- **A meeting transcript.** Extract the decisions and action items that ask for
  a code change. Ignore discussion that didn't end in a decision. Note anything
  ambiguous as an open question for Step 3.
- **Pasted work items.** These are already analysed. Treat each item's title,
  description and acceptance criteria as the requirement. If an item carries an
  ADO ID (`#1234`, `1234` or a work item URL), or with `TICKETS gh` a GitHub
  issue number (`#123` or an issue URL), record the ID. If you don't know an
  ADO item's type, read it with
  `az boards work-item show --id <id> --query "fields.\"System.WorkItemType\"" -o tsv`.
  A GitHub issue has no type: it is a story if it already has sub-issues
  (`gh api repos/<owner>/<repo>/issues/<n> --jq .sub_issues_summary.total`
  is above 0), otherwise a task.

Give the run a short kebab-case slug and a conventional type (`feat`, `fix`,
and so on). Create the run folder and use the path it prints as `<runs>`:

```bash
python "<skill>/scripts/run_dir.py" <slug> --root "<root>"
```

Save the user's prompt, as given (the transcript or the work items, word for
word, nothing summarised), to `<runs>/<slug>-prompt.txt` with the Write tool,
then create the intake:

```bash
python "<skill>/scripts/intake.py" new "<runs>" <slug> --prompt-file "<runs>/<slug>-prompt.txt" --root "<root>"
```

It writes the template with the Source prompt filled in and the project's
single-owner hotspots (the profile's `hotspots`, see below) named in the
Coupling map placeholder, prints the intake's path, and writes `INTAKE start` into the run file. It refuses to overwrite an
existing intake: a resumed run keeps its own. Record the run at
`<runs>/<slug>.md`. That file holds the source summary, the units, their
branches and worktrees, their gate results and, at the end, the PR link.
Keep it updated after every step so the run can be resumed.

**Map the code** without reading it yourself. Your context is re-written in
full every time a worker, synthesis or the user answers after a long gap,
since this session's cache keeps the session's own TTL, so every file you
read here is paid for again at each of those returns. Read only `AGENTS.md`
and, when the project has one, its system map. First run
`python "<skill>/scripts/check-map.py" "<root>"`:

- `MAP none`: there is no map; go straight to Explore.
- `MAP ok`: read `docs/architecture/system-map.md`. Its glossary turns the
  input's business terms into modules and paths.
- `MAP stale`: read it, but treat the listed paths as moved, and mention them
  in the approval message so the map gets fixed.

Write the `MAP ...` line into the run file. The run's recorded data reads it,
so runs with and without a map can be compared.

**Holdout scenarios come from a second reader.** In the same message as the
`Explore` call below, launch one `<agents>bmad-batch-scenario-writer` in the
foreground with this prompt, and nothing more (never the code map, never a
draft AC):

```text
Source prompt: <runs>/<slug>-prompt.txt
Holdout: <runs>/<slug>-holdout.md
```

It runs on Sonnet, reads only the prompt file and writes the `SC-<n>`
scenarios. Both calls return before you draft any AC, so its reading is
independent of yours. Then copy them into the intake (you never write that
section yourself; `check` fails a section that differs from the file):

```bash
python "<skill>/scripts/intake.py" scenarios-set "<runs>/<slug>-intake.md"
```

When the user's answers in Step 3 or comments on the plan page change what
the run builds, save their words, verbatim, to `<runs>/<slug>-answers.txt`,
launch the writer again with the line `Answers: <runs>/<slug>-answers.txt`
added, and run `scenarios-set` again. Never give it the ACs or the units.
Like any agent it gets two retries; a writer that still leaves no scenario
stops the run before approval.

Then delegate the code mapping to one `Explore` agent with `model: sonnet`.
When there is a map, tell Explore to start from the modules and paths it names
for each requirement and to search beyond them only where they don't cover the
requirement. Ask it for a compact map, not file contents: for each
requirement, the files it would change, the existing interfaces it touches,
and any shared hotspot (the project's single-owner hotspots that `intake.py
new` put in the Coupling map placeholder, a file two requirements both
need). Send a second `Explore` only for a gap in that
map.

**Fill the intake** with the Write or Edit tool, section by section (the
headings stay as they are, in their order; a `<...>` placeholder left in a
field counts as empty):

- **Goal:** one to three sentences. **Non-goals:** what this run does not do.
- **Acceptance criteria:** one `- AC-<n>: ...` line per testable behaviour,
  in Given/When/Then.
- **Shared interfaces:** every interface two units meet at, pinned exactly
  (the route and payload, the type, the method signature), as
  `- <symbol>: <current shape> -> <new shape> | owner U<n>`, or `- none`.
  Workers code against these lines, so pin them here and nowhere else.
- **Units:** one line per unit, as the split rules below say:
  `- U<n> <title> | size <S|M|L|XL> | risk <low|med|high> | depends on: <- or U<n> (reason), ...> | touches: <files> | ACs: <AC ids> | items: <n>`,
  with indented lines under it for its kind and unchanged behaviour (bug
  units), the exact excerpt of the source it came from, `--apps`, its branch
  and its ticket.
- **Coupling map:** which units are independent, which must run in order, and
  why.
- **Architecture (C4):** Mermaid C4 diagrams of what the run changes, each
  in its own ` ```mermaid ` block, drawn from the code map. Give a
  `C4Context` (the system, its users and the external systems it talks to)
  and a `C4Container` (the apps, services and stores, with what this run
  changes in each one's description). Keep labels short and leave out
  double quotes inside them. The approval page draws these, plus a component
  view of the units that it builds itself, so don't draw the units here.
- **Verification scenarios:** already filled by `scenarios-set` from the
  scenario writer (above); leave them as they are. They are the holdout:
  synthesis runs them on the merged result, and workers never see them.
- **Assumptions and defaults applied**, **Open risks:** what you assumed and
  what may go wrong.
- Leave **Mode decision** to `set-mode` and **Changes after approval** empty.

A unit is a piece of work that one worker can build and test on its own, from
`origin/<base>`, without seeing any other unit. Rules for splitting:

- **Disjoint files.** Two units must never edit the same file. If they would,
  merge them into one unit.
- **Cut dependencies at an agreed interface.** Workers can't see each other's
  branches. When unit B needs something unit A builds, such as an endpoint, a
  type or a method, don't serialise them. Pin the exact interface under
  Shared interfaces with A as its owner. A implements it and B codes against
  it, so both run at the same time. Put the two in one unit only when the
  interface can't be pinned down before implementation starts.
- **Shared hotspots get one owner.** A single unit owns all of a run's
  changes to each of the profile's single-owner hotspots (`hotspots.single_owner`:
  the shared packages the workspace builds and the migrations folders;
  `profile.py hotspots "<root>"` prints them). If several units need a change
  there, the owner unit makes it and the agreed shape is pinned under Shared
  interfaces for the others.
- **Record real dependencies, and only those.** When unit B can't build or
  test without unit A's code (it imports A's new module or types at compile
  time, or its tests run A's code), and an agreed interface can't stand in
  for that code, B depends on A. Write it in `depends on:` with the reason.
  Prefer an agreed interface wherever one works: a dependency moves B to a
  later wave.
- **No cap on the count.** Split as finely as file ownership allows. Each unit
  should be one session-sized build. A single unit is fine: it runs as a lane
  of one.

For every unit, write:

- a title
- a size, from the files it owns:
  - **S:** up to 3 files, with no migration and no new module;
  - **M:** 4 to 10 files;
  - **L:** more than 10 files, a new module, or a migration plus API plus UI;
  - **XL:** more than one session's work. plan-waves.py schedules it as L
    and prints a Split line for it: split it before the approval.
- a risk, which sizes the review: **high** for migrations, auth,
  payments, deleting or rewriting data, and the owner of a shared interface;
  **med** for a change to a shared module, an API or a contract;
  **low** for a change local to its own files.
- `items`: how many separate things it must fix or build (findings, work
  items, acceptance criteria), and `touches`: the source files they are in.
  **Keep a unit to at most 50 items, and give a file of more than 2500 lines
  its own unit** when it carries real work. One worker's coder cannot hold
  more, and a larger unit holds up its whole wave.
- its ACs: the ids of the acceptance criteria it delivers. Every AC should be
  delivered by some unit.
- `depends on`: the units whose code it needs to build or test, each with the
  reason (for example "imports the chart kit types"), or `-`
- a branch, `<run branch>-<n>`, used when the unit runs in a parallel
  wave; a unit in a lane wave works on the run's branch
- `--apps`, if the unit touches `apps/`
- its kind, as the indented line `kind <kind>`: `bug` when it fixes
  behaviour that is wrong now, `finding` when its items are findings of a
  scanner or a review, `refactor`, or `ac` (a feature or change, the
  default). Each kind has its own minutes per item in the estimate. A bug
  unit's block says what happens now and what should happen, and ends with
  an **Unchanged behaviour** list: what nearby must keep working as it does. The worker
  reproduces the bug before fixing it, and the gate (`--bug`) rejects the unit
  without that reproduction.
- its ticket

The worker sees only `intake.py unit <id>` output: the Goal, the Non-goals,
the Shared interfaces, its own unit block and the full text of its ACs. So a
unit's block must say everything its worker needs that the ACs don't.


## Step 2. Readiness

```bash
python "<skill>/scripts/intake.py" check "<runs>/<slug>-intake.md"
```

- `READY` (exit 0): go on.
- `NOT READY` (exit 2), with one `MISSING: <what>` line per gap: fill what
  you can from the input and the code map, and check again. When a gap needs
  input only the user has (no goal can be read from the prompt, no testable
  behaviour, nothing to build), **stop**: show the `MISSING:` lines in your
  message and ask the user for the missing input. Plan nothing and dispatch
  nothing until a new check prints `READY`.

## Step 3. One question round

Collect every open question into **one batch**: ambiguities in the input,
choices the code map raised (edit a migration or add one, which unit owns a
contract), interface shapes you could not pin. At most about 6. Each gets a
**Recommended** default, the option you would take, first. `AskUserQuestion`
takes up to 4 questions per call, so use at most two calls back to back.
Follow "How to ask" in SKILL.md. First mark the round:

```bash
python "<skill>/scripts/intake.py" asked "<runs>/<slug>-intake.md" --count <n>
```

Write each answer into the intake (Goal, ACs, Units, Shared interfaces or
Assumptions, wherever it belongs). A question that times out takes its
Recommended default:

```bash
python "<skill>/scripts/intake.py" defaults "<runs>/<slug>-intake.md" --question "<header>" --took "<option>"
```

It writes `- TIMEOUT: <header>: took <option>` under Assumptions and defaults
applied and the `TIMEOUT:` line into the run file. With no open question,
skip the round (and `asked`). Then run `check` again: it must print `READY`.
This is the only round of questions about the requirements in the whole run.
