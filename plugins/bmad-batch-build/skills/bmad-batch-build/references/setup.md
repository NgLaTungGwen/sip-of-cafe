# Set up

Read once at set-up (SKILL.md section 0), before reading the input. `<skill>`,
`<root>`, `<runs>`, `<slug>`, `<base>`, `<run branch>` and `<agents>` mean
what SKILL.md says.

## 0. Set up

Run `bash "<skill>/scripts/setup.sh" "<root>"` before anything else, as one
Bash call with a 10-minute timeout. It resolves what the run needs and fixes
what it can on its own, so a first run in a new project starts without help:
it installs BMAD when the project has none (a minute or two), copies the run's
agents into `<root>/.claude/agents/`, keeps `.claude/worktrees/` out of git
status, and finds the Python, the default branch, and where tickets and the PR
can go. Keep its lines:

- `PYTHON <cmd>`: type `<cmd>` wherever this skill says `python`.
- `BASE <branch>`: `<base>` when the project has no profile.
- `TICKETS ado`, `TICKETS gh` or `TICKETS off (...)`: with `ado` the
  tickets go to Azure DevOps and `<tickets script>` is `ado_tickets.py`; with
  `gh` they are GitHub issues and `<tickets script>` is `gh_tickets.py`. With
  `off`, skip every ticket step (creating and linking); the approval table
  says "Tickets: off (<reason>)". Pass `<tickets script>` to synthesis too.
- `PR az`, `PR gh` or `PR none (...)`: pass it to synthesis as `<pr>`.
- `AGENTS note: ...`: a project copy of an agent differs from the shipped one
  and was kept; pass that line on to the user.
- `GUARD off (...)`: a copied install has no safety guard; put the line in
  the approval message as one line.
- `MACHINE ...`: with `pressure none`, say in one line of the approval
  message that heavy commands are admitted on CPU and free RAM only.
- `FORK on (...)`: Claude Code's fork mode starts every subagent in the
  background. The run still works (workers and synthesis wait on `bg.sh`
  instead of ending their turn), but put the line's fix in the approval
  message as one line. Never suggest `CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`
  instead: it also stops the background Bash calls `bg.sh` runs on.
- A line with `BLOCKED` (and `SETUP blocked`): stop and show the user those
  lines; each says what to install. Nothing else stops a run.

**Adapt to the project.** The scripts install, build and test with the
commands in the project profile, `<root>/.claude/bmad-batch-project.json`
(`<skill>/scripts/profile.py`). Run `python "<skill>/scripts/profile.py" check "<root>"`:

- `PROFILE ok`: nothing to do. The approval table says "Project commands:
  confirmed <date>".
- `PROFILE none`: run
  `python "<skill>/scripts/profile.py" detect "<root>" --write`, which drafts
  the profile from the lockfiles and package scripts: the install steps, then
  the prebuild steps (shared packages built to a gitignored folder, code
  generation; each with the `when_changed` paths that re-run it after a
  merge), the checks, the suite, the other package folders the suite does not
  reach, and the `hotspots` (paths one unit owns, paths that force the full
  suite). The scripts carry no project's commands of their own: without a
  profile they run what detect would draft. Then read the
  repository's AGENTS.md, CLAUDE.md, README and CONTRIBUTING for how it
  installs, builds, tests and typechecks, and correct it with
  `python "<skill>/scripts/profile.py" set "<root>" <key> '<JSON value>'`
  (one call per field, for example `set "<root>" suite '{"dir": ".", "cmd": "npm test"}'`;
  never Edit the file: Claude Code asks before every edit under `.claude/`)
  where they differ (they win: "use bun, never npm" changes every command)
  and fill in what the draft left empty. Every command runs from its `dir`
  without prompting; `targeted.test` keeps the `<files>` placeholder. For a project
  with a database, keep `database.per_worktree` on and set `database.migrate`
  (`{"dir", "cmd"}`, the command that migrates the database DATABASE_URL names)
  and `database.test_suffix` when the suite appends one to that name (the
  server, container, name prefix and grants are keys too); every
  worktree then gets a private test database cloned from a migrated template
  (see `profile.py`). Without `migrate` the worktrees share the database. When the project is a web app or an API
  that a script can drive, and the docs say how to start it, set `app`
  (`{"dir", "start", "url"}`, with `{port}` where the start command takes its
  port; see the docstring of `profile.py`): every unit is then checked in the
  running app, and the gate holds it to that. Show `profile.py show "<root>"` in the
  approval table under "Project commands (first run in this repository)",
  prebuild steps and hotspots included, and after approval run
  `python "<skill>/scripts/profile.py" confirm "<root>"`. A correction from
  the user goes in with `profile.py set` before confirming (for example
  `set "<root>" hotspots.single_owner '["db/migrations/**"]'`, or the whole
  `install` or `after_merge` list).
- `PROFILE stale`: lockfiles, package scripts or the prebuild inputs
  (workspace lists, a member's entry points, `turbo.json`, `nx.json`, the
  tsconfig references) changed since it was confirmed. Run `profile.py detect "<root>"` without `--write`, update the
  file where the commands changed, show what changed in the approval table,
  and confirm after approval.
- `PROFILE unconfirmed`: show it in the approval table and confirm after
  approval. Setup's `PROFILE written for this legacy install` line means it
  just wrote this one for a project listed with `"legacy": true` in
  `installs.json`; say so in the approval table.
