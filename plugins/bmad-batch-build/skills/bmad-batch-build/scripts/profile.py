"""The project profile: the commands this repository builds, tests and installs
with, so the skill adapts to it instead of assuming one project's layout.

usage: python profile.py detect <root> [--write]   draft a profile from the files
       python profile.py check  <root>             "PROFILE ok|stale|unconfirmed|none ..."
       python profile.py show   <root>             summary for the approval table
       python profile.py confirm <root>            mark it confirmed (after approval)
       python profile.py get <root or worktree> <key> [--detect]
       python profile.py branch <root> <type> <slug>   the run's branch name, from branch_pattern
       python profile.py due <worktree> <install|after_merge> <rev>   which steps re-run after a merge
       python profile.py hotspots <root> [single_owner|force_full] [--changed-since <rev>]   the hotspot globs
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

detect also puts the prebuild steps a workspace needs before typecheck or
tests after the dependency install, and again in "after_merge": the shared
workspace packages built to a gitignored folder (through turbo, nx, pnpm or
lerna when the repository uses one, else `tsc -b` for TypeScript project
references, else one build per package in dependency order), and code
generation (codegen-like package scripts, prisma, graphql-codegen, buf, go
generate, a Makefile codegen target). notes says which it used.

An install or after_merge entry may carry "when_changed": [globs], the paths
it builds from. After a merge (merge-units.sh, through `due`) such a step
re-runs only when one of those paths or a lockfile changed; without it an
after_merge step runs after every merge and an install step when its
folder's lockfile or manifest changed. A glob without "/" matches a file
name at any depth; with "/" it matches the whole path ("*" crosses "/", and
a leading "**/" may match nothing).

"hotspots" (detect fills it; optional) names the paths no two units share:

    "hotspots": {"single_owner": ["packages/shared/**", "db/migrations/**"],
                 "force_full":   ["packages/shared/**", "db/migrations/**",
                                  "package-lock.json", "vitest.config.*", "tsconfig*.json"]}

"single_owner" paths are changed by one unit per run (the intake's split
rule); "force_full" paths make a unit's affected test run, and verify, run
everything, on top of affected.py's own list (manifests, lockfiles, test
setup). Detect puts the shared packages it builds and the migrations folders
in both, and the lockfiles and test and TypeScript configs in force_full
only. A list the profile leaves out is detected from the repository each
time (`hotspots`), so an older profile behaves as it did.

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

An optional "other_packages" (detect fills it) lists the package folders
with their own lockfile that the suite's workspace does not reach, such as
a separate app beside a workspace:

    "other_packages": [{"dir": "web", "test": "bun run test <files>",
                        "typecheck": "bun run typecheck", "suite": "bun run test"}]

A unit's files there are checked with that folder's own commands, and its
"suite" runs wherever the full suite runs (affected.py, verify.sh).

Every command is a plain string, so a stack detect does not know (Python, Go,
.NET...) is handled by writing its commands in by hand. The scripts follow
the profile, or with none the profile detect would write: no script carries
one project's commands or folders of its own.

`get` prints a string as is, a {dir, cmd} list as "dir<TAB>cmd" lines (checks
as "name<TAB>dir<TAB>cmd", other_packages as "dir<TAB>test<TAB>typecheck<TAB>suite" with "-" for none),
and an object's fields as "key<TAB>value" lines; it exits 1 when there is no
profile or no such key. With --detect (`get` and `due`), a project without a
profile is read as the profile detect would write (effective), so the
scripts run the same generic commands either way; no script carries one
project's commands of its own.
"""
import datetime as dt
import fnmatch
import glob
import hashlib
import json
import os
import re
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


# Folders a workspace package builds into; one that git ignores is output a
# fresh worktree does not have until the package is built.
BUILD_OUT = ("dist", "build", "lib", "out")
# A package script that regenerates code: codegen, generate, gen, or one ending
# in :codegen, :generate, :gen or :sync (a bare "sync" can be anything). A
# name starting with db or naming a migration (db:generate writes migration
# files) and a --watch or --check run are not.
CODEGEN = re.compile(r"^(codegen|generate|gen)$|[:_-](codegen|generate|gen|sync)$")
NOT_CODEGEN = re.compile(r"^db\b|^db[:_-]|migrat")
# The command that runs a package's binary, per package manager.
EXEC = {"npm": "npx", "pnpm": "pnpm exec", "yarn": "yarn", "bun": "bunx"}


