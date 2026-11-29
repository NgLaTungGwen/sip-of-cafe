"""The project profile: the commands this repository builds, tests and installs
with, so the skill adapts to it instead of assuming one project's layout.

usage: python profile.py detect <root> [--write]   draft a profile from the files
       python profile.py check  <root>             "PROFILE ok|stale|unconfirmed|none ..."
       python profile.py show   <root>             summary for the approval table
       python profile.py confirm <root>            mark it confirmed (after approval)
       python profile.py get <root or worktree> <key>
       python profile.py branch <root> <type> <slug>   the run's branch name, from branch_pattern
       python profile.py set <root> <key[.field]> <JSON value>   change one field
                                                (e.g. set . suite '{"dir": ".", "cmd": "npm test"}')

The profile lives at <root>/.claude/bmad-batch-project.json:

    {"base": "main",
     "install":  [{"dir": "app", "cmd": "npm ci --no-audit --no-fund --loglevel=error"}],
     "checks":   [{"name": "app-typecheck", "dir": "app", "cmd": "npm run typecheck"}],
     "suite":    {"dir": "app", "cmd": "npm run test"},
     "targeted": {"dir": "app", "test": "npx vitest run <files> --reporter=dot",
                  "typecheck": "npm run typecheck"},
     "after_merge": [],
     "database": null,
     "notes": "", "confirmed": "2026-10-26", "fingerprint": "..."}

An optional "app" turns on the check in the running app (app-check.sh):

    "app": {"dir": ".", "start": "npm run dev -- --port {port}",
            "url": "http://127.0.0.1:{port}/", "timeout": 180}

"start" runs the app and keeps running; {port} (also $APP_PORT and $PORT)
is the worktree's own port, so the command must take it. "url" answers once
the app is up. detect leaves it out: set it for a project with a web app or
an API a unit can drive, and every unit must then pass the check at the gate.

An optional "ci" tunes the watch on the server's pipelines (ci-status.py):

    "ci": {"ignore": ["Acceptance"], "timeout": 60}

"ignore" names checks, stages, jobs or tasks that fail by design; "timeout"
is how many minutes synthesis waits for the PR's pipelines.

"database" (detect sets it when .env has DATABASE_URL) gives every worktree
a private test database, cloned from a template migrated once per run
(db-template.sh, prepare-worktree.sh --db-template):

    "database": {"env": "DATABASE_URL", "per_worktree": true,
                 "migrate": {"dir": ".", "cmd": "npm run db:migrate"},
                 "container": "postgres", "test_prefix": "contoso_t", "test_suffix": "",
                 "host": "127.0.0.1", "port": 5432,
                 "template_sql": "...", "clone_sql": "GRANT CONNECT ON DATABASE {db} TO app"}

"migrate" runs in the main checkout with DATABASE_URL and
MIGRATION_DATABASE_URL pointed at the template; without it there is no
template and the worktrees share the database in .env. "container" is the
Docker container psql runs in as postgres. "test_prefix" starts the name of
every database the run makes (<prefix>_<run>_template, <prefix>_<worktree>).
"test_suffix" is what the suite appends to the database name in .env
(default none). "host" and "port" move the worktrees' DATABASE_URL and
MIGRATION_DATABASE_URL to that server, and preflight.sh checks it; left out,
each comes from the DATABASE_URL in .env. "template_sql" runs inside the new
template before the migration, "clone_sql" after each clone. "per_worktree":
false turns it all off. A key left out takes the default lib-db.sh db_conf
gives: hive-postgres for "container" and hive_pb for "test_prefix", nothing
for the rest. A project with no profile at all gets the full set of defaults
there (127.0.0.1:55432, suffix _test, that layout's grants).

An optional "branch_pattern" names the run's branches, with {type} (feat,
fix, ...) and {slug}, for example "contoso/{type}-{slug}"; `branch` fills it
in. Without one the orchestrator follows AGENTS.md, else {type}/{slug}.

An optional "push_hook": false skips the pre-push hook prepare-worktree.sh
puts in every batch worktree (push-hook.sh), and so leaves
extensions.worktreeConfig in the repository as it is; the guard still
applies. Left out or true, every worktree gets the hook.

An optional "merge_message" (e.g. "chore(merge): {title}") replaces the
"merge: {title}" message merge-units.sh gives each unit merge, for a
repository whose commit-msg hook wants its own format.

Every command is a plain string, so a stack detect does not know (Python, Go,
.NET...) is handled by writing its commands in by hand. The scripts use the
profile when it exists and keep their original behaviour when it does not.

`get` prints a string as is, a {dir, cmd} list as "dir<TAB>cmd" lines (checks
as "name<TAB>dir<TAB>cmd"), and an
object's fields as "key<TAB>value" lines; it exits 1 when there is no profile
or no such key, which tells a script to fall back.
"""
import datetime as dt
import glob
import hashlib
import json
import os
import subprocess
import sys

