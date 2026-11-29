"""The profile's detection on repository shapes other than one project's
layout: prebuild steps, when they re-run, and the hotspots. Run by
scripts/self-test.sh.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest

import sys

# Before anything else: no fixture may reach the caller's repository or
# settings (see isolation.py).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402
isolation.apply()

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(SKILL, "scripts")


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


profile = load("shapes_profile", "profile.py")


def read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text if isinstance(text, str) else json.dumps(text, indent=2))


def prepared_toml(tmp, prof, shape=None):
    """Runs prepare-worktree.sh --no-install on a repository pushed to a bare
    origin (shape(root) fills it, else one package.json) with <prof> as its
    profile (None: no profile), and returns the pinned bmad-build-auto.toml
    with the worktree path replaced by <wt>."""
    remote, root = os.path.join(tmp, "remote.git"), os.path.join(tmp, "pw")
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
    subprocess.run(["git", "clone", "-q", remote, root], check=True, capture_output=True)
    (shape or (lambda r: write(os.path.join(r, "package.json"), "{}")))(root)
    os.makedirs(os.path.join(root, "_bmad", "custom"), exist_ok=True)
    write(os.path.join(root, ".gitignore"), "node_modules/\ndist/\n_bmad/\n.claude/\n")
    g = ["git", "-C", root, "-c", "user.email=t@t", "-c", "user.name=t"]
    for args in (["add", "-A"], ["commit", "-qm", "init"], ["push", "-q", "origin", "HEAD"]):
        subprocess.run(g + args, check=True, capture_output=True)
    if prof is not None:
        profile.save(root, prof)
    env = dict(os.environ, BMAD_RUNS_DIR=os.path.join(tmp, "store"), BMAD_HEAVY_DIR=os.path.join(tmp, "heavy"))
    r = subprocess.run([shutil.which("bash"), os.path.join(SCRIPTS, "prepare-worktree.sh"), root, "u-1", "feat/u-1",
                        "--no-install"], capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    wt = os.path.join(root, ".claude", "worktrees", "u-1")
    return read(os.path.join(wt, "_bmad", "custom", "bmad-build-auto.toml")).replace(wt, "<wt>")


class Repo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "repo")
        os.makedirs(self.root)
        subprocess.run(["git", "init", "-q", "-b", "main", self.root], check=True)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def w(self, rel, text=""):
        write(os.path.join(self.root, rel), text)

    def detect(self):
        return profile.detect(self.root)

    def workspace(self, pm="npm", ignore="node_modules/\ndist/\n", entry="./dist/index.js"):
        """A root with api/ and web/ depending on packages/types, built to dist/."""
        lock = {"npm": "package-lock.json", "pnpm": "pnpm-lock.yaml", "yarn": "yarn.lock", "bun": "bun.lock"}[pm]
        self.w("package.json", {"name": "mono", "workspaces": ["api", "web", "packages/*"],
                                "scripts": {"test": "npm --workspaces run test"}})
        self.w(lock, "{}\n")
        self.w(".gitignore", ignore)
        self.w("packages/types/package.json", {"name": "@contoso/types", "main": entry,
                                               "scripts": {"build": "tsc"}})
        self.w("packages/util/package.json", {"name": "@contoso/util", "main": "./dist/index.js",
                                              "scripts": {"build": "tsc"},
                                              "dependencies": {"@contoso/types": "1"}})
        self.w("api/package.json", {"name": "api", "scripts": {"test": "vitest run"},
                                    "dependencies": {"@contoso/util": "1", "@contoso/types": "1"},
                                    "devDependencies": {"vitest": "2"}})
        self.w("web/package.json", {"name": "web", "scripts": {"test": "vitest run"},
                                    "dependencies": {"@contoso/types": "1"}})


class Prebuild(Repo):
    def test_shared_packages_built_to_a_gitignored_folder_build_in_dependency_order(self):
        self.workspace()
        prof = self.detect()
        builds = [s for s in prof["install"] if "run build" in s["cmd"]]
        # util depends on types, so types builds first; each re-runs only for its own folder.
        self.assertEqual(builds, [
            {"dir": ".", "cmd": "npm --workspace @contoso/types run build", "when_changed": ["packages/types/**"]},
            {"dir": ".", "cmd": "npm --workspace @contoso/util run build", "when_changed": ["packages/util/**"]}])
        self.assertEqual(prof["install"][0]["cmd"], "npm ci --no-audit --no-fund --loglevel=error")
        self.assertEqual([s for s in prof["after_merge"] if "run build" in s["cmd"]], builds)
        self.assertIn("workspace packages built to a gitignored folder", prof["notes"])

    def test_no_build_step_when_the_output_is_committed_or_nothing_depends_on_it(self):
        self.workspace(ignore="node_modules/\n")
        self.assertFalse([s for s in self.detect()["install"] if "run build" in s["cmd"]])
        self.tearDown()
        self.setUp()
        self.workspace(entry="./src/index.ts")
        cmds = [s["cmd"] for s in self.detect()["install"]]
        self.assertNotIn("npm --workspace @contoso/types run build", cmds)

    def test_each_package_manager_builds_a_workspace_package_its_own_way(self):
        for pm, want in (("pnpm", "pnpm --filter @contoso/types --filter @contoso/util run build"),
                         ("yarn", "yarn workspace @contoso/types run build"),
                         ("bun", "bun run --filter @contoso/types build")):
            with self.subTest(pm=pm):
                self.tearDown()
                self.setUp()
                self.workspace(pm)
                if pm == "pnpm":
                    self.w("pnpm-workspace.yaml", "packages:\n  - 'api'\n  - web\n  - \"packages/*\"\n")
                    self.w("package.json", {"name": "mono", "scripts": {"test": "pnpm -r test"}})
                self.assertIn(want, [s["cmd"] for s in self.detect()["install"]])

    def test_a_monorepo_tool_gets_the_build_and_the_shared_packages_are_listed(self):
        for tool, want in (("turbo.json", "npx turbo run build --filter=@contoso/types --filter=@contoso/util"),
                           ("nx.json", "npx nx run-many -t build --projects=@contoso/types,@contoso/util"),
                           ("lerna.json", "npx lerna run build --scope @contoso/types --scope @contoso/util")):
            with self.subTest(tool=tool):
                self.tearDown()
                self.setUp()
                self.workspace()
                self.w(tool, "{}\n")
                prof = self.detect()
                builds = [s for s in prof["install"] if "build" in s["cmd"]]
                self.assertEqual(builds, [{"dir": ".", "cmd": want,
                                           "when_changed": ["packages/types/**", "packages/util/**"]}])
                self.assertIn(tool.split(".")[0] + " (@contoso/types, @contoso/util)", prof["notes"])

    def test_typescript_project_references_build_with_tsc_b(self):
        self.w("package.json", {"name": "x", "scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "2"}})
        self.w("package-lock.json", "{}")
        self.w("tsconfig.json", '{\n  // solution file\n  "files": [],\n  "references": [{"path": "./packages/core"},'
                                ' {"path": "packages/app/tsconfig.json"},],\n}\n')
        self.w("packages/core/tsconfig.json", '{"compilerOptions": {"composite": true}}')
        self.w("packages/app/tsconfig.json", '{"references": [{"path": "../core"}]}')
        prof = self.detect()
        step = {"dir": ".", "cmd": "npx tsc -b", "when_changed": ["packages/core/**", "packages/app/**"]}
        self.assertIn(step, prof["install"])
        self.assertIn(step, prof["after_merge"])
        self.assertEqual(profile.ts_references(self.root), (["packages/core", "packages/app"], ["packages/core"]))

    def test_codegen_scripts_prisma_and_a_makefile_target(self):
        self.workspace()
        self.w("api/package.json", {"name": "api", "scripts": {"codegen": "graphql-codegen", "db:generate": "drizzle-kit generate",
                                                               "gen:watch": "x --watch", "contracts:check": "x --check"},
                                    "dependencies": {"@contoso/types": "1", "@prisma/client": "5"}})
        self.w("web/package.json", {"name": "web", "scripts": {"contracts:sync": "node scripts/sync.mjs", "sync": "rsync -a x y"},
                                    "dependencies": {"@contoso/types": "1"}})
        self.w("Makefile", "codegen:\n\tpython gen.py\nX := 1\n")
        prof = self.detect()
        shared = ["packages/types/**"]  # api no longer depends on util
        codegen = {"dir": "api", "cmd": "npm run codegen", "when_changed": shared}
        sync = {"dir": "web", "cmd": "npm run contracts:sync", "when_changed": shared}
        prisma = {"dir": "api", "cmd": "npx prisma generate", "when_changed": ["**/*.prisma"]}
        make = {"dir": ".", "cmd": "make codegen"}
        for step in (codegen, prisma, make):
            self.assertIn(step, prof["install"])
            self.assertIn(step, prof["after_merge"])
        # A sync copies sources into the tree: after a merge only, where it is committed.
        self.assertIn(sync, prof["after_merge"])
        self.assertNotIn(sync, prof["install"])
        cmds = " ".join(s["cmd"] for s in prof["after_merge"])
        for not_codegen in ("db:generate", "gen:watch", "contracts:check", "run sync"):
            self.assertNotIn(not_codegen, cmds)

    def test_a_single_package_app_gets_no_prebuild(self):
        self.w("package.json", {"name": "x", "scripts": {"test": "vitest run", "build": "vite build"},
                                "devDependencies": {"vitest": "2"}})
        self.w("package-lock.json", "{}")
        prof = self.detect()
        self.assertEqual(prof["install"], [{"dir": ".", "cmd": "npm ci --no-audit --no-fund --loglevel=error"}])
        self.assertEqual(prof["after_merge"], [])
        self.assertNotIn("prebuild", prof["notes"])

    def test_show_lists_the_prebuild_steps_for_the_approval_table(self):
        self.workspace()
        profile.save(self.root, self.detect())
        r = subprocess.run(["python3", os.path.join(SCRIPTS, "profile.py"), "show", self.root],
                           capture_output=True, text=True)
        self.assertIn("install: .: npm --workspace @contoso/types run build (after a merge only when "
                      "packages/types/** or a lockfile changed)", r.stdout)
        self.assertIn("after merge: .: npm --workspace @contoso/util run build", r.stdout)


class Stale(Repo):
    def check(self):
        r = subprocess.run(["python3", os.path.join(SCRIPTS, "profile.py"), "check", self.root],
                           capture_output=True, text=True)
        return r.stdout.split(":")[0].strip()

    def test_a_change_to_prebuild_inputs_makes_the_profile_stale(self):
        self.workspace()
        self.w("tsconfig.json", '{"references": [{"path": "packages/types"}]}')
        profile.save(self.root, self.detect())
        subprocess.run(["python3", os.path.join(SCRIPTS, "profile.py"), "confirm", self.root], check=True,
                       capture_output=True)
        self.assertTrue(self.check().startswith("PROFILE ok"))
        for rel, text in (("turbo.json", "{}"), ("nx.json", "{}"),
                          ("packages/types/package.json", {"name": "@contoso/types", "main": "./lib/index.js",
                                                           "scripts": {"build": "tsc"}}),
                          ("package.json", {"name": "mono", "workspaces": ["api", "packages/*"],
                                            "scripts": {"test": "npm --workspaces run test"}}),
                          ("tsconfig.json", '{"references": [{"path": "packages/util"}]}')):
            with self.subTest(changed=rel):
                before = profile.fingerprint(self.root)
                self.w(rel, text)
                self.assertNotEqual(profile.fingerprint(self.root), before)
                self.assertEqual(self.check(), "PROFILE stale")

    def test_a_repository_without_prebuild_inputs_keeps_its_old_fingerprint(self):
        # Hashes of a confirmed profile written before 0.23.0 stay valid.
        self.w("package.json", {"name": "x", "scripts": {"test": "jest"}})
        self.w("package-lock.json", "{}")
        self.assertEqual(profile.prebuild_inputs(self.root), [])



class Hotspots(Repo):
    """packages/contracts was named in affected.py, the intake rule and the
    worker's suite text; each project's own hotspots now come from its profile."""

    def migrations(self):
        self.w("db/migrations/0001_init.sql", "select 1;\n")
        self.w("api/vitest.config.ts", "export default {}\n")
        self.w("tsconfig.json", "{}\n")

    def test_detect_puts_shared_packages_and_migrations_in_both_and_configs_in_force_full(self):
        self.workspace()
        self.migrations()
        h = self.detect()["hotspots"]
        owned = ["packages/types/**", "packages/util/**", "db/migrations/**"]
        self.assertEqual(h["single_owner"], owned)
        # Two units may both touch a lockfile; it still runs everything.
        self.assertEqual(h["force_full"], owned + ["package-lock.json", "vitest.config.*", "tsconfig*.json"])

    def test_a_profile_without_hotspots_gets_the_detected_ones(self):
        self.workspace()
        self.migrations()
        detected = profile.detect_hotspots(self.root)
        self.assertEqual(profile.hotspots({"base": "main"}, self.root), detected)
        self.assertEqual(profile.hotspots(None, self.root), detected)
        mine = profile.hotspots({"hotspots": {"single_owner": ["schema/**"]}}, self.root)
        self.assertEqual(mine, {"single_owner": ["schema/**"], "force_full": detected["force_full"]})

    def test_the_affected_run_follows_the_profiles_force_full(self):
        affected = load("shapes_affected", "affected.py")
        self.w("package.json", {"name": "x", "scripts": {"test": "vitest run"}, "devDependencies": {"vitest": "2"}})
        self.w("schema/user.ts", "1\n")
        self.assertEqual(affected.tests(self.root, "BASE", ["schema/user.ts"])[0][2],
                         "npx vitest run --changed BASE --passWithNoTests --reporter=dot")
        profile.save(self.root, {"base": "main", "suite": {"dir": ".", "cmd": "npm run test"},
                                 "hotspots": {"single_owner": [], "force_full": ["schema/**"]}})
        out = affected.tests(self.root, "BASE", ["schema/user.ts"])
        self.assertEqual(out, [("RUN", ".", "npm run test", "a path that forces the full suite changed: schema/user.ts")])

    def test_the_intake_template_names_the_single_owner_hotspots(self):
        self.workspace()
        self.migrations()
        runs = os.path.join(self.tmp, "runs")
        write(os.path.join(self.tmp, "p.txt"), "build it\n")
        subprocess.run(["python3", os.path.join(SCRIPTS, "intake.py"), "new", runs, "s1", "--prompt-file",
                        os.path.join(self.tmp, "p.txt"), "--root", self.root], check=True, capture_output=True)
        text = read(os.path.join(runs, "s1-intake.md"))
        self.assertIn("one unit owns all changes to each single-owner hotspot: packages/types/**, packages/util/**, "
                      "db/migrations/**>", text)

    def test_show_lists_the_hotspots_and_set_corrects_them(self):
        self.workspace()
        profile.save(self.root, self.detect())
        py = os.path.join(SCRIPTS, "profile.py")
        out = subprocess.run(["python3", py, "show", self.root], capture_output=True, text=True).stdout
        self.assertIn("hotspots, one unit owns: packages/types/**, packages/util/**", out)
        self.assertIn("hotspots, full suite on: packages/types/**, packages/util/**, package-lock.json", out)
        subprocess.run(["python3", py, "set", self.root, "hotspots.single_owner", '["packages/types/**"]'],
                       check=True, capture_output=True)
        out = subprocess.run(["python3", py, "hotspots", self.root, "single_owner"], capture_output=True, text=True).stdout
        self.assertEqual(out.split(), ["packages/types/**"])


    def test_the_worker_facts_name_the_projects_hotspots(self):
        toml = prepared_toml(self.tmp, {"base": "main", "suite": {"dir": ".", "cmd": "npm run test"},
                                        "hotspots": {"single_owner": ["schema/**"],
                                                     "force_full": ["schema/**", "jest.config.*"]}})
        self.assertIn("(this project's hotspots: schema/**, jest.config.*; in any project also migrations", toml)
        self.assertIn("single-owner hotspots (schema/**)", toml)
        self.assertNotIn("packages/contracts", toml)


BASH = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")


class WhenChanged(Repo):
    """after_merge re-ran every step after every merge; a step with
    when_changed re-runs only when its paths or a lockfile changed."""

    def setUp(self):
        super().setUp()
        self.log = os.path.join(self.tmp, "ran.txt")
        self.env = dict(GIT_ENV, BMAD_HEAVY_DIR=os.path.join(self.tmp, "heavy"))
        self.w(".gitignore", ".claude/\n")
        self.w("packages/types/index.ts", "1\n")
        self.w("api/a.ts", "1\n")
        self.w("package-lock.json", "{}\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")
        self.installed = self.git("rev-parse", "HEAD")

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True,
                              env=GIT_ENV).stdout.strip()

    def step(self, name, **kw):
        # In a child shell: merge-units.sh sends an install step's own output to /dev/null.
        return dict({"dir": ".", "cmd": f"sh -c 'echo {name} >> \"{self.log}\"'"}, **kw)

    def merge(self, prof, rel, *extra):
        profile.save(self.root, dict({"base": "main"}, **prof))
        self.git("checkout", "-q", "-B", "u1", "main")
        self.w(rel, "2\n")
        self.git("commit", "-qam", "u1")
        self.git("checkout", "-q", "-B", "int", "main")
        if os.path.exists(self.log):
            os.remove(self.log)
        r = subprocess.run([BASH, os.path.join(SCRIPTS, "merge-units.sh"), self.root, *extra, "u1:unit one"],
                           capture_output=True, text=True, env=self.env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        ran = read(self.log).split() if os.path.exists(self.log) else []
        return r.stdout, ran

    def test_a_step_runs_only_when_its_paths_or_a_lockfile_changed(self):
        prof = {"after_merge": [self.step("types", when_changed=["packages/types/**"]), self.step("always")]}
        out, ran = self.merge(prof, "packages/types/index.ts")
        self.assertEqual(ran, ["types", "always"])
        out, ran = self.merge(prof, "api/a.ts")
        # A step without when_changed keeps running after every merge.
        self.assertEqual(ran, ["always"])
        self.assertIn("skipped (nothing in packages/types/** or a lockfile changed)", out)
        out, ran = self.merge(prof, "package-lock.json")
        self.assertEqual(ran, ["types", "always"])

    def test_a_prebuild_install_step_runs_once_after_the_reinstall(self):
        build = self.step("build", when_changed=["packages/types/**"])
        prof = {"install": [self.step("install"), build], "after_merge": [build]}
        out, ran = self.merge(prof, "package-lock.json", "--installed", self.installed)
        # The reinstall first, the build once (as an after-merge step), not twice.
        self.assertEqual(ran, ["install", "build"])
        self.assertLess(out.index("DEPS reinstalled: ."), out.index("AFTER_MERGE .:"))
        out, ran = self.merge(prof, "api/a.ts", "--installed", self.installed)
        self.assertEqual(ran, [])
        self.assertIn("DEPS unchanged", out)

    def test_due_runs_everything_when_the_diff_cannot_be_read(self):
        steps = [self.step("a", when_changed=["x/**"])]
        self.assertEqual(profile.due(steps, None, "after_merge")[0][0], "run")
        self.assertEqual(profile.due([self.step("i")], ["web/package.json"], "install")[0][0], "skip")
        self.assertEqual(profile.due([dict(self.step("i"), dir="web")], ["web/package.json"], "install")[0][0], "run")

    def test_globs(self):
        for path, pattern, want in (("a/b/package-lock.json", "package-lock.json", True),
                                    ("migrations/1.sql", "**/migrations/**", True),
                                    ("db/migrations/1.sql", "**/migrations/**", True),
                                    ("packages/types/src/x.ts", "packages/types/**", True),
                                    ("packages/typesx/a.ts", "packages/types/**", False),
                                    ("api/tsconfig.build.json", "tsconfig*.json", True)):
            self.assertEqual(profile.glob_match(path, pattern), want, (path, pattern))



# --- The hive-factory shape: the layout the 0.22.4 scripts hard-coded. -------

def hive_factory(root):
    """A repository laid out like hive-factory: an npm workspace (api/ and
    packages/contracts, built to a gitignored dist/ that api imports), a bun
    app in apps/ beside it with a contracts sync script, and migrations."""
    j = lambda o: json.dumps(o, indent=2)  # noqa: E731
    files = {
        "package.json": j({"name": "hive-factory", "private": True, "workspaces": ["api", "packages/*"],
                           "scripts": {"build": "npm --workspace @hive/contracts run build && npm --workspace @hive/api run build",
                                       "typecheck": "npm --workspaces --if-present run typecheck",
                                       "test": "npm --workspaces --if-present run test",
                                       "db:migrate": "npm --workspace @hive/api run db:migrate"}}),
        "package-lock.json": "{}\n",
        "api/package.json": j({"name": "@hive/api", "scripts": {"build": "nest build", "typecheck": "tsc --noEmit",
                                                               "test": "vitest run", "lint": "eslint src",
                                                               "db:generate": "drizzle-kit generate"},
                               "dependencies": {"@hive/contracts": "0.1.0"}, "devDependencies": {"vitest": "2"}}),
        "api/vitest.config.ts": "export default {}\n", "api/tsconfig.json": "{}\n",
        "api/src/a.ts": "export const a = 1\n", "api/src/a.test.ts": "test\n",
        "packages/contracts/package.json": j({"name": "@hive/contracts", "main": "./dist/index.js",
                                              "types": "./dist/index.d.ts",
                                              "scripts": {"build": "tsc -p tsconfig.json", "typecheck": "tsc --noEmit"}}),
        "packages/contracts/tsconfig.json": "{}\n", "packages/contracts/src/index.ts": "export const s = 1\n",
        "apps/package.json": j({"name": "web", "scripts": {"build": "vite build", "lint": "eslint .",
                                                          "typecheck": "tsc --noEmit", "test": "bun test",
                                                          "contracts:sync": "node scripts/sync-contracts.mjs",
                                                          "contracts:check": "node scripts/sync-contracts.mjs --check"}}),
        "apps/bun.lock": "\n", "apps/tsconfig.json": "{}\n",
        "apps/scripts/sync-contracts.mjs": "// copies the contracts sources into src/contracts\n",
        "apps/src/contracts/index.ts": "export const s = 1\n",
        "apps/src/b.ts": "export const b = 1\n", "apps/src/b.test.ts": "test\n",
        "compose/db/migrations/0001_init.sql": "select 1;\n",
        ".gitignore": "node_modules/\ndist/\nbuild/\n.env\ncoverage/\n_bmad/\n.claude/\n",
    }
    for rel, text in files.items():
        write(os.path.join(root, rel), text)


# What the 0.22.4 scripts ran on hive_factory() with no profile, captured from
# that code (commit 2d5aef0): install-deps.sh --apps, merge-units.sh
# --installed <init> after one branch changed the given file, affected.py
# tests for the given change, and prepare-worktree.sh's targeted and suite
# commands ("<wt>" is the worktree). Calls are "<command> @ <dir>".
LEGACY = {
    "install": ["npm ci --no-audit --no-fund --loglevel=error @ .", "npm --workspace @hive/contracts run build @ .",
                "bun install --frozen-lockfile @ apps"],
    "merge": {"packages/contracts/src/index.ts": ["node apps/scripts/sync-contracts.mjs @ .",
                                                   "npm --workspace @hive/contracts run build @ ."],
              "package-lock.json": ["npm ci --no-audit --no-fund --loglevel=error @ .",
                                    "npm --workspace @hive/contracts run build @ ."],
              "api/src/a.ts": []},
    "affected": {
        "api/src/a.ts": [("api", "npx vitest run --changed BASE --passWithNoTests --reporter=dot")],
        "apps/src/b.ts": [("apps", "bun run test ./src/b.test.ts")],
        "packages/contracts/src/index.ts": [(".", "npm test"), ("apps", "bun run test")],
        "compose/db/migrations/0002_x.sql": [(".", "npm test"), ("apps", "bun run test")]},
    "full_suite": [(".", "npm test"), ("apps", "bun run test")],
    "prepare": ["`cd <wt>/api && npx vitest run <files> --reporter=dot`", "`cd <wt>/apps && bun run test <files>`",
                "'cd <wt>/apps && bun run typecheck'", "`cd <wt> && npm test` and `cd <wt>/apps && bun run test`"],
}
# The same commands spelled the way detect spells them; nothing else differs.
SAME = {"npm test": "npm run test",
        # apps/package.json's contracts:sync is `node scripts/sync-contracts.mjs`, run in apps/.
        "node apps/scripts/sync-contracts.mjs @ .": "bun run contracts:sync @ apps"}


def same(text):
    for old, new in SAME.items():
        text = text.replace(old, new)
    return text


class HiveFactoryShape(unittest.TestCase):
    """AC-3: run through the profile detect writes for it, a hive-factory-shaped
    repository chooses the commands the 0.22.4 legacy path chose."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = os.path.join(self.tmp, "repo")
        hive_factory(self.root)
        self.bin = os.path.join(self.tmp, "bin")
        self.calls = os.path.join(self.tmp, "calls.txt")
        for tool in ("npm", "bun", "node", "npx", "bunx"):
            write(os.path.join(self.bin, tool), f'#!/usr/bin/env bash\nd=${{PWD#{self.root}}}; d=${{d#/}}\n'
                                                f'echo "{tool} $* @ ${{d:-.}}" >> "{self.calls}"\n')
            os.chmod(os.path.join(self.bin, tool), 0o755)
        self.env = dict(GIT_ENV, PATH=self.bin + os.pathsep + os.environ["PATH"],
                        BMAD_RUNS_DIR=os.path.join(self.tmp, "store"), BMAD_HEAVY_DIR=os.path.join(self.tmp, "heavy"))
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "init")
        self.init = self.git("rev-parse", "HEAD")
        self.prof = profile.detect(self.root)
        profile.save(self.root, self.prof)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], check=True, capture_output=True, text=True,
                              env=GIT_ENV).stdout.strip()

    def run_script(self, *args):
        if os.path.exists(self.calls):
            os.remove(self.calls)
        r = subprocess.run([BASH, os.path.join(SCRIPTS, args[0]), *args[1:]], capture_output=True, text=True,
                           env=self.env, cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout, read(self.calls).splitlines() if os.path.exists(self.calls) else []

    def test_install_and_prebuild(self):
        _, calls = self.run_script("install-deps.sh", self.root)
        self.assertEqual(sorted(calls), sorted(LEGACY["install"]))
        # The prebuild runs after the root install, as the contracts build did.
        self.assertLess(calls.index(LEGACY["install"][0]), calls.index(LEGACY["install"][1]))

    def test_after_a_merge(self):
        for path, legacy in LEGACY["merge"].items():
            with self.subTest(changed=path):
                self.git("checkout", "-q", "-B", "u1", "main")
                write(os.path.join(self.root, path), "changed\n")
                self.git("commit", "-qam", "u1")
                self.git("checkout", "-q", "-B", "int", "main")
                out, calls = self.run_script("merge-units.sh", self.root, "--installed", self.init, "u1:unit one")
                want = [same(c) for c in legacy]
                if path == "package-lock.json":
                    # A lockfile change re-runs every when_changed step; the
                    # sync, which 0.22.4 tied to the sources alone, comes too.
                    want.append("bun run contracts:sync @ apps")
                self.assertEqual(sorted(calls), sorted(want), out)
                self.assertIn("HOTSPOTS changed: packages/contracts/**" if "contracts" in path else "HOTSPOTS unchanged", out)

    def test_affected_tests_and_the_full_suite(self):
        affected = load("hive_affected", "affected.py")
        for path, legacy in LEGACY["affected"].items():
            got = [(d, c) for _, d, c, _ in affected.tests(self.root, "BASE", [path])]
            self.assertEqual(got, [(d, same(c)) for d, c in legacy], path)
        self.assertEqual(affected.full_suite(self.root), [(d, same(c)) for d, c in LEGACY["full_suite"]])

    def test_the_worker_facts(self):
        toml = prepared_toml(self.tmp, self.prof, hive_factory)
        for legacy in LEGACY["prepare"]:
            self.assertIn(same(legacy), toml)
        self.assertIn("this project's hotspots: packages/contracts/**, compose/db/migrations/**", toml)

    def test_a_profile_written_before_the_new_fields_keeps_working(self):
        # AC-4: no hotspots, no other_packages, no when_changed (as 0.22.4 wrote it).
        old = {k: v for k, v in self.prof.items() if k not in ("hotspots", "other_packages")}
        old["install"] = [{"dir": s["dir"], "cmd": s["cmd"]} for s in old["install"]]
        old["after_merge"] = [{"dir": "apps", "cmd": "bun run contracts:sync"}]
        profile.save(self.root, old)
        affected = load("hive_affected_old", "affected.py")
        # The hotspots are detected, so the shared package still forces the full suite.
        out = affected.tests(self.root, "BASE", ["packages/contracts/src/index.ts"])
        self.assertEqual([(d, c) for _, d, c, _ in out], [(".", "npm run test")])
        self.git("checkout", "-q", "-B", "u1", "main")
        write(os.path.join(self.root, "api/src/a.ts"), "changed\n")
        self.git("commit", "-qam", "u1")
        self.git("checkout", "-q", "-B", "int", "main")
        out, calls = self.run_script("merge-units.sh", self.root, "--installed", self.init, "u1:unit one")
        # A step without when_changed runs after every merge, as before.
        self.assertEqual(calls, ["bun run contracts:sync @ apps"], out)

    def test_without_a_profile_the_scripts_choose_the_same(self):
        # No profile at all (a project the setup never saw): the same commands.
        os.remove(profile.path_of(self.root))
        _, calls = self.run_script("install-deps.sh", self.root)
        self.assertEqual(sorted(calls), sorted(LEGACY["install"]))
        affected = load("hive_affected_np", "affected.py")
        self.assertEqual(affected.full_suite(self.root), [(d, same(c)) for d, c in LEGACY["full_suite"]])


class NoProjectInTheSkill(unittest.TestCase):
    """AC-1: no non-test file of the plugin names one project's package or
    layout; such facts are detected into the profile."""

    def test_no_project_names(self):
        plugin = os.path.dirname(os.path.dirname(SKILL))
        hits = []
        for dirpath, dirnames, filenames in os.walk(plugin):
            dirnames[:] = [d for d in dirnames if d not in ("tests", "__pycache__", ".git")]
            for f in filenames:
                path = os.path.join(dirpath, f)
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    for n, line in enumerate(fh, 1):
                        if any(word in line for word in ("@hive/", "hive-factory", "packages/contracts")):
                            hits.append(f"{os.path.relpath(path, plugin)}:{n}: {line.strip()}")
        self.assertEqual(hits, [])


class LegacyInstall(unittest.TestCase):
    """A project listed with "legacy": true ran without a profile, on the
    commands the scripts hard-coded; setup.sh now writes it one, once."""

    def test_setup_writes_the_profile_with_the_old_database_defaults(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = os.path.join(tmp, "repo")
        hive_factory(root)
        write(os.path.join(root, ".env"), "DATABASE_URL=postgres://u:p@localhost:5432/hive\n")
        write(os.path.join(root, "_bmad", "scripts", "render_skill.py"))
        write(os.path.join(root, ".claude", "skills", "bmad-build-auto", "SKILL.md"))
        subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
        store = os.path.join(tmp, "store")
        write(os.path.join(store, "install", "installs.json"), {"targets": [{"root": root, "legacy": True}]})
        env = dict(os.environ, BMAD_RUNS_DIR=store)
        r = subprocess.run([BASH, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True, text=True, env=env)
        self.assertIn("PROFILE written for this legacy install (detected commands, plus its old database defaults)",
                      r.stdout, r.stderr)
        prof = profile.load(root)
        self.assertIsNone(prof["confirmed"])  # shown in the approval table first
        self.assertIn({"dir": ".", "cmd": "npm --workspace @hive/contracts run build",
                       "when_changed": ["packages/contracts/**"]}, prof["install"])
        self.assertEqual({k: prof["database"].get(k) for k in ("per_worktree", "port", "test_suffix", "migrate")},
                         {"per_worktree": True, "port": 55432, "test_suffix": "_test",
                          "migrate": {"dir": ".", "cmd": "npm run db:migrate"}})
        self.assertIn("hive_owner", prof["database"]["template_sql"])
        # Written once: a second setup leaves the profile alone.
        r = subprocess.run([BASH, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True, text=True, env=env)
        self.assertNotIn("PROFILE written", r.stdout)



# --- Six repository shapes (change 5): detect's install, after_merge and
# hotspots for each, and no script output that names a project it lacks. ----

NPM_CI = "npm ci --no-audit --no-fund --loglevel=error"


def single_app(root):
    write(os.path.join(root, "package.json"), {"name": "shop", "scripts": {"test": "vitest run", "build": "vite build"},
                                               "devDependencies": {"vitest": "2"}})
    write(os.path.join(root, "package-lock.json"), "{}\n")
    write(os.path.join(root, "vite.config.ts"), "export default {}\n")
    write(os.path.join(root, "src", "a.ts"), "export const a = 1\n")


def pnpm_workspace(root):
    write(os.path.join(root, "package.json"), {"name": "mono", "private": True, "scripts": {"test": "pnpm -r test"}})
    write(os.path.join(root, "pnpm-lock.yaml"), "lockfileVersion: '9.0'\n")
    write(os.path.join(root, "pnpm-workspace.yaml"), "packages:\n  - 'apps/*'\n  - 'packages/*'\n")
    write(os.path.join(root, ".gitignore"), "node_modules\ndist\n")
    write(os.path.join(root, "packages", "types", "package.json"),
          {"name": "@contoso/types", "exports": {".": {"types": "./dist/index.d.ts", "default": "./dist/index.js"}},
           "scripts": {"build": "tsc"}})
    write(os.path.join(root, "apps", "web", "package.json"),
          {"name": "web", "scripts": {"test": "vitest run"}, "dependencies": {"@contoso/types": "workspace:*"},
           "devDependencies": {"vitest": "2"}})
    write(os.path.join(root, "db", "migrations", "001_init.sql"), "select 1;\n")


def turbo_monorepo(root):
    write(os.path.join(root, "package.json"), {"name": "turbo-mono", "private": True, "workspaces": ["apps/*", "packages/*"],
                                               "scripts": {"test": "turbo run test"}, "devDependencies": {"turbo": "2"}})
    write(os.path.join(root, "package-lock.json"), "{}\n")
    write(os.path.join(root, "turbo.json"), '{"tasks": {"build": {"dependsOn": ["^build"]}}}\n')
    write(os.path.join(root, ".gitignore"), "node_modules/\n**/dist/\n.turbo/\n")
    write(os.path.join(root, "packages", "ui", "package.json"),
          {"name": "@contoso/ui", "main": "./dist/index.js", "scripts": {"build": "tsup"}})
    write(os.path.join(root, "packages", "config", "package.json"), {"name": "@contoso/config", "main": "./index.js"})
    write(os.path.join(root, "apps", "site", "package.json"),
          {"name": "site", "scripts": {"test": "jest"}, "dependencies": {"@contoso/ui": "*", "@contoso/config": "*"},
           "devDependencies": {"jest": "29"}})
    write(os.path.join(root, "apps", "site", "jest.config.js"), "module.exports = {}\n")


def ts_references(root):
    write(os.path.join(root, "package.json"), {"name": "refs", "scripts": {"test": "vitest run"},
                                               "devDependencies": {"vitest": "2", "typescript": "5"}})
    write(os.path.join(root, "package-lock.json"), "{}\n")
    write(os.path.join(root, "tsconfig.json"), '{"files": [], "references": [{"path": "./packages/core"}, {"path": "./packages/cli"}]}\n')
    write(os.path.join(root, "packages", "core", "tsconfig.json"), '{"compilerOptions": {"composite": true}}\n')
    write(os.path.join(root, "packages", "cli", "tsconfig.json"), '{"references": [{"path": "../core"}]}\n')


def python_codegen(root):
    write(os.path.join(root, "pyproject.toml"), "[project]\nname = 'svc'\nversion = '0.1.0'\n")
    write(os.path.join(root, "Makefile"), "codegen:\n\tdatamodel-codegen --input schema.json --output svc/models.py\n")
    write(os.path.join(root, "svc", "migrations", "0001_init.py"), "\n")
    write(os.path.join(root, "tests", "conftest.py"), "\n")


def hive_shaped(root):
    hive_factory(root)


SHAPES = {
    "single-package app": (single_app, {
        "install": [{"dir": ".", "cmd": NPM_CI}],
        "after_merge": [],
        "hotspots": {"single_owner": [], "force_full": ["package-lock.json"]}}),
    "pnpm workspace, shared types in dist/": (pnpm_workspace, {
        "install": [{"dir": ".", "cmd": "pnpm install --frozen-lockfile"},
                    {"dir": ".", "cmd": "pnpm --filter @contoso/types run build", "when_changed": ["packages/types/**"]}],
        "after_merge": [{"dir": ".", "cmd": "pnpm --filter @contoso/types run build", "when_changed": ["packages/types/**"]}],
        "hotspots": {"single_owner": ["packages/types/**", "db/migrations/**"],
                     "force_full": ["packages/types/**", "db/migrations/**", "pnpm-lock.yaml"]}}),
    "turbo monorepo": (turbo_monorepo, {
        "install": [{"dir": ".", "cmd": NPM_CI},
                    {"dir": ".", "cmd": "npx turbo run build --filter=@contoso/ui", "when_changed": ["packages/ui/**"]}],
        "after_merge": [{"dir": ".", "cmd": "npx turbo run build --filter=@contoso/ui", "when_changed": ["packages/ui/**"]}],
        "hotspots": {"single_owner": ["packages/ui/**"],
                     "force_full": ["packages/ui/**", "package-lock.json", "jest.config.*"]}}),
    "TypeScript project references": (ts_references, {
        "install": [{"dir": ".", "cmd": NPM_CI},
                    {"dir": ".", "cmd": "npx tsc -b", "when_changed": ["packages/core/**", "packages/cli/**"]}],
        "after_merge": [{"dir": ".", "cmd": "npx tsc -b", "when_changed": ["packages/core/**", "packages/cli/**"]}],
        "hotspots": {"single_owner": ["packages/core/**"],
                     "force_full": ["packages/core/**", "package-lock.json", "tsconfig*.json"]}}),
    "Python with a codegen step": (python_codegen, {
        "install": [{"dir": ".", "cmd": "pip install -e ."}, {"dir": ".", "cmd": "make codegen"}],
        "after_merge": [{"dir": ".", "cmd": "make codegen"}],
        "hotspots": {"single_owner": ["svc/migrations/**"], "force_full": ["svc/migrations/**", "conftest.py"]}}),
    "hive-factory shape": (hive_shaped, {
        "install": [{"dir": ".", "cmd": NPM_CI}, {"dir": "apps", "cmd": "bun install --frozen-lockfile"},
                    {"dir": ".", "cmd": "npm --workspace @hive/contracts run build",
                     "when_changed": ["packages/contracts/**"]}],
        "after_merge": [{"dir": ".", "cmd": "npm --workspace @hive/contracts run build",
                         "when_changed": ["packages/contracts/**"]},
                        {"dir": "apps", "cmd": "bun run contracts:sync", "when_changed": ["packages/contracts/**"]}],
        "hotspots": {"single_owner": ["packages/contracts/**", "compose/db/migrations/**"],
                     "force_full": ["packages/contracts/**", "compose/db/migrations/**", "bun.lock",
                                    "package-lock.json", "vitest.config.*", "tsconfig*.json"]}}),
}
PROJECT_WORDS = ("@hive", "packages/contracts", "hive-factory")


class Shapes(unittest.TestCase):
    def build(self, shape):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        root = os.path.join(tmp, "repo")
        os.makedirs(root)
        subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
        SHAPES[shape][0](root)
        return tmp, root

    def test_detect_writes_the_expected_install_after_merge_and_hotspots(self):
        for shape, (_, want) in SHAPES.items():
            with self.subTest(shape=shape):
                _, root = self.build(shape)
                prof = profile.detect(root)
                self.assertEqual({k: prof[k] for k in want}, want)

    def test_no_script_output_names_a_project_the_repository_lacks(self):
        affected = load("shapes_affected_words", "affected.py")
        for shape, (fill, _) in SHAPES.items():
            with self.subTest(shape=shape):
                tmp, root = self.build(shape)
                profile.save(root, profile.detect(root))
                out = subprocess.run(["python3", os.path.join(SCRIPTS, "profile.py"), "show", root],
                                     capture_output=True, text=True).stdout
                out += json.dumps(affected.tests(root, "BASE", ["package-lock.json"]))
                out += prepared_toml(tmp, profile.load(root), fill)
                has = any(w in json.dumps(profile.detect(root)) for w in PROJECT_WORDS)
                named = [w for w in PROJECT_WORDS if w in out]
                if shape == "hive-factory shape":
                    self.assertTrue(has and named)  # the fixture has them, so they show
                else:
                    self.assertEqual(named, [], shape)



class NoPython(unittest.TestCase):
    """Every command comes from the profile now, so a script that cannot read
    it stops instead of installing nothing or telling the worker the project
    runs no tests."""

    def test_the_scripts_stop_without_a_python_to_read_the_profile(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        stubs = os.path.join(tmp, "stubs")
        for name in ("python3", "python", "py"):
            write(os.path.join(stubs, name), "#!/bin/sh\nexit 1\n")
            os.chmod(os.path.join(stubs, name), 0o755)
        root = os.path.join(tmp, "repo")
        single_app(root)
        subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
        env = dict(GIT_ENV, PATH=stubs + os.pathsep + os.environ["PATH"], BMAD_HEAVY_DIR=os.path.join(tmp, "heavy"))
        for args in (["install-deps.sh", root], ["verify.sh", root], ["merge-units.sh", root],
                     ["prepare-worktree.sh", root, "u1", "b1", "--no-install"]):
            with self.subTest(script=args[0]):
                r = subprocess.run([BASH, os.path.join(SCRIPTS, args[0]), *args[1:]], capture_output=True, text=True,
                                   env=env)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn("no Python 3 to read the project profile", r.stderr)


if __name__ == "__main__":
    unittest.main()