def read_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            v = json.load(fh)
        return v if isinstance(v, dict) else {}
    except (OSError, ValueError):
        return {}


def read_jsonc(path):
    """A tsconfig-style JSON file: comments and trailing commas allowed."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return {}
    # Strings first, so a "//" inside one (a URL) is kept; then comments.
    text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    try:
        v = json.loads(text)
        return v if isinstance(v, dict) else {}
    except ValueError:
        return {}


def rel_of(root, d):
    r = os.path.relpath(d, root).replace("\\", "/")
    return "." if r in ("", ".") else r


def pnpm_members(d):
    """Member folders listed in pnpm-workspace.yaml (its packages: list)."""
    try:
        with open(os.path.join(d, "pnpm-workspace.yaml"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    pats, inside = [], False
    for line in lines:
        if re.match(r"^packages\s*:", line):
            inside = True
            continue
        if inside:
            m = re.match(r"^\s+-\s*['\"]?([^'\"#]+?)['\"]?\s*(#.*)?$", line)
            if m:
                pats.append(m.group(1).strip())
            elif line.strip() and not line.startswith((" ", "\t")):
                break
    out = []
    for pattern in pats:
        if pattern.startswith("!"):
            continue
        out += [m for m in sorted(glob.glob(os.path.join(d, pattern))) if os.path.exists(os.path.join(m, "package.json"))]
    return out


def members_of(d):
    """Workspace member folders of a root: npm, yarn and bun workspaces, else pnpm's."""
    return workspace_members(d) or pnpm_members(d)


def ignored(root, rel):
    """Whether git ignores <rel> (a folder) in <root>; without git, whether a
    .gitignore line names its last part."""
    r = subprocess.run(["git", "-C", root, "check-ignore", "-q", "--no-index", rel + "/x"], capture_output=True)
    if r.returncode in (0, 1):
        return r.returncode == 0
    name = rel.rstrip("/").rsplit("/", 1)[-1]
    for gi in {os.path.join(root, ".gitignore"), os.path.join(root, os.path.dirname(rel), ".gitignore")}:
        try:
            with open(gi, encoding="utf-8") as fh:
                if any(line.strip().strip("/") in (name, name + "/*", "**/" + name) for line in fh):
                    return True
        except OSError:
            pass
    return False


def entry_paths(pkg):
    """The paths a package's main, module, types, typings and exports point at."""
    out = [pkg.get(k) for k in ("main", "module", "types", "typings")]

    def walk(v):
        if isinstance(v, str):
            out.append(v)
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, list):
            for x in v:
                walk(x)
    walk(pkg.get("exports"))
    return [p for p in out if isinstance(p, str)]


def shared_packages(root, ws_root):
    """[(rel folder, package name)] of the workspace members other members
    depend on, that have a build script and whose entry points sit in a
    gitignored build folder (dist/, build/, lib/, out/), in build order
    (a package after the shared packages it depends on)."""
    members = {}
    for m in members_of(ws_root):
        pkg = read_json(os.path.join(m, "package.json"))
        if pkg.get("name"):
            members[pkg["name"]] = (rel_of(root, m), pkg)
    deps_of = {n: {d for k in ("dependencies", "devDependencies", "peerDependencies")
                   for d in (p.get(k) or {}) if d in members and d != n} for n, (_, p) in members.items()}
    used = {d for ds in deps_of.values() for d in ds}
    shared = []
    for name in sorted(used):
        rel, pkg = members[name]
        if not (pkg.get("scripts") or {}).get("build"):
            continue
        outs = {p.lstrip("./").split("/", 1)[0] for p in entry_paths(pkg) if "/" in p.lstrip("./")}
        if any(o in BUILD_OUT and ignored(root, (rel + "/" if rel != "." else "") + o) for o in outs):
            shared.append(name)
    ordered, seen = [], set()

    def visit(n, path=()):
        if n in seen or n in path:
            return
        for d in sorted(deps_of[n] & set(shared)):
            visit(d, path + (n,))
        seen.add(n)
        ordered.append(n)
    for n in shared:
        visit(n)
    return [(members[n][0], n) for n in ordered]