NAME = os.path.join(".claude", "bmad-batch-project.json")
LOCKS = [("bun.lock", "bun"), ("bun.lockb", "bun"), ("pnpm-lock.yaml", "pnpm"), ("yarn.lock", "yarn"),
         ("package-lock.json", "npm"), ("npm-shrinkwrap.json", "npm")]
INSTALL = {"npm": "npm ci --no-audit --no-fund --loglevel=error", "bun": "bun install --frozen-lockfile",
           "pnpm": "pnpm install --frozen-lockfile", "yarn": "yarn install --frozen-lockfile"}
SKIP = {"node_modules", ".git", ".claude", "_bmad", "_bmad-output", "dist", "build", ".venv", "vendor"}


def root_of(path):
    """The main checkout for a worktree (or the path itself)."""
    try:
        common = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                capture_output=True, text=True, check=True).stdout.strip()
        return os.path.dirname(common) if os.path.basename(common) == ".git" else path
    except (subprocess.CalledProcessError, FileNotFoundError):
        return path


def path_of(root):
    return os.path.join(root, NAME)


def load(root):
    p = path_of(root_of(root))
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def pm_of(d):
    return next((pm for f, pm in LOCKS if os.path.exists(os.path.join(d, f))), None)


def package_dirs(root):
    """Folders (relative, "." for the root) with their own lockfile, root first."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel = os.path.relpath(dirpath, root).replace("\\", "/")
        depth = 0 if rel == "." else rel.count("/") + 1
        dirnames[:] = [d for d in dirnames if d not in SKIP and not d.startswith(".")] if depth < 2 else []
        if pm_of(dirpath):
            found.append(rel)
    return sorted(found, key=lambda r: (r != ".", r))


def scripts_of(d):
    try:
        with open(os.path.join(d, "package.json"), encoding="utf-8") as fh:
            pkg = json.load(fh)
    except (OSError, ValueError):
        return {}, {}
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    return pkg.get("scripts") or {}, deps


def workspace_members(d):
    """Member folders of an npm/yarn/bun workspace root, in declared order."""
    try:
        with open(os.path.join(d, "package.json"), encoding="utf-8") as fh:
            ws = json.load(fh).get("workspaces") or []
    except (OSError, ValueError):
        return []
    if isinstance(ws, dict):
        ws = ws.get("packages") or []
    out = []
    for pattern in ws:
        out += [m for m in sorted(glob.glob(os.path.join(d, pattern))) if os.path.exists(os.path.join(m, "package.json"))]
    return out


def base_branch(root):
    r = subprocess.run(["git", "-C", root, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
                       capture_output=True, text=True)
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().rsplit("/", 1)[-1]
    for b in ("main", "master", "develop"):
        if subprocess.run(["git", "-C", root, "rev-parse", "--verify", "-q", f"origin/{b}"],
                          capture_output=True).returncode == 0:
            return b
    # No origin branch (no remote yet): the branch the checkout is on.
    r = subprocess.run(["git", "-C", root, "symbolic-ref", "--quiet", "--short", "HEAD"], capture_output=True, text=True)
    return r.stdout.strip() or "main"


def node_dirs(root):
    """package_dirs, or the root alone when it has a package.json but no
    lockfile (a small project that never ran an install)."""
    dirs = package_dirs(root)
    if not dirs and os.path.exists(os.path.join(root, "package.json")):
        dirs = ["."]
    return dirs


def fingerprint(root):
    """Lockfiles and package scripts: when they change, the profile may be stale."""
    h = hashlib.sha256()
    for rel in node_dirs(root):
        d = os.path.join(root, rel)
        scripts, _ = scripts_of(d)
        h.update(f"{rel}|{pm_of(d)}|{json.dumps(scripts, sort_keys=True)}\n".encode())
    for f in ("pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml"):
        if os.path.exists(os.path.join(root, f)):
            h.update(f.encode())
    return h.hexdigest()[:16]


def detect(root):
    prof = {"base": base_branch(root), "install": [], "checks": [], "suite": None, "targeted": None,
            "after_merge": [], "database": None, "notes": "", "confirmed": None}
    dirs = node_dirs(root)
    for rel in dirs:
        d = os.path.join(root, rel)
        pm = pm_of(d) or "npm"
        scripts, deps = scripts_of(d)
        if pm_of(d):
            prof["install"].append({"dir": rel, "cmd": INSTALL[pm]})
        elif deps:  # no lockfile yet: npm ci would refuse
            prof["install"].append({"dir": rel, "cmd": "npm install --no-audit --no-fund --loglevel=error"})
        tag = "" if rel == "." else rel.replace("/", "-") + "-"
        for s in ("build", "typecheck", "lint", "test"):
            if s in scripts:
                prof["checks"].append({"name": f"{tag}{s}", "dir": rel, "cmd": f"{pm} run {s}"})
        if prof["suite"] is None and "test" in scripts:
            prof["suite"] = {"dir": rel, "cmd": f"{pm} run test"}
            # In a workspace monorepo the runner is declared by a member: the
            # targeted checks run in the first member that has it and a test script.
            if not ({"vitest", "jest"} & set(deps)):
                for m in workspace_members(d):
                    ms, md = scripts_of(m)
                    if "test" in ms and {"vitest", "jest"} & set(md):
                        d, deps, scripts = m, md, ms
                        rel = os.path.relpath(m, root).replace("\\", "/")
                        break
            if "vitest" in deps:
                test = "npx vitest run <files> --reporter=dot"
            elif "jest" in deps:
                test = "npx jest <files>"
            elif pm == "bun":
                test = "bun test <files>"
            else:  # node --test, mocha, ...: the test script with the files appended
                test = f"{pm} test -- <files>"
            tc = f"{pm} run typecheck" if "typecheck" in scripts else (
                "npx tsc --noEmit" if os.path.exists(os.path.join(d, "tsconfig.json")) else None)
            prof["targeted"] = {"dir": rel, "test": test, "typecheck": tc}
    # A few non-JavaScript stacks, at the root only; anything else is filled in by hand.
    if not dirs:
        if os.path.exists(os.path.join(root, "pyproject.toml")) or os.path.exists(os.path.join(root, "requirements.txt")):
            req = os.path.exists(os.path.join(root, "requirements.txt"))
            prof["install"].append({"dir": ".", "cmd": "pip install -r requirements.txt" if req else "pip install -e ."})
            prof["suite"] = {"dir": ".", "cmd": "pytest -q"}
            prof["targeted"] = {"dir": ".", "test": "pytest -q <files>", "typecheck": None}
        elif os.path.exists(os.path.join(root, "go.mod")):
            prof["suite"] = {"dir": ".", "cmd": "go test ./..."}
            prof["checks"] = [{"name": "vet", "dir": ".", "cmd": "go vet ./..."}]
            prof["targeted"] = {"dir": ".", "test": "go test <packages>", "typecheck": "go build ./..."}
        elif os.path.exists(os.path.join(root, "Cargo.toml")):
            prof["suite"] = {"dir": ".", "cmd": "cargo test"}
            prof["checks"] = [{"name": "check", "dir": ".", "cmd": "cargo check"}]
            prof["targeted"] = {"dir": ".", "test": "cargo test <name>", "typecheck": "cargo check"}
        elif glob.glob(os.path.join(root, "*.sln")):
            prof["install"].append({"dir": ".", "cmd": "dotnet restore"})
            prof["suite"] = {"dir": ".", "cmd": "dotnet test"}
            prof["checks"] = [{"name": "build", "dir": ".", "cmd": "dotnet build --no-restore"}]
            prof["targeted"] = {"dir": ".", "test": "dotnet test --filter <name>", "typecheck": "dotnet build --no-restore"}
        else:
            prof["notes"] = "No build files recognised: write the install, checks, suite and targeted commands in by hand."
    env = os.path.join(root, ".env")
    if os.path.exists(env) and any(line.startswith("DATABASE_URL=") for line in open(env, encoding="utf-8", errors="ignore")):
        # On by default: a shared test database lets parallel suites delete
        # each other's rows. It only takes effect with a template (db-template.sh),
        # which needs "migrate"; without one the worktrees share the database.
        prof["database"] = {"env": "DATABASE_URL", "per_worktree": True}
    prof["fingerprint"] = fingerprint(root)
    return prof


def save(root, prof):
    p = path_of(root)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(prof, fh, indent=2)
        fh.write("\n")
    return p


def show(prof):
    out = [f"base: {prof.get('base')}"]
    out += [f"install: {i['dir']}: {i['cmd']}" for i in prof.get("install") or []] or ["install: none"]
    out += [f"check {c['name']}: {c['dir']}: {c['cmd']}" for c in prof.get("checks") or []]
    s = prof.get("suite")
    out.append(f"full suite: {s['dir']}: {s['cmd']}" if s else "full suite: none")
    t = prof.get("targeted") or {}
    out.append(f"targeted: {t.get('dir')}: test `{t.get('test')}`, typecheck `{t.get('typecheck')}`" if t else "targeted: none")
    out += [f"after merge: {c['dir']}: {c['cmd']}" for c in prof.get("after_merge") or []]
    out.append(f"database: {json.dumps(prof.get('database'))}")
    if prof.get("branch_pattern"):
        out.append(f"branches: {prof['branch_pattern']}")
    c = prof.get("ci")
    out.append(f"ci: ignore {', '.join(c.get('ignore') or []) or 'nothing'}, wait {c.get('timeout', 60)} min" if c else "ci: defaults")
    a = prof.get("app")
    out.append(f"app check: {a.get('dir')}: `{a.get('start')}` at {a.get('url')}" if a else "app check: none")
    if prof.get("notes"):
        out.append(f"notes: {prof['notes']}")
    return "\n".join(out)


def get(prof, key):
    v = prof
    for part in key.split("."):
        if not isinstance(v, dict) or v.get(part) is None:
            return None
        v = v[part]
    if isinstance(v, list):
        return "\n".join((f"{x['name']}\t" if "name" in x else "") + f"{x['dir']}\t{x['cmd']}"
                         if isinstance(x, dict) else str(x) for x in v)
    if isinstance(v, dict):
        return "\n".join(f"{k}\t{'' if x is None else x}" for k, x in v.items())
    return str(v)


def branch(prof, kind, slug):
    """The run's branch for <kind> and <slug> from the profile's
    branch_pattern: (name, None), (None, None) when there is no pattern, or
    (None, why) when the pattern or the result is not usable."""
    pattern = (prof or {}).get("branch_pattern")
    if not pattern:
        return None, None
    if not isinstance(pattern, str) or "{slug}" not in pattern:
        return None, f"branch_pattern {pattern!r} has no {{slug}}, so every run would get one branch"
    for name, v in (("type", kind), ("slug", slug)):
        if not v or not all(c.isalnum() or c in "-_." for c in v):
            return None, f"{name} {v!r} must be letters, digits, '-', '_' or '.'"
    name = pattern.replace("{type}", kind).replace("{slug}", slug)
    if subprocess.run(["git", "check-ref-format", "--branch", name], capture_output=True).returncode != 0:
        return None, f"{name!r} is not a valid branch name; fix branch_pattern"
    return name, None


def main(args):
    if len(args) < 2:
        print(__doc__)
        return 2
    cmd, root = args[0], os.path.abspath(args[1])
    if cmd == "detect":
        prof = detect(root)
        if "--write" in args:
            print(f"wrote {save(root, prof)}")
        print(show(prof))
        return 0
    prof = load(root)
    if cmd == "set":
        # Claude Code asks before an Edit to a file under .claude/, so the
        # orchestrator corrects the profile through here instead.
        if len(args) < 4:
            print("usage: profile.py set <root> <key[.field]> <JSON value>")
            return 2
        prof = prof if prof is not None else detect(root)
        try:
            value = json.loads(args[3])
        except ValueError:
            value = args[3]
        target, parts = prof, args[2].split(".")
        for part in parts[:-1]:
            if not isinstance(target.get(part), dict):
                target[part] = {}
            target = target[part]
        target[parts[-1]] = value
        prof["confirmed"] = None
        save(root, prof)
        print(show(prof))
        return 0
    if cmd == "check":
        if prof is None:
            print("PROFILE none")
        elif prof.get("fingerprint") != fingerprint(root_of(root)):
            print("PROFILE stale: lockfiles or package scripts changed since it was written; re-detect and compare")
        elif not prof.get("confirmed"):
            print("PROFILE unconfirmed")
        else:
            print(f"PROFILE ok (confirmed {prof['confirmed']})")
        return 0
    if prof is None:
        return 1
    if cmd == "show":
        print(show(prof))
        return 0
    if cmd == "confirm":
        prof["confirmed"] = dt.date.today().isoformat()
        prof["fingerprint"] = fingerprint(root_of(root))
        save(root_of(root), prof)
        print(f"PROFILE confirmed {prof['confirmed']}")
        return 0
    if cmd == "branch":
        if len(args) < 4:
            print("usage: profile.py branch <root> <type> <slug>")
            return 2
        name, why = branch(prof, args[2], args[3])
        if why:
            print(f"BRANCH invalid: {why}")
            return 2
        if name is None:
            return 1
        print(name)
        return 0
    if cmd == "get":
        v = get(prof, args[2])
        if v is None:
            return 1
        print(v)
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    # A Windows console is cp1252, which has no '≈' or '≤' (UnicodeEncodeError).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
