# Rationale

Why some rules of this skill exist. Nothing here is loaded at run time: the
prompts (SKILL.md, `references/`, `agents/`) keep each rule with at most one
clause of why, and the evidence lives here. Add a `##` section of your own
for another topic rather than editing these.

## Incidents behind the run rules

Moved out of the runtime prompts in 0.22.1. Each entry names the rule, where
it lives now, and what happened. Run names are the slugs of the runs that
showed the problem.

### Planning and estimates (SKILL.md section 1, "Schedule the units")

- **At most 50 items per unit, and a file of more than 2500 lines gets its
  own unit.** In sonar-zero-5 a 64-finding unit with a 6500-line route file
  took 315 min and about 12 coder rounds, and held its whole wave.
- **The wave cap counts subagent slots.** On 2026-10-26, runs of 12, 9 and 5
  parallel workers at the same time got launches refused and stalled the
  build queue for hours.
- **40 min plus 2.2 min per item, plus 30 min per 1000 lines over 2500.**
  Fitted on sonar-zero-5: 21 findings took 85 min, 46 took 140, and 64 with a
  6500-line file took 315.
- **Show the p80 with the estimate.** sonar-zero-5 was estimated at 6 h and
  took 13.4 h.
- **Stragglers become a unit of their own.** sonar-zero-5 had no such rule:
  its slowest unit ran 315 min and held its wave. The worker's budget rule
  (`references/worker.md`, step 2) comes from the same unit (about 12 coder
  rounds).

### Build directly keeps the run's models (SKILL.md, Step 4)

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