def ws_build(pm, name):
    """The command that builds one workspace package from the workspace root."""
    return {"npm": f"npm --workspace {name} run build", "pnpm": f"pnpm --filter {name} run build",
            "yarn": f"yarn workspace {name} run build", "bun": f"bun run --filter {name} build"}[pm]


def ts_references(root):
    """(folders the root tsconfig.json references, the ones another referenced
    project references in turn: the shared ones)."""
    refs = [r.get("path") for r in read_jsonc(os.path.join(root, "tsconfig.json")).get("references") or []
            if isinstance(r, dict) and isinstance(r.get("path"), str)]
    dirs = []
    for p in refs:
        d = os.path.normpath(os.path.join(root, p))
        dirs.append(rel_of(root, os.path.dirname(d) if d.endswith(".json") else d))
    shared = []
    for d in dirs:
        cfg = os.path.join(root, d, "tsconfig.json")
        for r in read_jsonc(cfg).get("references") or []:
            if isinstance(r, dict) and isinstance(r.get("path"), str):
                t = os.path.normpath(os.path.join(root, d, r["path"]))
                t = rel_of(root, os.path.dirname(t) if t.endswith(".json") else t)
                if t not in shared:
                    shared.append(t)
    return dirs, shared


def globs_of(dirs):
    return [d + "/**" for d in dirs if d != "."] or ["**"]


def prebuild(root, dirs):
    """(steps, codegen steps, shared folders, notes): what a workspace runs after
    its dependency install and before typecheck or tests. Steps are
    {"dir", "cmd", "when_changed"}; a codegen step also says "after_merge_only"
    when its output is committed (a sync script copies sources into the tree).

    Shared workspace packages are built by the first of these that applies:
    turbo, nx, pnpm or lerna (the tool orders the build), TypeScript project
    references (tsc -b), else each shared package in dependency order. Code
    generation is detected besides: codegen-like package scripts, prisma,
    graphql-codegen, buf, go generate and a Makefile codegen target."""
    steps, notes, shared_dirs = [], [], []
    ws_root = os.path.join(root, ".")
    pm = pm_of(root) or "npm"
    shared = shared_packages(root, ws_root) if os.path.exists(os.path.join(root, "package.json")) else []
    names = [n for _, n in shared]
    shared_dirs = [d for d, _ in shared]
    x = EXEC.get(pm, "npx")
    if shared:
        when = globs_of(shared_dirs)
        if os.path.exists(os.path.join(root, "turbo.json")):
            steps.append({"dir": ".", "cmd": f"{x} turbo run build " + " ".join(f"--filter={n}" for n in names),
                          "when_changed": when})
            notes.append("turbo")
        elif os.path.exists(os.path.join(root, "nx.json")):
            steps.append({"dir": ".", "cmd": f"{x} nx run-many -t build --projects={','.join(names)}", "when_changed": when})
            notes.append("nx")
        elif os.path.exists(os.path.join(root, "pnpm-workspace.yaml")):
            steps.append({"dir": ".", "cmd": "pnpm " + " ".join(f"--filter {n}" for n in names) + " run build",
                          "when_changed": when})
            notes.append("pnpm")
        elif os.path.exists(os.path.join(root, "lerna.json")):
            steps.append({"dir": ".", "cmd": f"{x} lerna run build " + " ".join(f"--scope {n}" for n in names),
                          "when_changed": when})
            notes.append("lerna")
    refs, ref_shared = ts_references(root)
    if not steps and refs:
        steps.append({"dir": ".", "cmd": f"{x} tsc -b", "when_changed": globs_of(refs)})
        notes.append("TypeScript project references")
        shared_dirs = shared_dirs or ref_shared
    elif not steps and shared:
        steps += [{"dir": ".", "cmd": ws_build(pm, n), "when_changed": globs_of([d])} for d, n in shared]
        notes.append("workspace packages built to a gitignored folder")
    if shared:
        notes[-1] += f" ({', '.join(names)})"
    codegen = []
    gen_when = globs_of(shared_dirs) if shared_dirs else None
    seen = set()
    for rel in list(dirs) + [rel_of(root, m) for m in members_of(root)]:
        if rel in seen:
            continue
        seen.add(rel)
        d = os.path.join(root, rel)
        scripts, deps = scripts_of(d)
        dpm = pm_of(d) or pm
        for name, body in scripts.items():
            if CODEGEN.search(name) and not NOT_CODEGEN.search(name) and not re.search(r"--(watch|check)\b", str(body)):
                step = {"dir": rel, "cmd": f"{dpm} run {name}"}
                if gen_when:
                    step["when_changed"] = gen_when
                if re.search(r"(^|[:_-])sync$", name):
                    step["after_merge_only"] = True
                codegen.append(step)
        has_prisma = "prisma" in deps or "@prisma/client" in deps
        if has_prisma and not any("prisma" in str(b) for b in scripts.values()):
            codegen.append({"dir": rel, "cmd": f"{EXEC.get(dpm, 'npx')} prisma generate",
                            "when_changed": ["**/*.prisma"]})
        if "@graphql-codegen/cli" in deps and not any("graphql-codegen" in str(b) for b in scripts.values()):
            codegen.append({"dir": rel, "cmd": f"{EXEC.get(dpm, 'npx')} graphql-codegen",
                            "when_changed": ["**/*.graphql", "**/*.gql"]})
    if os.path.exists(os.path.join(root, "buf.gen.yaml")):
        codegen.append({"dir": ".", "cmd": "buf generate", "when_changed": ["**/*.proto"]})
    if os.path.exists(os.path.join(root, "go.mod")) and go_generates(root):
        codegen.append({"dir": ".", "cmd": "go generate ./...", "after_merge_only": True})
    target = make_codegen(root)
    if target:
        codegen.append({"dir": ".", "cmd": f"make {target}"})
    if codegen:
        notes.append("codegen: " + ", ".join(f"{c['dir']}: {c['cmd']}" for c in codegen))
    return steps, codegen, shared_dirs, notes


