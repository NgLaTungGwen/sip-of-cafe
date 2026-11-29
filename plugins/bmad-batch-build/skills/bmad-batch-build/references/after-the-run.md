# After the run

The parts of a run that come after the summary, or later when the user asks.
SKILL.md says when to read each one. `<skill>`, `<root>`, `<runs>`, `<slug>`,
`<base>`, `<iwt>` and `<agents>` mean what SKILL.md says.

## Tickets not linked

The ticket script still failed after its two re-runs (`TICKETS pending` in
the run file), or synthesis could not link the PR (`TICKETS: not linked`), so
the PR says `Tickets: not linked (<why>)`. Once the cause is fixed (an expired
`az login` or `gh auth`, a missing permission), one command creates what is
still missing and links only what the PR lacks:

```bash
cd "<root>" && python "<skill>/scripts/<tickets script>" "<runs>/<slug>-tickets.json" --link-only <pr id> --merged <the merged units, n,n,...>
```

In a split run, give one command per PR, with that PR's unit and `--unit-pr`.
Give the user the command filled in, with absolute paths, so a later session
can run it. It replaces the PR's `Tickets: not linked` line with the
`Work items:` line, and exits non-zero while something is still missing, so
it can simply be run again. When it succeeds, write `TICKETS linked` into the
run file.

## Reviews after the PR opens

The code was reviewed on the integration branch before the PR opened
(synthesis section 3d). Don't review it again unless the user asks for it, or
a fix changes the code after that review. Then keep the review small. In
review-workspace-pr-size, four rounds of per-PR reviews cost $100 of the
run's $318:

- **Review one PR per agent,** each launched by you, the main session. Never
  have a lead reviewer start one reviewer per PR: both levels read the same
  diffs.
- **Give each reviewer a pack, not a patch:**
  `review-pack.py pack "<iwt>" <the PR's target> --out <dir>` on the PR
  branch. The reviewer reads the group file, never a whole diff.
- **Only re-review what changed.** From round 2, pack only
  `<the reviewed head>..<the new head>`, and give the reviewer that PR's
  earlier findings to check. Skip a PR that scored 100, and one whose
  remaining findings are all in its description.
- **Fix description findings yourself.** Fix a wrong AC claim, a stack note or
  a size line in the description with the PR tool (or
  `split-prs.py describe` again), without another review.
- **Work from a file, not from replies.** Keep each PR's findings and score
  in `<runs>/<slug>-review.txt` (`pr:<unit>` locations for descriptions). Ask
  each reviewer for findings lines only, so its reply stays small.

## Deploys

The deploy pipelines run on `<base>` after someone merges the PR, so they are
checked when the user says the PR is merged or asks how the deploys went
(`/loop 15m check the deploys of <slug>` keeps checking; start it in a new
session, whose small context is cheap to re-write every 15 minutes, not in
the run's own). In one Bash call:

```bash
python "<skill>/scripts/ci-status.py" deploy <pr id> --root "<iwt>" --wait 240 [--ignore "<ci ignore>"]
```

- `CI none`: the PR is not merged yet, or nothing ran for its merge commit.
  Say so.
- `CI pending`: call again, for up to an hour, or tell the user to ask later.
- `CI approval`: name the pipeline that waits for approval; approving it is
  the user's.
- `CI green`: report it.
- `CI red`: report it without a question: the failing pipeline, the stage
  and the error lines from its `LOG` file, then this line: `Reply **fix the
  deploy** and a fresh agent fixes the cause on a new branch and opens a
  follow-up PR; otherwise nothing changes.`

When the user replies that they want it fixed: prepare a worktree from the latest base,
`git -C "<root>" fetch origin <base> --quiet` then
`bash "<skill>/scripts/prepare-worktree.sh" "<root>" "<slug>-deploy-fix" "<run branch>-deploy-fix" --base origin/<base>`
(one Bash call, 10-minute timeout), and launch a fresh synthesis agent
(SKILL.md section 7) on it with Final `yes`, New branch `no`, nothing to merge, and
this line at the top of its prompt:
`Deploy fix: the deploy pipeline <name> failed after PR <pr id> merged. Its log is <LOG file>. There is nothing to merge: read AGENTS.md and the log, find the cause (code, infrastructure code or the pipeline definition), fix it on this branch, then go on from section 3. The PR title starts with "fix(deploy):" and links the same tickets.`
Synthesis verifies, reviews its own change, opens the follow-up PR and
watches its checks. It never re-runs the deploy: tell the user to run it
again once the follow-up PR is merged. Two fix PRs at most per run; after
that, hand the failure to the user.

## Enhance the skill

This step is for the skill's maintainer: run it only when
`~/.claude/bmad-batch-runs/install/installs.json` exists on this machine
(it lists the projects a shipped fix is installed into). Anyone else skips
it; their journal still records the run.

Right after the summary, unless the journal line says no failures or issues
were recorded, dispatch `<agents>bmad-batch-enhancer` in the background with the
prompt in `<skill>/references/enhancer.md`. It drafts at most one tested fix
to the skill on a branch of its source clone and publishes nothing. When it
replies, send a `PushNotification` ("skill fix drafted: <one line>") and tell
the user in a few lines:

- `ENHANCE: <branch>`: the change, its evidence and the test result, then
  "Reply **ship it** to publish it and install it in every project", followed
  by the exact command with absolute paths, so a later session without this
  skill loaded can run it:
  `bash "<home>/.claude/bmad-batch-runs/src/sip-of-cafe/plugins/bmad-batch-build/skills/bmad-batch-build/scripts/ship-enhancement.sh" <branch>`.
  Also name what it queued and anything under `NOT SKILL` worth the user's
  attention.
- `ENHANCE: none` or `failed`: one line saying so, plus `NOT SKILL` items.

When the user says "ship it", run that command and report its output. Run
the source clone's copy, not `<skill>`'s: it is the version being shipped.
It rebases the branch onto the latest source, re-runs the self-test, pushes,
and installs it: on a machine with the plugin installed it updates the
plugin (`claude plugin update`), otherwise it copies the skill into every
project in `~/.claude/bmad-batch-runs/install/installs.json`. Tell the user
to start a new session to load it, and give them the rollback command the
script printed (`ship: to undo it: ...`), with a line on what it does: it
restores the release before this one as a new, higher version (history is
kept), with the same self-test, push and install; `--rollback <version>`
restores a named release instead, and a second rollback goes one release
further back. Run it the same way when the user says "roll it back".
Unshipped drafts are the `enhance/*` branches in
`~/.claude/bmad-batch-runs/src/sip-of-cafe`; the decisions are in
`~/.claude/bmad-batch-runs/enhance-log.md`, and every ship and rollback, with
its version, commit, date and the version each place now runs, in
`~/.claude/bmad-batch-runs/releases.jsonl`.

`python "<skill>/scripts/runs-summary.py"` compares all recorded runs by skill
version; with `--problems` it lists the problems that recur across runs.

## Clean-up

To clean up, run this for each worktree:

```bash
bash "<skill>/scripts/remove-worktree.sh" "<root>" "<name>" "<branch>"
```

It drops the worktree's test database too. Once every worktree is gone, drop
the run's template with `bash "<skill>/scripts/db-template.sh" "<root>" "<slug>" --drop`.

When wave 1 ran in parallel, the first unit's worktree is on the run's branch, so pass
`<run branch>` for it, then delete that unit's own branch with
`git -C "<root>" branch -d <its branch>`.

The script unlinks the npm junctions first, because a plain
`git worktree remove` follows them on Windows. Run it from `<root>`. A shell
whose working directory is inside the worktree makes the removal fail with
"busy".
