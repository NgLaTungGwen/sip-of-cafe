"""The scripts on repositories that are not laid out like hive-factory.

Each case builds a small fake repository, puts a fake npm/bun on PATH that
only records its calls, and runs the real script. Run by scripts/self-test.sh.
"""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

# Fixture repositories must never reach the caller's repository through an
# inherited GIT_DIR (tests run inside `git rebase --exec` once wrote fixture
# config into the developer's repo), even when this file runs on its own.
for _var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
             "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
    os.environ.pop(_var, None)

SKILL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(SKILL, "scripts")
PLUGIN = os.path.dirname(os.path.dirname(SKILL))
BASH = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
TAB = chr(9)


def write(path, text=""):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


class Layouts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.repo = os.path.join(self.tmp, "repo")
        self.bin = os.path.join(self.tmp, "bin")
        self.calls = os.path.join(self.tmp, "calls.txt")
        for tool in ("npm", "bun", "pnpm", "yarn"):
            write(os.path.join(self.bin, tool), f'#!/usr/bin/env bash\necho "{tool} $* @ $(pwd)" >> "{self.calls}"\n')
            os.chmod(os.path.join(self.bin, tool), 0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_script(self, *args):
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"],
                   BMAD_RUNS_DIR=os.path.join(self.tmp, "store"), BMAD_HEAVY_DIR=os.path.join(self.tmp, "heavy"))
        r = subprocess.run([BASH, os.path.join(SCRIPTS, args[0]), *args[1:]], capture_output=True, text=True, env=env)
        calls = open(self.calls, encoding="utf-8").read().splitlines() if os.path.exists(self.calls) else []
        return r, calls

    def test_root_lockfile_installs_once_at_the_root(self):
        # hive-factory and HealthPro: the original behaviour, unchanged.
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "app", "package-lock.json"), "{}")
        r, calls = self.run_script("install-deps.sh", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c.split(" @ ")[0] for c in calls], ["npm ci --no-audit --no-fund --loglevel=error"])

    def test_packages_without_a_root_lockfile_install_where_their_lockfiles_are(self):
        # ioc: packages in app/, no lockfile at the root; plus a bun package.
        write(os.path.join(self.repo, "app", "package.json"), '{"name": "app"}')
        write(os.path.join(self.repo, "app", "package-lock.json"), "{}")
        write(os.path.join(self.repo, "web", "bun.lock"), "")
        write(os.path.join(self.repo, "app", "node_modules", "dep", "package-lock.json"), "{}")
        r, calls = self.run_script("install-deps.sh", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        got = sorted((c.split(" @ ")[0], os.path.basename(c.split(" @ ")[1])) for c in calls)
        self.assertEqual(got, [("bun install --frozen-lockfile", "web"),
                               ("npm ci --no-audit --no-fund --loglevel=error", "app")])

    def test_verify_runs_each_package_folders_own_scripts(self):
        write(os.path.join(self.repo, "app", "package.json"),
              '{"name": "app", "scripts": {"test": "x", "typecheck": "x"}}')
        write(os.path.join(self.repo, "app", "package-lock.json"), "{}")
        r, calls = self.run_script("verify.sh", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(c.split(" @ ")[0] for c in calls), ["npm run test", "npm run typecheck"])
        self.assertIn("app-test.rc:0", r.stdout)


def git(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class Profile(Layouts):
    """The project profile (profile.py) and the scripts that follow it."""

    def profile(self, *args):
        r = subprocess.run(["python", os.path.join(SCRIPTS, "profile.py"), *args], capture_output=True, text=True)
        return r.returncode, r.stdout.replace("\r", "")

    def ioc_like(self):
        write(os.path.join(self.repo, "app", "package.json"), json.dumps(
            {"name": "app", "scripts": {"test": "vitest run", "typecheck": "tsc --noEmit", "lint": "eslint ."},
             "devDependencies": {"vitest": "2"}}))
        write(os.path.join(self.repo, "app", "package-lock.json"), "{}")

    def test_detect_an_app_folder_repository(self):
        self.ioc_like()
        self.profile("detect", self.repo, "--write")
        prof = json.load(open(os.path.join(self.repo, ".claude", "bmad-batch-project.json"), encoding="utf-8"))
        self.assertEqual(prof["install"], [{"dir": "app", "cmd": "npm ci --no-audit --no-fund --loglevel=error"}])
        self.assertEqual(prof["suite"], {"dir": "app", "cmd": "npm run test"})
        self.assertEqual(prof["targeted"]["test"], "npx vitest run <files> --reporter=dot")
        self.assertEqual(sorted(c["name"] for c in prof["checks"]), ["app-lint", "app-test", "app-typecheck"])
        self.assertIsNone(prof["confirmed"])

    def test_detect_finds_the_test_runner_in_a_workspace_member(self):
        write(os.path.join(self.repo, "package.json"), json.dumps(
            {"name": "mono", "workspaces": ["api", "web"], "scripts": {"test": "npm -w api test"}}))
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "api", "package.json"), json.dumps(
            {"name": "api", "scripts": {"test": "jest"}, "devDependencies": {"jest": "29"}}))
        self.profile("detect", self.repo, "--write")
        prof = json.load(open(os.path.join(self.repo, ".claude", "bmad-batch-project.json"), encoding="utf-8"))
        self.assertEqual(prof["targeted"]["dir"], "api")
        self.assertEqual(prof["targeted"]["test"], "npx jest <files>")

    def test_check_walks_none_unconfirmed_ok_stale(self):
        self.ioc_like()
        self.assertEqual(self.profile("check", self.repo)[1].split()[:2], ["PROFILE", "none"])
        self.profile("detect", self.repo, "--write")
        self.assertIn("PROFILE unconfirmed", self.profile("check", self.repo)[1])
        self.profile("confirm", self.repo)
        self.assertIn("PROFILE ok", self.profile("check", self.repo)[1])
        write(os.path.join(self.repo, "app", "package.json"), '{"name": "app", "scripts": {"test": "jest"}}')
        self.assertIn("PROFILE stale", self.profile("check", self.repo)[1])

    def test_install_and_verify_follow_the_profile(self):
        self.ioc_like()
        self.profile("detect", self.repo, "--write")
        path = os.path.join(self.repo, ".claude", "bmad-batch-project.json")
        prof = json.load(open(path, encoding="utf-8"))
        # As the orchestrator would after reading "use bun" in the repo's docs.
        prof["install"] = [{"dir": "app", "cmd": "bun install --frozen-lockfile"}]
        prof["checks"] = [{"name": "types", "dir": "app", "cmd": "bun run typecheck"}]
        json.dump(prof, open(path, "w", encoding="utf-8"))
        r, calls = self.run_script("install-deps.sh", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c.split(" @ ")[0] for c in calls], ["bun install --frozen-lockfile"])
        os.remove(self.calls)
        r, calls = self.run_script("verify.sh", self.repo)
        # No check runs the full suite, so verify adds it (fix-flaky-login-token:
        # the api suite never ran in synthesis because "checks" left it out).
        self.assertEqual(sorted(c.split(" @ ")[0] for c in calls), ["bun run typecheck", "npm run test"])
        self.assertIn("types.rc:0", r.stdout)
        self.assertIn("suite.rc:0", r.stdout)

    def test_verify_runs_the_suite_once_when_a_check_already_runs_it(self):
        self.ioc_like()
        self.profile("detect", self.repo, "--write")  # checks include app-test = the suite
        r, calls = self.run_script("verify.sh", self.repo)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c.split(" @ ")[0] for c in calls].count("npm run test"), 1)
        self.assertNotIn("suite.rc", r.stdout)

    def prepared(self, with_profile):
        # With a profile the base is the repository's own default branch
        # (develop here); without one it stays origin/main, as it always was.
        remote = os.path.join(self.tmp, "remote.git")
        git("init", "-q", "--bare", "-b", "develop" if with_profile else "main", remote)
        git("clone", "-q", remote, self.repo)
        os.makedirs(os.path.join(self.repo, "_bmad", "custom"))
        self.ioc_like()
        write(os.path.join(self.repo, ".env"), "DATABASE_URL=postgres://u:p@db.example:5432/app\n")
        write(os.path.join(self.repo, ".gitignore"), ".env\n_bmad/\n.claude/\n")
        git("add", "-A", cwd=self.repo)
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=self.repo)
        git("push", "-q", "origin", "HEAD", cwd=self.repo)
        if with_profile:
            self.profile("detect", self.repo, "--write")
        r, _ = self.run_script("prepare-worktree.sh", self.repo, "u-1", "feat/u-1", "--no-install")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        wt = os.path.join(self.repo, ".claude", "worktrees", "u-1")
        toml = open(os.path.join(wt, "_bmad", "custom", "bmad-build-auto.toml"), encoding="utf-8").read()
        return wt, toml, open(os.path.join(wt, ".env"), encoding="utf-8").read()

    def test_prepare_worktree_pins_the_profile_commands(self):
        wt, toml, env = self.prepared(with_profile=True)
        # The unit runs its affected tests; the profile's suite only on a force-full path.
        self.assertIn("affected-tests.sh " + wt.replace("\\", "/"), toml.replace("\\", "/"))
        self.assertIn("&& npm run test`", toml)
        self.assertIn("/u-1/app && npx vitest run <files> --reporter=dot", toml)
        self.assertNotIn("/u-1 && npm test", toml)
        # The base is the profile's (origin/HEAD is develop here), and the
        # database URL is left alone: per_worktree is hive-factory's setup.
        self.assertIn("db.example:5432", env)
        branch = subprocess.run(["git", "-C", wt, "log", "-1", "--format=%D"], capture_output=True, text=True).stdout
        self.assertIn("develop", branch)

    def test_a_project_without_a_suite_gets_no_suite_instructions(self):
        import tomllib
        remote = os.path.join(self.tmp, "remote.git")
        git("init", "-q", "--bare", "-b", "main", remote)
        git("clone", "-q", remote, self.repo)
        os.makedirs(os.path.join(self.repo, "_bmad", "custom"))
        write(os.path.join(self.repo, "package.json"), "{}")
        write(os.path.join(self.repo, ".gitignore"), "_bmad/\n.claude/\n")
        git("add", "-A", cwd=self.repo)
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=self.repo)
        git("push", "-q", "origin", "main", cwd=self.repo)
        write(os.path.join(self.repo, ".claude", "bmad-batch-project.json"), json.dumps(
            {"base": "main", "install": [], "checks": [], "suite": None,
             "targeted": {"dir": ".", "test": None, "typecheck": "npm run typecheck"}}))
        r, _ = self.run_script("prepare-worktree.sh", self.repo, "u-1", "feat/u-1", "--no-install")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        path = os.path.join(self.repo, ".claude", "worktrees", "u-1", "_bmad", "custom", "bmad-build-auto.toml")
        doc = tomllib.load(open(path, "rb"))["workflow"]
        facts = " ".join(doc["persistent_facts"])
        self.assertIn("no full test suite to run", facts)
        self.assertNotIn("npm test", facts)
        self.assertIn("runs no tests", doc["implementation_handoff"])
        self.assertIn("launch a new `haiku-implementer`", facts)

    def test_verify_apps_runs_the_apps_test_suite_unless_no_test(self):
        # hive-factory: root npm test never reaches apps/, PR Validation runs its bun test.
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "apps", "package.json"), '{"name": "web"}')
        write(os.path.join(self.repo, "apps", "bun.lock"), "")
        os.makedirs(os.path.join(self.repo, "apps", "node_modules"))
        r, calls = self.run_script("verify.sh", self.repo, "--apps")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        apps = [c.split(" @ ")[0] for c in calls if c.replace("\\", "/").endswith("/apps")]
        self.assertEqual(apps, ["bun run typecheck", "bun test"])
        self.assertIn("apps-test.rc:0", r.stdout)
        self.assertIn("apps.rc:0", r.stdout)
        os.remove(self.calls)
        r, calls = self.run_script("verify.sh", self.repo, "--apps", "--no-test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c.split(" @ ")[0] for c in calls if c.startswith("bun ")], ["bun run typecheck"])
        self.assertNotIn("apps-test.rc", r.stdout)

    def test_verify_apps_runs_the_apps_test_script_when_it_has_one(self):
        # ti-port: threat-intel's apps/ tests are "vitest run --coverage", and
        # bun test is bun's own runner, which ignores vitest.config.
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "apps", "package.json"),
              '{"name": "web", "scripts": {"test": "vitest run --coverage"}}')
        write(os.path.join(self.repo, "apps", "bun.lock"), "")
        os.makedirs(os.path.join(self.repo, "apps", "node_modules"))
        r, calls = self.run_script("verify.sh", self.repo, "--apps")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        apps = [c.split(" @ ")[0] for c in calls if c.replace("\\", "/").endswith("/apps")]
        self.assertEqual(apps, ["bun run typecheck", "bun run test"])
        self.assertIn("apps-test.rc:0", r.stdout)

    def fail_on(self, word):
        # The fake npm and bun exit 2 when their arguments contain <word>.
        for tool in ("npm", "bun"):
            write(os.path.join(self.bin, tool), f'#!/usr/bin/env bash\necho "{tool} $* @ $(pwd)" >> "{self.calls}"\n'
                  f'case "$*" in *{word}*) exit 2 ;; esac\n')
            os.chmod(os.path.join(self.bin, tool), 0o755)

    def test_verify_exits_1_when_a_check_fails(self):
        # sonar-zero-5: apps.rc:2, yet bg.sh wait printed "verify: ok", because
        # verify.sh always exited 0.
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "apps", "package.json"), '{"name": "web"}')
        os.makedirs(os.path.join(self.repo, "apps", "node_modules"))
        self.fail_on("typecheck")
        r, _ = self.run_script("verify.sh", self.repo, "--apps", "--no-test")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("apps.rc:2", r.stdout)
        self.fail_on("nothing-matches")
        r, _ = self.run_script("verify.sh", self.repo, "--apps", "--no-test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_verify_apps_installs_apps_first_when_it_has_no_node_modules(self):
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "apps", "package.json"), '{"name": "web", "scripts": {"lint": "eslint ."}}')
        write(os.path.join(self.repo, "apps", "bun.lock"), "")
        r, calls = self.run_script("verify.sh", self.repo, "--apps", "--no-test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        apps = [c.split(" @ ")[0] for c in calls if c.replace("\\", "/").endswith("/apps")]
        self.assertEqual(apps, ["bun install --frozen-lockfile", "bun run typecheck", "bun run lint"])
        self.assertIn("apps-lint.rc:0", r.stdout)

    def test_verify_runs_the_pipelines_ratchets_with_their_caps(self):
        # sonar-zero-5: api lint passed locally at 1548 warnings; PR Validation
        # caps it at API_MAX_WARNINGS=1546.
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "apps", "package.json"), '{"name": "web", "scripts": {"lint": "eslint ."}}')
        os.makedirs(os.path.join(self.repo, "apps", "node_modules"))
        write(os.path.join(self.repo, "pipeline", "pr-validation.yml"), """variables:
  - name: API_MAX_WARNINGS
    value: "1546"
  - name: WEB_MAX_WARNINGS
    value: "9"
jobs:
  - job: api
    steps:
      - script: npm --workspace @hive/api run lint -- --max-warnings $(API_MAX_WARNINGS)
        displayName: "api: eslint"
        workingDirectory: $(Build.SourcesDirectory)
      - script: bun run lint --max-warnings $(WEB_MAX_WARNINGS)
        workingDirectory: $(Build.SourcesDirectory)/apps
      - script: npm run knip -- --max-issues $(UNSET_CAP)
""")
        self.fail_on("1546")
        r, calls = self.run_script("verify.sh", self.repo, "--apps", "--no-test")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("ratchet-api-max-warnings.rc:2", r.stdout)
        self.assertIn("ratchet-web-max-warnings.rc:0", r.stdout)
        cmds = [c.split(" @ ")[0] for c in calls]
        # After the build, which type-aware lint needs; the apps cap replaces
        # the plain apps lint; a cap with no value is skipped.
        self.assertLess(cmds.index("npm run build"), cmds.index("npm --workspace @hive/api run lint -- --max-warnings 1546"))
        self.assertIn("bun run lint --max-warnings 9", cmds)
        self.assertNotIn("bun run lint", cmds)
        self.assertFalse(any("knip" in c for c in cmds))
        self.assertNotIn("apps-lint.rc", r.stdout)

    def test_ci_ratchets_reads_github_workflows(self):
        write(os.path.join(self.repo, "web", "package.json"), "{}")
        write(os.path.join(self.repo, ".github", "workflows", "ci.yml"), """env:
  WEB_MAX: 4
jobs:
  lint:
    steps:
      - name: lint
        working-directory: web
        run: npx eslint . --max-warnings ${{ env.WEB_MAX }}
""")
        r = subprocess.run(["python", os.path.join(SCRIPTS, "ci-ratchets.py"), self.repo], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "ratchet-web-max" + TAB + "web" + TAB + "npx eslint . --max-warnings 4", r.stderr)

    def test_verify_no_test_skips_the_suite(self):
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        r, calls = self.run_script("verify.sh", self.repo, "--no-test")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("npm test", [c.split(" @ ")[0] for c in calls])
        self.assertIn("npm run build", [c.split(" @ ")[0] for c in calls])

    def test_prepare_worktree_without_a_profile_keeps_the_original_commands(self):
        wt, toml, env = self.prepared(with_profile=False)
        self.assertIn("/u-1 && npm test`", toml)
        import tomllib
        tomllib.loads(toml)  # still valid TOML
        self.assertIn("127.0.0.1:55432", env)