def go_generates(root, limit=2000):
    """Whether a Go file has a //go:generate line (looking at <limit> files at most)."""
    n = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP and not d.startswith(".")]
        for f in filenames:
            if f.endswith(".go"):
                n += 1
                if n > limit:
                    return False
                try:
                    with open(os.path.join(dirpath, f), encoding="utf-8", errors="ignore") as fh:
                        if any(line.startswith("//go:generate") for line in fh):
                            return True
                except OSError:
                    pass
    return False


def make_codegen(root):
    """A Makefile target named codegen, generate or gen, or None."""
    try:
        with open(os.path.join(root, "Makefile"), encoding="utf-8", errors="ignore") as fh:
            text = fh.read()
    except OSError:
        return None
    for t in ("codegen", "generate", "gen"):
        if re.search(rf"^{t}\s*:(?!=)", text, flags=re.M):
            return t
    return None


def prebuild_inputs(root):
    """What the prebuild detection reads besides lockfiles and scripts: the
    workspace lists, the members' names, entry points and internal deps, the
    monorepo tools' config and the tsconfig references. Empty for a repository
    with none of them, so its fingerprint is what it was before 0.23.0."""
    parts = []
    pkg = read_json(os.path.join(root, "package.json"))
    if pkg.get("workspaces"):
        parts.append(json.dumps(pkg["workspaces"], sort_keys=True))
    for m in members_of(root):
        mp = read_json(os.path.join(m, "package.json"))
        parts.append(json.dumps([rel_of(root, m), mp.get("name"), entry_paths(mp), mp.get("scripts") or {},
                                 sorted({**(mp.get("dependencies") or {}), **(mp.get("devDependencies") or {})})],
                                sort_keys=True))
    for f in ("turbo.json", "nx.json", "lerna.json", "pnpm-workspace.yaml", "buf.gen.yaml"):
        try:
            with open(os.path.join(root, f), "rb") as fh:
                parts.append(f + hashlib.sha256(fh.read()).hexdigest())
        except OSError:
            pass
    refs = read_jsonc(os.path.join(root, "tsconfig.json")).get("references")
    if refs:
        parts.append(json.dumps(refs, sort_keys=True))
    return parts


# Files whose change means the dependencies changed: any lockfile re-runs a
# when_changed step, and an install step without when_changed re-runs when
# its own folder's lockfile or manifest changed.
LOCK_NAMES = [x for x, _ in LOCKS] + ["Cargo.lock", "go.sum", "poetry.lock", "uv.lock", "Pipfile.lock"]
MANIFESTS = ["package-lock.json", "bun.lock", "bun.lockb", "pnpm-lock.yaml", "yarn.lock", "package.json",
             "requirements.txt", "pyproject.toml", "go.sum", "Cargo.lock"]


