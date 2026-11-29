# Gate

Read when the first unit comes back from its worker (SKILL.md section 4).
`<skill>`, `<root>`, `<runs>`, `<slug>`, `<base>`, `<run branch>` and
`<agents>` mean what SKILL.md says; `<iwt>`, `<ibranch>`, `<intake>` and
`<iface>` are as `launch.md` sets them.

## 4. Gate

Apply the gate in `references/worker.md` to every unit, in one Bash call with
`scripts/check-unit.sh`, and record the results in the run file. Every unit's
call carries the interface check:
`--intake "<intake>" --unit <n> --iface-file "<iface>" --reply-interfaces "<INTERFACES>"`,
with `<INTERFACES>` the value of the `INTERFACES:` line of that worker's
reply, word for word (`none` when it says none). A unit that changed a pinned
interface without an approved `intake.py iface add` entry for it fails here,
as does one with an AC that no changed test names, a triage finding without a
disposition or too little coverage of its changed lines
(`scripts/gate_quality.py`).

- **Every unit is ready:** continue (the next unit in a lane wave, or the
  wave's synthesis or the next wave).
- **Some units nothing depends on are not ready:** follow the run file's
  `Gate policy:` line without asking. Write each unit, its reasons and its
  spec path into the run file, and what the policy did with it.
  - **Fix it, then leave it out** (also the policy when the run file has
    none, or names an older `Re-dispatch ...` policy): fix the unit in place,
    as `<skill>/references/worker.md` ("Fixing a failed unit in place") says,
    at most twice. If it is still not ready, leave it out: its task stays open
    and out of the PR.
  - **Merge unverified**: when the unit failed only on workflow traces (no
    baseline, no intent contract, no review pass, a triage disposition), keep
    its code and mark it unreviewed; when it failed only on the reproduction,
    the app check, an acceptance test or coverage, keep it and mark it
    unverified. Otherwise (no commits, a dirty tree, the
    wrong branch, a blocked reply) treat it as the first policy.
  - **Ask me**: show in your message which units failed and why, with the
    spec paths. Then ask one question per unit, up to four (beyond that, one
    question for the rest), for example `Unit 3 (metrics handler) isn't
    ready. What now?`, with **Leave it out**, "Continue; its task stays open
    and out of the PR", **Fix it**, "A worker fixes what the gate found, keeping its commits"
    (offered only while the unit has had fewer than 2 fix attempts), and
    **Stop**, "End the run here; the branches stay as they are", plus **Merge
    unreviewed** or **Merge unverified** when only the traces, or only the
    reproduction or app check, failed.
  The final report lists every unit the policy fixed, left out or merged
  unreviewed or unverified.
  A failed unit is never removed and rebuilt from scratch: its worktree,
  branch and commits stay, and the fix works on them. A correction that
  changes what the unit must do goes into the intake first, with
  `intake.py amend`, and reaches the fix as an `amend` line in its intent.
- **`STATUS: blocked-interface`:** the worker found that the agreed interface
  can't work as pinned, and says why. It is a failed unit that needs a
  decision, whatever the gate policy, so ask (it is a real blocker): show the
  reason and the interface line from the intake, and ask whether to change
  the interface (record it with `intake.py amend` and `intake.py iface add`,
  then fix the unit, and any unit that consumes it, in place with an
  `Approved interface change:` line), leave the unit
  out, or stop.
- **A lane unit is not ready:** the lane stops there, because later units
  build on it. A unit that later waves depend on stops the run the same way.
  These are the only gate failures you always ask about, whatever the gate
  policy. Ask `Unit <n> (<short title>) isn't ready and later units build on it. What
  now?`, with:
  - **Keep, unreviewed**: "Continue with the next unit; the PR marks this one
    unreviewed".
  - **Fix it**: "A worker fixes what the gate found, keeping its commits"
    (fix in place, as above; offered only while the unit has had fewer than 2
    fix attempts).
  - **Stop**: "Send the units done so far to synthesis".