class AffectedVerify(Layouts):
    """verify.sh runs only what the branch changed, never the same passed check
    twice on one tree, and fails when the test database is down (run evidence:
    a 9-minute verify for a YAML-only change, verify run 4 times in one
    synthesis, 12 DB suite files skipped while verify said ok)."""

    def repo_on_origin(self, apps=True):
        remote = os.path.join(self.tmp, "remote.git")
        git("init", "-q", "--bare", "-b", "main", remote)
        git("clone", "-q", remote, self.repo)
        write(os.path.join(self.repo, "package.json"), '{"name": "x"}')
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "api", "src", "a.ts"), "export const a = 1\n")
        write(os.path.join(self.repo, "README.md"), "x\n")
        if apps:
            write(os.path.join(self.repo, "apps", "package.json"), '{"name": "web"}')
            write(os.path.join(self.repo, "apps", "bun.lock"), "")
            write(os.path.join(self.repo, "apps", "src", "b.ts"), "export const b = 1\n")
        write(os.path.join(self.repo, ".gitignore"), "node_modules/\n.env\n")
        self.commit("init")
        git("push", "-q", "origin", "HEAD", cwd=self.repo)
        os.makedirs(os.path.join(self.repo, "apps", "node_modules"), exist_ok=True)

    def commit(self, msg):
        git("add", "-A", cwd=self.repo)
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", msg, cwd=self.repo)

    def cmds(self, calls):
        return [c.split(" @ ")[0] for c in calls]

    def verify(self, *args):
        if os.path.exists(self.calls):
            os.remove(self.calls)
        return self.run_script("verify.sh", self.repo, *args)

    def test_a_docs_and_yaml_change_runs_no_check(self):
        self.repo_on_origin()
        write(os.path.join(self.repo, "README.md"), "changed\n")
        write(os.path.join(self.repo, "pipeline", "ci.yml"), "jobs: []\n")
        self.commit("docs")
        r, calls = self.verify("--apps")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(calls, [])
        self.assertIn("only docs, YAML or scripts changed", r.stdout)
        self.assertIn("no checks selected", r.stdout)

    def test_an_api_change_runs_the_root_checks_and_not_apps(self):
        self.repo_on_origin()
        write(os.path.join(self.repo, "api", "src", "a.ts"), "export const a = 2\n")
        self.commit("api")
        r, calls = self.verify("--apps")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(self.cmds(calls)), ["npm run build", "npm run typecheck", "npm test"])
        self.assertIn("run  test: changed: api/src/a.ts", r.stdout)
        self.assertIn("skip apps-test: nothing under apps/ changed", r.stdout)

    def test_an_apps_change_checks_apps_even_without_the_flag(self):
        self.repo_on_origin()
        write(os.path.join(self.repo, "apps", "src", "b.ts"), "export const b = 2\n")
        self.commit("apps")
        r, calls = self.verify()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.cmds(calls), ["bun run typecheck", "bun test"])
        self.assertIn("skip test: nothing outside apps/, infra/ changed", r.stdout)

    def test_a_lockfile_or_full_forces_everything(self):
        self.repo_on_origin()
        write(os.path.join(self.repo, "package-lock.json"), '{"v": 2}')
        self.commit("deps")
        r, calls = self.verify()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(self.cmds(calls)),
                         ["bun run typecheck", "bun test", "npm run build", "npm run typecheck", "npm test"])
        self.assertIn("forces the full run changed: package-lock.json", r.stdout)
        # --full on a docs-only change runs everything too (the cache aside: a
        # new commit is a new tree).
        write(os.path.join(self.repo, "README.md"), "changed\n")
        self.commit("docs")
        r, calls = self.verify("--full")
        self.assertIn("npm test", self.cmds(calls))

    def test_a_passed_check_is_not_run_twice_on_the_same_tree(self):
        self.repo_on_origin(apps=False)
        write(os.path.join(self.repo, "api", "src", "a.ts"), "export const a = 2\n")
        self.commit("api")
        self.fail_on("typecheck")
        r, calls = self.verify()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("build-typecheck.rc:2", r.stdout)
        r, calls = self.verify()
        # The failed check runs again, the passed one is reused.
        self.assertEqual(sorted(self.cmds(calls)), ["npm run build", "npm run typecheck"])
        self.assertIn("cached: test", r.stdout)
        self.assertIn("test.rc:0", r.stdout)
        # Uncommitted changes turn the cache off.
        write(os.path.join(self.repo, "api", "src", "c.ts"), "x\n")
        r, calls = self.verify()
        self.assertIn("npm test", self.cmds(calls))
        self.assertIn("cache: off", r.stdout)
        # --only re-runs just the named check.
        os.remove(os.path.join(self.repo, "api", "src", "c.ts"))
        r, calls = self.verify("--only", "build-typecheck")
        self.assertEqual(sorted(self.cmds(calls)), ["npm run build", "npm run typecheck"])
        self.assertNotIn("test.rc", r.stdout)

    def fail_on(self, word):
        Profile.fail_on(self, word)

    def test_a_known_base_failure_is_named(self):
        self.repo_on_origin(apps=False)
        write(os.path.join(self.repo, "api", "src", "a.ts"), "export const a = 2\n")
        self.commit("api")
        subprocess.run(["python", os.path.join(SCRIPTS, "affected.py"), "known", self.repo, "--base", "origin/main",
                        "test", "flaky clock test, fails on main too"], check=True, capture_output=True)
        self.fail_on("test")
        r, _ = self.verify()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("known-on-base: test (origin/main", r.stdout)
        self.assertIn("flaky clock test", r.stdout)

    def test_a_database_that_does_not_answer_fails_the_verify(self):
        import socket
        self.repo_on_origin(apps=False)
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        write(os.path.join(self.repo, ".env"), f"DATABASE_URL=postgres://u:p@localhost:{port}/app\n")
        write(os.path.join(self.repo, "api", "src", "a.ts"), "export const a = 2\n")
        self.commit("api")
        r, calls = self.verify()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("database.rc:1", r.stdout)
        self.assertIn(f"nothing answers at 127.0.0.1:{port}", r.stdout)
        self.assertNotIn("npm test", self.cmds(calls))
        self.assertIn("npm run build", self.cmds(calls))
        # With the port answering, the suite runs.
        srv = socket.socket()
        srv.bind(("127.0.0.1", port))
        srv.listen(5)
        try:
            r, calls = self.verify()
        finally:
            srv.close()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("npm test", self.cmds(calls))