def glob_match(path, pattern):
    """A profile glob: one without "/" matches a file name at any depth; one
    with "/" matches the whole path, where * also crosses "/" and a leading
    **/ may match nothing."""
    path = path.replace("\\", "/")
    if "/" not in pattern:
        return fnmatch.fnmatchcase(path.rsplit("/", 1)[-1], pattern)
    if pattern.startswith("**/") and glob_match(path, pattern[3:]):
        return True
    return fnmatch.fnmatchcase(path, pattern)


def due(steps, files, kind, also=()):
    """[(run|skip, dir, cmd, why)] for the <kind> ("install" or "after_merge")
    steps after a merge that changed <files> (None: unknown, so all run).
    A step with when_changed runs when one of those globs or a lockfile
    matches a changed file. Without it, an after_merge step always runs (as
    before 0.23.0) and an install step runs when its folder's lockfile or
    manifest changed. An install step that is also in <also> (the
    after_merge steps) is skipped: it runs there."""
    out = []
    locks = [f for f in files or [] if f.rsplit("/", 1)[-1] in LOCK_NAMES]
    for st in steps or []:
        if not isinstance(st, dict) or not st.get("cmd"):
            continue
        d, cmd, when = st.get("dir") or ".", st["cmd"], st.get("when_changed")
        if kind == "install" and any(isinstance(a, dict) and (a.get("dir") or ".") == d and a.get("cmd") == cmd
                                     for a in also):
            out.append(("skip", d, cmd, "runs as an after-merge step"))
        elif files is None:
            out.append(("run", d, cmd, "the merged changes could not be read"))
        elif when:
            hit = [f for f in files if any(glob_match(f, g) for g in when)] or locks
            out.append(("run", d, cmd, f"changed: {hit[0]}") if hit else
                       ("skip", d, cmd, f"nothing in {', '.join(when)} or a lockfile changed"))
        elif kind == "after_merge":
            out.append(("run", d, cmd, "runs after every merge"))
        else:
            mine = [(d.strip("/") + "/" + m) if d not in (".", "") else m for m in MANIFESTS]
            hit = [f for f in files if f in mine]
            out.append(("run", d, cmd, f"changed: {hit[0]}") if hit else ("skip", d, cmd, "its lockfile and manifest are unchanged"))
    return out


def changed_since(path, rev):
    """Files changed between <rev> and HEAD in <path>, or None."""
    r = subprocess.run(["git", "-C", path, "diff", "--name-only", rev, "HEAD"], capture_output=True, text=True)
    return [x.strip() for x in r.stdout.splitlines() if x.strip()] if r.returncode == 0 else None


# Config files that make every test run: listed in the detected
# hotspots.force_full when the repository has one of the kind.
TEST_CONFIGS = ["vitest.config.*", "vitest.workspace.*", "jest.config.*", "bunfig.toml", "tsconfig*.json",
                "conftest.py", "pytest.ini"]


def migration_dirs(root, depth=4):
    """Folders named migrations, up to <depth> levels down, outside SKIP."""
    found = []
    for dirpath, dirnames, _ in os.walk(root):
        rel = rel_of(root, dirpath)
        level = 0 if rel == "." else rel.count("/") + 1
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP and not d.startswith(".")) if level < depth else []
        if os.path.basename(dirpath) == "migrations" and rel != ".":
            found.append(rel)
            dirnames[:] = []
    return found


def detect_hotspots(root, shared_dirs=None):
    """{"single_owner": [...], "force_full": [...]}: the shared packages
    (prebuild) and migrations folders go in both, since one unit owns them
    and a change there can break any test; the lockfiles and the test and
    TypeScript configs only force the full suite (two units may both touch a
    lockfile)."""
    if shared_dirs is None:
        shared_dirs = prebuild(root, node_dirs(root))[2]
    owned = [d + "/**" for d in shared_dirs if d != "."] + [d + "/**" for d in migration_dirs(root)]
    names = set()
    for dirpath, dirnames, filenames in os.walk(root):
        rel = rel_of(root, dirpath)
        dirnames[:] = [d for d in dirnames if d not in SKIP and not d.startswith(".")] if rel.count("/") < 2 else []
        names.update(filenames)
    locks = [n for n in LOCK_NAMES if n in names]
    configs = [c for c in TEST_CONFIGS if any(fnmatch.fnmatchcase(n, c) for n in names)]
    return {"single_owner": owned, "force_full": owned + locks + configs}


