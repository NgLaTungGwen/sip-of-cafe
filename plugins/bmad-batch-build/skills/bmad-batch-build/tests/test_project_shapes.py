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

for _var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
             "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
    os.environ.pop(_var, None)

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(SKILL, "scripts")


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


profile = load("shapes_profile", "profile.py")


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text if isinstance(text, str) else json.dumps(text, indent=2))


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
        self.w("web/package.json", {"name": "web", "scripts": {"contracts:sync": "node scripts/sync.mjs"},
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
        for not_codegen in ("db:generate", "gen:watch", "contracts:check"):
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
        ran = open(self.log).read().split() if os.path.exists(self.log) else []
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


if __name__ == "__main__":
    unittest.main()