class WorktreeDatabase(unittest.TestCase):
    """1.2: every worktree's test database is cloned from one migrated template
    per run, since a shared one let parallel suites delete each other's rows
    (FK, 409 and duplicate-key failures that pass alone). docker and npm are
    fakes on PATH, so no test reaches a real Postgres."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bin = os.path.join(self.tmp, "bin")
        self.docker = os.path.join(self.tmp, "docker.txt").replace("\\", "/")
        self.npm = os.path.join(self.tmp, "npm.txt").replace("\\", "/")
        write(os.path.join(self.bin, "docker"),
              f'#!/usr/bin/env bash\necho "${{@: -1}}" >> "{self.docker}"\n'
              'if [ -n "${FAKE_DOCKER_FAIL:-}" ]; then case "$*" in *"$FAKE_DOCKER_FAIL"*) exit 1 ;; esac; fi\nexit 0\n')
        write(os.path.join(self.bin, "npm"),
              f'#!/usr/bin/env bash\necho "npm $* | $DATABASE_URL | $MIGRATION_DATABASE_URL" >> "{self.npm}"\n')
        for f in ("docker", "npm"):
            os.chmod(os.path.join(self.bin, f), 0o755)
        self.repo = os.path.join(self.tmp, "repo").replace("\\", "/")
        remote = os.path.join(self.tmp, "remote.git")
        git("init", "-q", "--bare", "-b", "main", remote)
        git("clone", "-q", remote, self.repo)
        os.makedirs(os.path.join(self.repo, "_bmad", "custom"))
        write(os.path.join(self.repo, "package.json"), '{"name": "x", "scripts": {"db:migrate": "m"}}')
        write(os.path.join(self.repo, ".env"),
              "DATABASE_URL=postgres://hive_app:a@localhost:55432/hive_factory\n"
              "MIGRATION_DATABASE_URL=postgres://hive_owner:o@localhost:55432/hive_factory\n")
        write(os.path.join(self.repo, ".gitignore"), ".env\n_bmad/\n.claude/\n")
        git("add", "-A", cwd=self.repo)
        git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=self.repo)
        git("push", "-q", "origin", "HEAD", cwd=self.repo)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_it(self, script, *args, **env):
        e = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], BMAD_DB_RETRY_PAUSE="0",
                 BMAD_RUNS_DIR=os.path.join(self.tmp, "store"), BMAD_HEAVY_DIR=os.path.join(self.tmp, "heavy"), **env)
        return subprocess.run([BASH, os.path.join(SCRIPTS, script), *args], capture_output=True, text=True, env=e)

    def calls(self, which=None):
        p = which or self.docker
        return open(p, encoding="utf-8").read().splitlines() if os.path.exists(p) else []

    def prepare(self, *extra, **env):
        r = self.run_it("prepare-worktree.sh", self.repo, "u-1", "feat/u-1", "--no-install", *extra, **env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        wt = os.path.join(self.repo, ".claude", "worktrees", "u-1")
        return r, open(os.path.join(wt, ".env"), encoding="utf-8").read()

    def profiled(self):
        py = ["python", os.path.join(SCRIPTS, "profile.py")]
        subprocess.run(py + ["detect", self.repo, "--write"], check=True, capture_output=True)
        subprocess.run(py + ["set", self.repo, "database.migrate", '{"dir": ".", "cmd": "npm run db:migrate"}'],
                       check=True, capture_output=True)
        prof = json.load(open(os.path.join(self.repo, ".claude", "bmad-batch-project.json"), encoding="utf-8"))
        self.assertIs(prof["database"]["per_worktree"], True)  # on by default now

    def test_the_template_is_migrated_once_from_the_main_checkout(self):
        r = self.run_it("db-template.sh", self.repo, "Run-1")
        self.assertEqual(r.stdout.strip(), "DB-TEMPLATE hive_pb_run_1_template", r.stderr)
        sql = self.calls()
        self.assertIn("CREATE DATABASE hive_pb_run_1_template", sql)
        self.assertIn("GRANT CONNECT ON DATABASE hive_pb_run_1_template TO hive_owner, hive_app", sql)
        self.assertTrue(any(s.startswith("GRANT CREATE, USAGE ON SCHEMA public TO hive_owner") for s in sql))
        npm = self.calls(self.npm)
        self.assertEqual(len(npm), 1)
        self.assertIn("run db:migrate", npm[0])
        self.assertIn("hive_app:a@127.0.0.1:55432/hive_pb_run_1_template |", npm[0])
        self.assertTrue(npm[0].endswith("hive_owner:o@127.0.0.1:55432/hive_pb_run_1_template"), npm[0])
        r = self.run_it("db-template.sh", self.repo, "Run-1", "--drop")
        self.assertIn("DROP DATABASE IF EXISTS hive_pb_run_1_template WITH (FORCE)", self.calls())

    def test_no_template_from_a_main_checkout_that_could_hold_newer_migrations(self):
        write(os.path.join(self.repo, "package.json"), '{"name": "y", "scripts": {"db:migrate": "m"}}')
        r = self.run_it("db-template.sh", self.repo, "run")
        self.assertIn("DB-TEMPLATE none: the main checkout has uncommitted changes", r.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.calls(self.npm), [])

    def test_a_failed_migration_drops_the_template(self):
        write(os.path.join(self.bin, "npm"), "#!/usr/bin/env bash\necho boom postgres://u:secret@h/x; exit 1\n")
        r = self.run_it("db-template.sh", self.repo, "run")
        self.assertIn("DB-TEMPLATE none: the migration failed", r.stdout)
        self.assertNotIn("secret", r.stderr)
        self.assertIn("DROP DATABASE IF EXISTS hive_pb_run_template WITH (FORCE)", self.calls()[-1])

    def test_prepare_clones_the_worktree_database_from_the_template(self):
        r, env = self.prepare("--db-template", "hive_pb_run_template")
        self.assertEqual(self.calls(), [
            "DROP DATABASE IF EXISTS hive_pb_u_1_test",
            "CREATE DATABASE hive_pb_u_1_test TEMPLATE hive_pb_run_template",
            "GRANT CONNECT ON DATABASE hive_pb_u_1_test TO hive_owner, hive_app"])
        self.assertIn("cloned from hive_pb_run_template", r.stderr)
        self.assertIn("DATABASE_URL=postgres://hive_app:a@127.0.0.1:55432/hive_pb_u_1\n", env)

    def test_a_failed_clone_falls_back_to_create_and_migrate(self):
        # Postgres refuses a template while something is connected to it.
        r, env = self.prepare("--db-template", "hive_pb_run_template", FAKE_DOCKER_FAIL="TEMPLATE")
        self.assertEqual(sum("TEMPLATE hive_pb_run_template" in c for c in self.calls()), 3)
        self.assertIn("the test setup creates and migrates it", r.stderr)
        self.assertIn("127.0.0.1:55432/hive_pb_u_1\n", env)  # still private; the suite creates it

    def test_a_profiled_project_clones_or_keeps_the_shared_database(self):
        self.profiled()
        r, env = self.prepare("--db-template", "tpl")
        self.assertIn("CREATE DATABASE hive_pb_u_1 TEMPLATE tpl", self.calls())  # no _test suffix by default
        self.assertIn("DATABASE_URL=postgres://hive_app:a@localhost:55432/hive_pb_u_1\n", env)  # own host kept
        git("worktree", "remove", "--force", os.path.join(self.repo, ".claude", "worktrees", "u-1"), cwd=self.repo)
        git("branch", "-D", "feat/u-1", cwd=self.repo)
        r, env = self.prepare("--db-template", "tpl", FAKE_DOCKER_FAIL="TEMPLATE")
        self.assertIn("shares the database in .env", r.stderr)
        self.assertIn("localhost:55432/hive_factory\n", env)

    def test_a_profile_names_its_own_server_container_prefix_and_grants(self):
        # The defaults above belong to a project with no profile; a profiled
        # one sets every value they hard-wired.
        self.profiled()
        py = ["python", os.path.join(SCRIPTS, "profile.py"), "set", self.repo]
        for key, value in (("database.container", '"contoso-pg"'), ("database.test_prefix", '"contoso_t"'),
                           ("database.test_suffix", '"_x"'), ("database.host", '"db.contoso.test"'),
                           ("database.port", "6543"), ("database.template_sql", '"GRANT A"'),
                           ("database.clone_sql", '"GRANT B ON {db}"')):
            subprocess.run(py + [key, value], check=True, capture_output=True)
        write(os.path.join(self.bin, "docker"), f'#!/usr/bin/env bash\necho "$2|${{@: -1}}" >> "{self.docker}"\n')
        r = self.run_it("db-template.sh", self.repo, "Run-1")
        self.assertEqual(r.stdout.strip(), "DB-TEMPLATE contoso_t_run_1_template", r.stderr)
        self.assertEqual(self.calls()[-3:], ["contoso-pg|CREATE DATABASE contoso_t_run_1_template",
                                             "contoso-pg|GRANT B ON contoso_t_run_1_template", "contoso-pg|GRANT A"])
        self.assertIn("hive_app:a@db.contoso.test:6543/contoso_t_run_1_template |", self.calls(self.npm)[0])
        r, env = self.prepare("--db-template", "contoso_t_run_1_template")
        self.assertIn("contoso-pg|CREATE DATABASE contoso_t_u_1_x TEMPLATE contoso_t_run_1_template", self.calls())
        self.assertIn("DATABASE_URL=postgres://hive_app:a@db.contoso.test:6543/contoso_t_u_1\n", env)
        self.assertIn("MIGRATION_DATABASE_URL=postgres://hive_owner:o@db.contoso.test:6543/contoso_t_u_1\n", env)
        r = self.run_it("remove-worktree.sh", self.repo, "u-1", "feat/u-1")
        self.assertIn("contoso-pg|DROP DATABASE IF EXISTS contoso_t_u_1_x WITH (FORCE)", self.calls()[-1], r.stderr)

    def test_remove_worktree_drops_the_worktree_database(self):
        self.prepare("--db-template", "tpl")
        r = self.run_it("remove-worktree.sh", self.repo, "u-1", "feat/u-1")
        self.assertIn("DROP DATABASE IF EXISTS hive_pb_u_1_test WITH (FORCE)", self.calls()[-1], r.stderr)

    def test_a_project_without_a_database_never_calls_docker(self):
        os.remove(os.path.join(self.repo, ".env"))
        self.assertIn("DB-TEMPLATE none", self.run_it("db-template.sh", self.repo, "run").stdout)
        r = self.run_it("prepare-worktree.sh", self.repo, "u-1", "feat/u-1", "--no-install", "--db-template", "tpl")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.run_it("remove-worktree.sh", self.repo, "u-1", "feat/u-1")
        self.assertEqual(self.calls(), [])


class LinuxTests(unittest.TestCase):
    """sonar-zero-5: two Linux-only verifier tests (skipIf win32) failed first
    on CI, because the Windows verify host never runs them."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bin = os.path.join(self.tmp, "bin")
        self.calls = os.path.join(self.tmp, "docker.txt").replace("\\", "/")
        write(os.path.join(self.bin, "docker"),
              f'#!/usr/bin/env bash\necho "$*" >> "{self.calls}"\n'
              '[ "$1" = info ] && exit 0\n'
              'case "$*" in *verifier.spec.ts*) [ -n "${FAKE_RED:-}" ] && { echo "FAIL x"; exit 1; } ;; esac\nexit 0\n')
        os.chmod(os.path.join(self.bin, "docker"), 0o755)
        self.repo = os.path.join(self.tmp, "repo").replace("\\", "/")
        write(os.path.join(self.repo, "package.json"), "{}")
        write(os.path.join(self.repo, "package-lock.json"), "{}")
        write(os.path.join(self.repo, "api", "package.json"), "{}")
        write(os.path.join(self.repo, "api", "test", "old.spec.ts"), "it.skipIf(process.platform === 'win32')('x', () => {})\n")
        git = ["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-qm", "base"], check=True)
        self.base = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.git = git

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_it(self, **env):
        e = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], LINUX_TESTS_FORCE="1", **env)
        return subprocess.run([BASH, os.path.join(SCRIPTS, "linux-tests.sh"), self.repo, self.base],
                              capture_output=True, text=True, env=e)

    def commit(self, path, text):
        write(os.path.join(self.repo, path), text)
        subprocess.run(self.git + ["add", "-A"], check=True)
        subprocess.run(self.git + ["commit", "-qm", "change"], check=True)

    def test_no_platform_specific_change_runs_nothing(self):
        self.commit("api/test/plain.spec.ts", "it('x', () => {})\n")
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("linux-tests: none", r.stdout)
        self.assertFalse(os.path.exists(self.calls))

    def test_changed_platform_specific_tests_run_in_their_package(self):
        self.commit("api/test/verifier.spec.ts", "it.skipIf(process.platform === 'win32')('kills', () => {})\n")
        r = self.run_it()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("linux-tests: ok (1 files)", r.stdout)
        run = open(self.calls).read().split("run --rm", 1)[1]
        self.assertIn("cd /w/api && su node -c 'npx vitest run test/verifier.spec.ts", run)
        self.assertNotIn("old.spec.ts", run)  # unchanged since the base
        self.assertIn("--exclude=.env", run)
        r = self.run_it(FAKE_RED="1")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("linux-tests: failed", r.stdout)

    def test_skipped_without_docker(self):
        self.commit("api/test/verifier.spec.ts", "if (process.platform !== 'win32') it('x', () => {})\n")
        write(os.path.join(self.bin, "docker"), "#!/usr/bin/env bash\nexit 1\n")
        r = self.run_it()
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("skipped (docker is not running)", r.stdout)