def hotspots(prof, root):
    """The profile's hotspots, each list it leaves out detected from the
    repository, so a profile written before 0.23.0 gets what detect would
    write."""
    h = (prof or {}).get("hotspots")
    h = h if isinstance(h, dict) else {}
    out = {}
    for key in ("single_owner", "force_full"):
        v = h.get(key)
        if isinstance(v, list):
            out[key] = [str(x) for x in v]
        else:
            if "detected" not in out:
                out["detected"] = detect_hotspots(root)
            out[key] = out["detected"][key]
    out.pop("detected", None)
    return out


def fingerprint(root):
    """Lockfiles, package scripts and the prebuild inputs (prebuild_inputs):
    when they change, the profile may be stale."""
    h = hashlib.sha256()
    for rel in node_dirs(root):
        d = os.path.join(root, rel)
        scripts, _ = scripts_of(d)
        h.update(f"{rel}|{pm_of(d)}|{json.dumps(scripts, sort_keys=True)}\n".encode())
    for f in ("pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml"):
        if os.path.exists(os.path.join(root, f)):
            h.update(f.encode())
    for part in prebuild_inputs(root):
        h.update(part.encode() + b"\n")
    return h.hexdigest()[:16]


def bun_tests(d):
    """(command for some test files, the full suite) in a bun package: bunx
    vitest when it declares vitest (bun test is bun's own runner and ignores
    vitest.config), its test script when it has one, bare bun test otherwise.
    affected.py's affected run makes the same choice."""
    try:
        with open(os.path.join(d, "package.json"), encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        text = ""
    if '"vitest"' in text:
        return "bunx vitest run", "bun run test"
    if (read_json(os.path.join(d, "package.json")).get("scripts") or {}).get("test"):
        return "bun run test", "bun run test"
    return "bun test", "bun test"


def files_test(d, pm, deps):
    """The command that runs some test files (<files>) in package folder <d>."""
    if pm == "bun":
        return bun_tests(d)[0] + " <files>"
    if "vitest" in deps:
        return "npx vitest run <files> --reporter=dot"
    if "jest" in deps:
        return "npx jest <files>"
    return f"{pm} test -- <files>"  # node --test, mocha, ...: the test script with the files appended


def typecheck_of(d, pm, scripts):
    if "typecheck" in scripts:
        return f"{pm} run typecheck"
    return "npx tsc --noEmit" if os.path.exists(os.path.join(d, "tsconfig.json")) else None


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
            members = {os.path.abspath(m) for m in members_of(d)}
            # In a workspace monorepo the runner is declared by a member: the
            # targeted checks run in the first member that has it and a test script.
            if not ({"vitest", "jest"} & set(deps)):
                for m in workspace_members(d):
                    ms, md = scripts_of(m)
                    if "test" in ms and {"vitest", "jest"} & set(md):
                        d, deps, scripts = m, md, ms
                        rel = os.path.relpath(m, root).replace("\\", "/")
                        break
            prof["targeted"] = {"dir": rel, "test": files_test(d, pm, deps), "typecheck": typecheck_of(d, pm, scripts)}
        elif prof["suite"] is not None and os.path.abspath(d) not in members and (
                pm == "bun" or "test" in scripts or "typecheck" in scripts):
            # A package folder with its own lockfile that the suite's workspace
            # does not reach (a separate app beside the workspace): its files
            # are checked with its own commands, and its suite runs beside the
            # main one wherever the full suite runs. bun has a runner of its
            # own (bun test) even without a test script.
            tests = pm == "bun" or "test" in scripts
            prof.setdefault("other_packages", []).append(
                {"dir": rel, "test": files_test(d, pm, deps) if tests else None,
                 "typecheck": typecheck_of(d, pm, scripts),
                 "suite": (bun_tests(d)[1] if pm == "bun" else f"{pm} run test") if tests else None})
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
    # Prebuild steps go after the dependency install, and again after a merge
    # when what they build changed (when_changed); a sync copies sources into
    # the tree, so it runs only after a merge, where its result is committed.
    steps, codegen, shared_dirs, notes = prebuild(root, dirs)
    for step in steps + codegen:
        entry = {k: v for k, v in step.items() if k != "after_merge_only"}
        if not step.get("after_merge_only"):
            prof["install"].append(dict(entry))
        prof["after_merge"].append(entry)
    if notes:
        prof["notes"] = "; ".join(filter(None, [prof["notes"], "prebuild: " + "; ".join(notes)]))
    prof["hotspots"] = detect_hotspots(root, shared_dirs)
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


def when_text(step):
    w = step.get("when_changed")
    return f" (after a merge only when {', '.join(w)} or a lockfile changed)" if w else ""


def show(prof):
    out = [f"base: {prof.get('base')}"]
    out += [f"install: {i['dir']}: {i['cmd']}{when_text(i)}" for i in prof.get("install") or []] or ["install: none"]
    out += [f"check {c['name']}: {c['dir']}: {c['cmd']}" for c in prof.get("checks") or []]
    s = prof.get("suite")
    out.append(f"full suite: {s['dir']}: {s['cmd']}" if s else "full suite: none")
    t = prof.get("targeted") or {}
    out.append(f"targeted: {t.get('dir')}: test `{t.get('test')}`, typecheck `{t.get('typecheck')}`" if t else "targeted: none")
    out += [f"other package {m.get('dir')}/: test `{m.get('test')}`, typecheck `{m.get('typecheck')}`, "
            f"suite `{m.get('suite')}`" for m in prof.get("other_packages") or [] if isinstance(m, dict)]
    out += [f"after merge: {c['dir']}: {c['cmd']}{when_text(c)}" for c in prof.get("after_merge") or []]
    h = prof.get("hotspots") or {}
    for key, label in (("single_owner", "one unit owns"), ("force_full", "full suite on")):
        if isinstance(h.get(key), list):
            out.append(f"hotspots, {label}: {', '.join(h[key]) or 'none'}")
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


def list_line(x):
    """One line of a list `get` prints: "[name<TAB>]dir<TAB>cmd" for a step,
    "dir<TAB>test<TAB>typecheck<TAB>suite" for an other_packages entry, a
    string as is."""
    if not isinstance(x, dict):
        return str(x)
    if "cmd" not in x:
        # "-" for a missing one: bash's read folds two tabs in a row into one.
        return "\t".join("-" if x.get(k) in (None, "") else str(x[k]) for k in ("dir", "test", "typecheck", "suite"))
    return (f"{x['name']}\t" if "name" in x else "") + f"{x.get('dir') or '.'}\t{x['cmd']}"


def effective(path):
    """The profile, or with none the one detect would write: what every
    script follows, so a project without a profile gets the same generic
    commands a first run would draft."""
    prof = load(path)
    return prof if prof is not None else detect(path)


def get(prof, key):
    v = prof
    for part in key.split("."):
        if not isinstance(v, dict) or v.get(part) is None:
            return None
        v = v[part]
    if isinstance(v, list):
        return "\n".join(list_line(x) for x in v)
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
    detect_missing = "--detect" in args
    args = [a for a in args if a != "--detect"]
    prof = effective(root) if detect_missing else load(root)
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
            print("PROFILE stale: lockfiles, package scripts or prebuild inputs changed since it was written; "
                  "re-detect and compare")
        elif not prof.get("confirmed"):
            print("PROFILE unconfirmed")
        else:
            print(f"PROFILE ok (confirmed {prof['confirmed']})")
        return 0
    if cmd == "hotspots":
        # hotspots <root> [single_owner|force_full] [--changed-since <rev>]:
        # with --changed-since, only the globs a file changed since <rev> matches.
        since = args[args.index("--changed-since") + 1] if "--changed-since" in args[:-1] else None
        rest = [a for i, a in enumerate(args[2:], 2) if a != "--changed-since" and args[i - 1] != "--changed-since"]
        files = changed_since(root, since) if since else None
        if since and files is None:
            return 1
        h = hotspots(prof, root)
        for key in [k for k in ("single_owner", "force_full") if not rest or rest[0] == k]:
            for g in h[key]:
                if files is None or any(glob_match(f, g) for f in files):
                    print(g if rest else f"{key}\t{g}")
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
    if cmd == "due":
        if len(args) < 4 or args[2] not in ("install", "after_merge"):
            print("usage: profile.py due <worktree> <install|after_merge> <rev>")
            return 2
        for line in due(prof.get(args[2]), changed_since(root, args[3]), args[2],
                        also=prof.get("after_merge") or [] if args[2] == "install" else ()):
            print("\t".join(line))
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
