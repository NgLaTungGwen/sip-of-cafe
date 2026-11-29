# Launching synthesis

Read before the first synthesis, after a wave or at the end of the run
(SKILL.md section 5). `<skill>`, `<root>`, `<runs>`, `<slug>`, `<base>`,
`<run branch>` and `<agents>` mean what SKILL.md says; `<iwt>` and
`<ibranch>` are as `launch.md` sets them.

## 5. Synthesis

Synthesis runs once at the end of every run (`<final>` = `yes`), and in
waves mode also between waves (`<final>` = `no`, section 3). Each one is a
fresh agent: a wave can take longer than its 1-hour cache.

For the final one, read the ticket IDs from `<slug>-tickets.json`, and if the
ticket call is still running, wait for its notification. Then read
`<skill>/references/synthesis.md`, fill in its placeholders, and launch one
foreground `Agent` with that prompt. Synthesis gets two lists:

- **Units in the run so far:** every ready unit of every wave up to now, in
  dependency order, with its agreed interfaces from the intake, its worker's
  `INTERFACES` line and its Task. With no dependencies, put the unit that owns
  the single-owner hotspots (migrations, shared packages) first. The final synthesis builds the PR, the
  ticket links and the drift check from this list, so it must hold the whole
  run, including a plain lane's units.
- **To merge now:** the ready units of the parallel wave just finished, or
  none (a lane wave, or a verify before a parallel wave).

The units left out are kept across waves too.
- **`<new branch>`** is `yes` only for the first merge of a run whose wave 1
  is parallel. Synthesis then creates `<ibranch>` in `<iwt>`, the first unit's
  worktree, and `<installed>` is that unit's branch. Otherwise it is `no`, and
  `<installed>` is the `<ibranch>` revision `<iwt>`'s install came from: the
  wave's base, or `none` in a run that only had lanes.
- `<state>` is `<runs>/<slug>-synthesis.md`,
  `<tickets json>` is `<runs>/<slug>-tickets.json`, and `<rules file>` is
  `review-classes.md` in the parent folder of `<runs>`.
- `<intake>` is `<runs>/<slug>-intake.md` and `<iface>` is
  `<runs>/<slug>-interface-changes.md` (it may not exist). Synthesis reads the
  run goal and the acceptance criteria from the intake, runs its verification
  scenarios (`intake.py scenarios`) on the merged result and writes
  `<runs>/<slug>-scenarios.json`.
- `<ci ignore>` and `<ci timeout>`: from the profile's `ci` (see
  `references/synthesis.md`).
- `<review rounds>`: the rounds of the scored branch review (synthesis
  section 3d), 2 by default and at most 2. When the user names a number ("PR
  review set at 1"), write `Review rounds: <n>` into the run file at the
  intake and pass that number; a number above 2 is passed as 2 (say so in one
  line), and `review-pack.py pack` refuses a third round.

Then:

- **`RESULT: wave-green`:** start the next wave.
- **`RESULT: pr`:** if its `TICKETS:` line says not linked, write
  `TICKETS pending: <why>` into the run file. Then go to step 8.
- **`RESULT: stuck`:** show the failure in your message: what failed, the
  error lines and what synthesis already tried. Ask the decision synthesis
  named as one short question, its choices as the options, and add **Stop**,
  "Keep the branch as it is; no PR". Several decisions are several questions.
  Note the time with `date +%s`. When the user answers:
  - within 50 minutes, continue the same synthesis agent with `SendMessage`.
    Its 1-hour cache is still warm.
  - later, its cache has expired, and continuing it would re-write its whole
    context. Launch a fresh synthesis agent instead, with the same prompt plus
    one line at the top: `Resume: read <state> first. The merges and the
    repairs it lists are committed on <ibranch>. The user's decision: <answer>.
    Go on from section 3 of synthesis.md.`
- **No `RESULT:` line:** synthesis ran out of turns. Treat it as stuck. If
  `<state>` doesn't exist, the resume line says `Resume: read
  git log --oneline origin/<base>..<ibranch> first; the merges and repairs it
  shows are committed.` instead.