class HeavyQueue(unittest.TestCase):
    def env(self, **kw):
        tmp = tempfile.mkdtemp()
        return dict(os.environ, BMAD_RUNS_DIR=os.path.join(tmp, "s"), BMAD_HEAVY_DIR=os.path.join(tmp, "h"), **kw)

    def test_test_runs_in_one_worktree_take_turns(self):
        # sonar-zero-5: parallel coders in one worktree overwrote each other's
        # lcov and test-database rows. Two test commands in one worktree run
        # one after the other; a typecheck beside them does not wait.
        repo = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", repo], check=True)
        out = os.path.join(repo, "order.txt").replace("\\", "/")
        env = self.env()
        r = repo.replace("\\", "/")
        def go(tag, cmd):
            return subprocess.Popen([BASH, os.path.join(SCRIPTS, "heavy.sh"),
                                     f"cd '{r}' && {cmd.format(tag=tag, out=out)}"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=env)
        # a holds the lock until c's typecheck has run (at most 60 s), so the
        # order no longer depends on how fast the machine starts c.
        a = go("a", "echo start-{tag} >> {out}; echo vitest >/dev/null; "
                    "n=0; until grep -q typecheck-c {out} || [ $n -ge 300 ]; do sleep 0.2; n=$((n+1)); done; "
                    "echo end-{tag} >> {out}")
        # b starts only once a holds the worktree's lock and has begun.
        lock = os.path.join(repo, ".git", "bmad", "test.lock")
        deadline = time.time() + 60
        while not (os.path.isdir(lock) and os.path.exists(out)) and time.time() < deadline:
            time.sleep(0.2)
        self.assertTrue(os.path.isdir(lock), "a never took the worktree's lock")
        b = go("b", "echo start-{tag} >> {out}; echo vitest >/dev/null; echo end-{tag} >> {out}")
        c = go("c", "echo typecheck-{tag} >> {out}")
        for p in (a, b, c):
            p.communicate(timeout=120)
        lines = open(out).read().split()
        self.assertEqual([x for x in lines if x[-1] in "ab"], ["start-a", "end-a", "start-b", "end-b"], lines)
        self.assertLess(lines.index("typecheck-c"), lines.index("end-a"), lines)
        self.assertFalse(os.path.exists(os.path.join(repo, ".git", "bmad", "test.lock")))

    def test_a_hung_command_is_stopped_at_the_time_limit(self):
        r = subprocess.run([BASH, os.path.join(SCRIPTS, "heavy.sh"), "sleep 30"], capture_output=True, text=True,
                           env=self.env(BMAD_HEAVY_TIMEOUT="2"), timeout=60)
        self.assertEqual(r.returncode, 124)
        self.assertIn("stopped after 2s", r.stdout + r.stderr)

    def test_max_wait_counts_real_time(self):
        # A queue that never frees memory: the floor is higher than any machine
        # has, and another live command holds a slot. The waiter must still
        # start once max_wait seconds have really passed.
        env = self.env(BMAD_HEAVY_MAX_WAIT="6", BMAD_HEAVY_FLOOR_MB="99999999")
        d = env["BMAD_HEAVY_DIR"]
        os.makedirs(d)
        # The blocker registers itself from bash, so the queue sees its own pid.
        blocker = subprocess.Popen([BASH, "-c", f'echo "$$ 1 2500 9999999999" > "{d}/run.$$"; sleep 60'])
        try:
            for _ in range(100):
                if any(f.startswith("run.") for f in os.listdir(d)):
                    break
                time.sleep(0.1)
            r = subprocess.run([BASH, os.path.join(SCRIPTS, "heavy.sh"), "echo started"], capture_output=True,
                               text=True, env=env, timeout=60)
        finally:
            self.stop_blocker(blocker, d)
        self.assertIn("starting anyway", r.stderr)
        self.assertIn("started", r.stdout)

    def heavy(self, *args, env=None, **kw):
        return subprocess.run([BASH, os.path.join(SCRIPTS, "heavy.sh"), *args], capture_output=True, text=True,
                              env=env or self.env(), timeout=120, **kw)

    def test_a_test_suite_weighs_its_workers_and_a_typecheck_one_slot(self):
        out = dict(p.split("=") for p in self.heavy("--explain", "npx vitest run").stdout.split())
        self.assertEqual(out["kind"], "test")
        self.assertGreaterEqual(int(out["weight"]), 2)
        self.assertEqual(self.heavy("--explain", "npm run typecheck").stdout.split()[1], "weight=1")
        # The apps/ suite of a bun package with a test script (ti-port).
        self.assertIn("kind=test", self.heavy("--explain", "cd apps && bun run test").stdout)

    def test_a_weight_above_the_slots_is_capped(self):
        r = self.heavy("--explain", "--weight", "9", "echo x", env=self.env(BMAD_HEAVY_SLOTS="2"))
        self.assertIn("weight=2", r.stdout)

    def test_own_kinds_come_from_classes_conf(self):
        env = self.env()
        os.makedirs(env["BMAD_HEAVY_DIR"])
        write(os.path.join(env["BMAD_HEAVY_DIR"], "classes.conf"), "# mine\nbrowser 4000 *chromium*\n")
        self.assertEqual(self.heavy("--explain", "run chromium", env=env).stdout.strip(), "kind=browser weight=1 mem=4000")
        self.assertIn("kind=e2e", self.heavy("--explain", "npx playwright test", env=env).stdout)

    def test_the_estimate_follows_earlier_peaks_within_half_to_double(self):
        env = self.env()
        d = env["BMAD_HEAVY_DIR"]
        os.makedirs(d)
        write(os.path.join(d, "peaks.typecheck"), "100\n100\n100\n")       # too low: floor at half
        self.assertIn("mem=500", self.heavy("--explain", "npm run typecheck", env=env).stdout)
        write(os.path.join(d, "peaks.typecheck"), "1200\n1200\n1300\n")
        self.assertIn("mem=1495", self.heavy("--explain", "npm run typecheck", env=env).stdout)
        write(os.path.join(d, "peaks.typecheck"), "1200\n1200\n")           # two runs are not enough
        self.assertIn("mem=1000", self.heavy("--explain", "npm run typecheck", env=env).stdout)

    def test_status_and_count_show_a_running_command(self):
        env = self.env()
        d = env["BMAD_HEAVY_DIR"]
        os.makedirs(d)
        blocker = subprocess.Popen([BASH, "-c", f'echo "$$ 2 2500 $(date +%s) test" > "{d}/run.$$"; sleep 60'])
        try:
            for _ in range(100):
                if any(f.startswith("run.") for f in os.listdir(d)):
                    break
                time.sleep(0.1)
            self.assertEqual(self.heavy("--count", env=env).stdout.strip(), "1")
            status = self.heavy("--status", env=env).stdout
            self.assertIn("running weight 2 of", status)
            self.assertIn("test  weight 2", status)
            self.assertIn("free RAM", status)
        finally:
            self.stop_blocker(blocker, d)
        # heavy.sh drops the entry once its pid is gone; give it a moment.
        deadline = time.time() + 30
        count = self.heavy("--count", env=env).stdout.strip()
        while count != "0" and time.time() < deadline:
            time.sleep(0.2)
            count = self.heavy("--count", env=env).stdout.strip()
        self.assertEqual(count, "0")

    @staticmethod
    def stop_blocker(blocker, d):
        """Ends a blocker and the sleep under it. On Windows, Popen.kill ends
        bash.exe only: its `sleep 60` lives on under the MSYS pid that the
        run.<pid> entry records and heavy.sh checks with kill -0, so the pid
        is killed from bash first."""
        for f in os.listdir(d):
            if f.startswith("run."):
                pid = f.split(".", 1)[1]
                if pid.isdigit():
                    subprocess.run([BASH, "-c", f"kill -9 {pid}"], capture_output=True)
        blocker.kill()
        blocker.wait()  # a zombie still answers kill -0

    def test_a_machine_with_no_memory_left_says_overloaded_instead_of_starting(self):
        env = self.env(BMAD_HEAVY_MAX_WAIT="2", BMAD_HEAVY_POLL="1", BMAD_HEAVY_FLOOR_MB="99999999",
                       BMAD_HEAVY_HARD_MB="99999999")
        d = env["BMAD_HEAVY_DIR"]
        os.makedirs(d)
        blocker = subprocess.Popen([BASH, "-c", f'echo "$$ 1 2500 9999999999 other" > "{d}/run.$$"; sleep 60'])
        try:
            for _ in range(100):
                if any(f.startswith("run.") for f in os.listdir(d)):
                    break
                time.sleep(0.1)
            r = self.heavy("echo started", env=env)
        finally:
            self.stop_blocker(blocker, d)
        self.assertEqual(r.returncode, 75)
        self.assertIn("overloaded", r.stderr)
        self.assertNotIn("started", r.stdout)

    @unittest.skipUnless(shutil.which("setsid") and shutil.which("pkill"), "needs setsid and pkill")
    def test_the_next_call_ends_what_a_killed_heavy_sh_left_running(self):
        env = self.env()
        d = env["BMAD_HEAVY_DIR"]
        marker = "sleep 7%d" % (os.getpid() % 900 + 100)
        p = subprocess.Popen([BASH, os.path.join(SCRIPTS, "heavy.sh"), marker], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        alive = lambda: subprocess.run(["pgrep", "-fx", marker], capture_output=True).returncode == 0
        try:
            for _ in range(100):
                if os.path.exists(os.path.join(d, "pg.%d" % p.pid)) and alive():
                    break
                time.sleep(0.1)
            self.assertTrue(alive(), "the command never started")
            p.kill()
            p.wait()
            self.assertTrue(alive(), "setup: the command should outlive a SIGKILLed heavy.sh")
            self.heavy("--count", env=env)
            for _ in range(50):
                if not alive():
                    break
                time.sleep(0.1)
            self.assertFalse(alive(), "the orphaned command was not ended")
            self.assertFalse(os.path.exists(os.path.join(d, "run.%d" % p.pid)))
        finally:
            subprocess.run(["pkill", "-fx", marker], capture_output=True)

    @unittest.skipUnless(shutil.which("setsid") and shutil.which("pkill"), "needs setsid and pkill")
    def test_a_terminated_heavy_sh_ends_its_command(self):
        env = self.env()
        marker = "sleep 6%d" % (os.getpid() % 900 + 100)
        p = subprocess.Popen([BASH, os.path.join(SCRIPTS, "heavy.sh"), marker], env=env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        alive = lambda: subprocess.run(["pgrep", "-fx", marker], capture_output=True).returncode == 0
        try:
            for _ in range(100):
                if os.path.exists(os.path.join(env["BMAD_HEAVY_DIR"], "pg.%d" % p.pid)) and alive():
                    break
                time.sleep(0.1)
            p.terminate()
            p.wait(timeout=30)
            for _ in range(50):
                if not alive():
                    break
                time.sleep(0.1)
            self.assertFalse(alive())
        finally:
            subprocess.run(["pkill", "-fx", marker], capture_output=True)

    def test_a_command_still_reads_its_stdin(self):
        r = self.heavy("cat", input="hello")
        self.assertEqual(r.stdout, "hello")


class PluginAgents(unittest.TestCase):
    def test_plugin_root_agents_match_the_skills_copy(self):
        # The plugin registers agents/ at its root; `npx skills add` copies
        # only the skill folder, which keeps its own copy. They must not drift.
        root, skill = os.path.join(PLUGIN, "agents"), os.path.join(SKILL, "agents")
        self.assertTrue(os.path.isdir(root), "plugin has no agents/ folder at its root")
        self.assertEqual(sorted(os.listdir(root)), sorted(os.listdir(skill)))
        for f in os.listdir(skill):
            a = open(os.path.join(root, f), encoding="utf-8").read().replace("\r\n", "\n")
            b = open(os.path.join(skill, f), encoding="utf-8").read().replace("\r\n", "\n")
            self.assertEqual(a, b, f)


class HeavySchedule(unittest.TestCase):
    """Priority, heartbeats, backfill and reservations, on a fixed free RAM
    (BMAD_HEAVY_FREE_MB), with fake run entries and tickets written by bash
    sleepers so that kill -0 sees their pids."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.dir = os.path.join(self.tmp, "h")
        os.makedirs(self.dir)
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self, free=8000, **kw):
        return dict(os.environ, BMAD_RUNS_DIR=os.path.join(self.tmp, "s"), BMAD_HEAVY_DIR=self.dir,
                    BMAD_HEAVY_FREE_MB=str(free), BMAD_HEAVY_SLOTS="8", BMAD_HEAVY_SWAP_PCT="101",
                    BMAD_HEAVY_POLL="1", BMAD_HEAVY_MAX_WAIT="3", BMAD_HEAVY_HARD_MB="99999999",
                    **{k: str(v) for k, v in kw.items()})

    def sleeper(self, script, marker):
        """Runs `script` in a bash that then sleeps, once `marker` exists in the state dir."""
        p = subprocess.Popen([BASH, "-c", f'd="{self.dir}"; {script}; sleep 60'])
        self.procs.append(p)
        for _ in range(100):
            if any(f.startswith(marker) for f in os.listdir(self.dir)):
                return p
            time.sleep(0.1)
        self.fail(f"the sleeper never wrote {marker}")

    def running(self, mem, age, f0=""):
        """A running command of weight 1 that started `age` seconds ago."""
        self.sleeper(f'echo "$$ 1 {mem} $(( $(date +%s) - {age} )) other {f0}" > "$d/run.$$"', "run.")

    def waiting(self, mem, age=0, priority=False):
        """A live ticket that arrived `age` seconds ago and needs `mem` MB."""
        name = "wait.0." if priority else "wait."
        self.sleeper(f'echo "1 {mem} {int(priority)}" > "$d/need.$$"; '
                     f'echo $$ > "$d/{name}$(( $(date +%s) - {age} ))000000000.$$"', "wait.")

    def heavy(self, *args, env):
        return subprocess.run([BASH, os.path.join(SCRIPTS, "heavy.sh"), *args], capture_output=True, text=True,
                              env=env, timeout=120)

    def test_a_priority_command_goes_before_the_queue(self):
        self.running(0, 3600)
        self.waiting(100)   # fits, so it is not waiting on RAM: nothing may backfill past it
        self.assertEqual(self.heavy("echo started", env=self.env()).returncode, 75)
        r = self.heavy("--priority", "echo started", env=self.env())
        self.assertEqual((r.returncode, r.stdout), (0, "started\n"), r.stderr)
        self.assertIn("priority=1", self.heavy("--explain", "--priority", "echo x", env=self.env()).stdout)

    def test_a_ticket_nobody_touches_is_dropped(self):
        # Its pid is alive, but its waiter stopped polling 5 minutes ago.
        self.running(0, 3600)
        self.waiting(100)
        ticket = [os.path.join(self.dir, f) for f in os.listdir(self.dir) if f.startswith("wait.")][0]
        old = time.time() - 300
        os.utime(ticket, (old, old))
        r = self.heavy("echo started", env=self.env())
        self.assertEqual((r.returncode, r.stdout), (0, "started\n"), r.stderr)
        self.assertFalse(os.path.exists(ticket))

    def test_a_small_command_backfills_past_one_waiting_for_ram(self):
        self.running(0, 3600)
        self.waiting(50000)  # needs far more than the 8000 MB free
        r = self.heavy("echo started", env=self.env(BMAD_HEAVY_AGING=600))
        self.assertEqual((r.returncode, r.stdout), (0, "started\n"), r.stderr)
        self.assertIn("starting ahead of 1", r.stderr)

    def test_no_backfill_once_the_head_has_waited_long_enough(self):
        self.running(0, 3600)
        self.waiting(50000, age=2000)
        self.assertEqual(self.heavy("echo started", env=self.env(BMAD_HEAVY_AGING=1000)).returncode, 75)

    def test_no_backfill_past_a_priority_command(self):
        self.running(0, 3600)
        self.waiting(50000, priority=True)
        self.assertEqual(self.heavy("echo started", env=self.env()).returncode, 75)

    def test_memory_a_running_command_already_took_is_not_reserved_again(self):
        # 2500 MB wanted + 2048 floor out of 6000 free. A 4000 MB command that
        # started 80 s ago is mostly in the free figure already.
        self.running(4000, 80)
        r = self.heavy("echo started", env=self.env(free=6000))
        self.assertEqual((r.returncode, r.stdout), (0, "started\n"), r.stderr)

    def test_a_command_that_just_started_is_still_reserved(self):
        self.running(4000, 0)
        r = self.heavy("echo started", env=self.env(free=6000))
        self.assertEqual(r.returncode, 75, r.stderr)

    def test_what_free_memory_fell_since_a_start_counts_as_taken(self):
        # Started just now with 9000 MB free; 6000 free now: 3000 of its 4000 are taken.
        self.running(4000, 0, f0=9000)
        r = self.heavy("echo started", env=self.env(free=6000))
        self.assertEqual((r.returncode, r.stdout), (0, "started\n"), r.stderr)


def _git_bash_without_setsid():
    if not BASH:
        return False
    r = subprocess.run([BASH, "-c", '! command -v setsid && command -v taskkill && [ -r /proc/$$/winpid ]'],
                       capture_output=True)
    return r.returncode == 0


class HeavyWindowsTree(unittest.TestCase):
    @unittest.skipUnless(_git_bash_without_setsid(), "needs Git Bash: taskkill and /proc/<pid>/winpid, no setsid")
    def test_the_time_limit_ends_the_commands_children(self):
        # Git Bash has no setsid; timeout ended only the bash, and what it started lived on.
        tmp = tempfile.mkdtemp()
        child = os.path.join(tmp, "child").replace("\\", "/")
        env = dict(os.environ, BMAD_RUNS_DIR=os.path.join(tmp, "s"), BMAD_HEAVY_DIR=os.path.join(tmp, "h"),
                   BMAD_HEAVY_TIMEOUT="3")
        r = subprocess.run([BASH, os.path.join(SCRIPTS, "heavy.sh"), f"sleep 307 & echo $! > '{child}'; wait"],
                           capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 124, r.stderr)
        alive = subprocess.run([BASH, "-c", f"sleep 1; kill -0 $(cat '{child}')"], capture_output=True)
        if alive.returncode == 0:
            subprocess.run([BASH, "-c", f"kill -9 $(cat '{child}')"])
        self.assertNotEqual(alive.returncode, 0, "the command's child outlived the time limit")
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
