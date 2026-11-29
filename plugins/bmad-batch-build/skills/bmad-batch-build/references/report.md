# Report

Read when the run ends: after the final synthesis, or when it is cancelled,
stopped or left stuck (SKILL.md section 8). `<skill>`, `<root>`, `<runs>`,
`<slug>`, `<base>`, `<run branch>` and `<agents>` mean what SKILL.md says.

## 8. Report

First record the run's data, in one Bash call:

```bash
python "<skill>/scripts/cost-report.py" --record <slug> --root "<root>"
```

It finds this session's log, saves the full report to
`<runs>/<slug>-cost.txt`, and appends one row to
`~/.claude/bmad-batch-runs/runs.jsonl`: cost, time, review and repair counts,
cache and turn-budget checks. It also writes the run journal,
`<runs>/<slug>-journal.md` (scripts/journal.py): every
failed tool call, every command that failed inside `heavy.sh` or `bg.sh`,
units blocked or failing the gate, agents that ended without their reply or
were resumed, classifier denials, synthesis repairs, and the `SKILL ISSUES`
the agents reported, failures first. Every run is measured this way, so never
skip it. Record the run the same way when it ends early (cancelled, stopped at
the gate, or left stuck). If the call fails, say so in the summary and go on.

Then end with a short summary:

- the PR link
- the tickets, with links: the story, each Task and which unit it belongs to,
  what was created and what was reused, and whether ADO or GitHub will close
  them when the PR completes. When the run file says `TICKETS pending` or
  synthesis's `TICKETS:` line says not linked, read "Tickets not linked" in
  `<skill>/references/after-the-run.md` and give the user its command.
- the units that were merged, and any that were left out. A left-out unit's
  Task stays open and isn't linked.
- the repairs synthesis made, and its `REVIEW:` line: what the fresh review
  of those repairs found, fixed and left open
- **Review:** the `SCORE:` line (the scored branch review, synthesis section
  3d), the decision (100 is Approve, anything lower is Request Changes), and
  the findings table from `<runs>/<slug>-review.txt`, with the reason for each
  finding left open. This is the review report for the PR (one per PR in a
  split run); don't run a second review of the same code.
- the verification results, and the `CI:` line: how the PR's pipelines
  ended on the server, and any fix synthesis pushed for them
- **Checks to add:** each `RULES:` proposal from synthesis, with the past
  findings it would have caught. Offer to add the ones the user picks, as a
  separate small change after this PR.
- anything the user should look at first
- the `recorded` line from the call above: cost, time, this session's own
  cache writes and idle re-writes, and whether the 1-hour cache took effect
  and any agent ran out of turns. Pass a `WARNING:` line
  under it on word for word.
- **What happened:** the `journal:` line from the call above, then the
  journal's problems, failures first: one line each with who, what and how
  often, at most about ten, and the journal's path for the rest. Include
  every skill issue. Say plainly when nothing went wrong.

Don't remove the worktrees. Offer to clean them up after the PR merges.
End with one line: the later steps (deploys, a review, clean-up, linking
tickets) cost less in a new session that invokes this skill with
`<step> for run <slug>`, because this session has no 1-hour cache and its
first reply after hours re-writes the whole run's context.
