"""Tests of the per-project estimator (estimate.py) and how plan-waves.py and
straggler.py act on it. Run by scripts/self-test.sh. Every recorded run is a
synthetic runs.jsonl or events.jsonl in a temporary BMAD_RUNS_DIR.
"""
import contextlib
import datetime as dt
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# Before anything else: no fixture may reach the caller's repository or
# settings (see isolation.py).
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import isolation  # noqa: E402
isolation.apply()

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, os.path.join(SCRIPTS, file))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


est = load("estimate", "estimate.py")
waves = load("plan_waves", "plan-waves.py")
straggler = load("straggler", "straggler.py")


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))


def measured(project, *units):
    """A recorded run of <project> whose units are (size, minutes[, items[, est]])."""
    rows = []
    for i, u in enumerate(units, 1):
        row = {"id": i, "size": u[0], "min": u[1]}
        if len(u) > 2:
            row["items"] = u[2]
        if len(u) > 3:
            row["est"] = u[3]
        rows.append(row)
    return {"project": project, "unit_minutes": rows}


def plan_script(store, root, units, *extra):
    """Runs plan-waves.py on a plan of <units>; returns (stdout, saved plan, plan path)."""
    path = os.path.join(store, "demo-plan.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"units": units}, f)
    r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), path, "--root", root,
                        "--max-parallel", "4", *extra],
                       capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=store))
    if r.returncode != 0:
        raise AssertionError(r.stderr)
    with open(path, encoding="utf-8") as f:
        return r.stdout, json.load(f), path


def unit(i, size="M", deps=(), **kw):
    return dict({"id": i, "title": f"u{i}", "size": size, "depends_on": list(deps)}, **kw)


class ColdNeverCuts(unittest.TestCase):
    """AC-1: a project with no recorded units is cold, and its units are never cut."""

    def test_a_project_with_no_recorded_units_is_cold_and_never_straggles(self):
        store = tempfile.mkdtemp()
        root = os.path.join(store, "fresh-repo")
        os.makedirs(root)
        # Another project's runs exist; they do not make this one measured.
        write_jsonl(os.path.join(store, "runs.jsonl"), [measured("sonar", *[("M", 100, 20, 90)] * 12)])
        out, saved, path = plan_script(store, root, [unit(1, items=5), unit(2, items=5)])
        mode = next(line for line in out.splitlines() if line.startswith("Mode:"))
        self.assertIn("cold estimate", mode)
        self.assertEqual(saved["confidence"], {"state": "cold", "measured": 0, "project": "fresh-repo"})
        e = saved["unit_estimates"]["1"]
        self.assertIs(e["cut"], False)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "straggler.py"), path, f"1={e['budget'] * 10}"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("not cut", r.stdout)

    def test_a_warm_unit_past_its_budget_still_straggles(self):
        plan = {"unit_estimates": {"1": {"p50": 100, "p80": 160, "budget": 250, "cut": True}}}
        self.assertEqual([lvl for lvl, _ in straggler.check(plan, {1: 300})], ["straggler"])
        cold = {"unit_estimates": {"1": dict(plan["unit_estimates"]["1"], cut=False)}}
        self.assertEqual([lvl for lvl, _ in straggler.check(cold, {1: 300})], ["slow"])

    def test_a_cold_project_chooses_the_mode_on_the_p80s(self):
        units = [unit(1), unit(2)]
        t = {1: 60, 2: 60}                    # lane 110, parallel 110: a tie goes to lane
        self.assertEqual(waves.plan(units, times=t)["mode"], "lane")
        p80 = {1: 150, 2: 150}                # lane 290, parallel 200: parallel by far
        r = waves.plan(units, times=t, choose=p80)
        self.assertEqual(r["mode"], "parallel")
        self.assertEqual(r["estimate"], 60 + waves.MERGE + waves.RUN)  # the minutes stay the p50s


class ConfidenceStates(unittest.TestCase):
    def own(self, n, est=None, mins=None):
        mins = mins or [100] * n
        return [{"project": "p", "size": "M", "min": m, "items": 0, "est": est} for m in mins[:n]]

    def test_the_state_follows_the_measured_units(self):
        self.assertEqual(est.confidence([]), "cold")
        self.assertEqual(est.confidence(self.own(est.COLD_UNITS - 1)), "cold")
        self.assertEqual(est.confidence(self.own(est.COLD_UNITS)), "warming")
        # Many units, but no recorded estimate to compare: not calibrated.
        self.assertEqual(est.confidence(self.own(est.CALIBRATED_UNITS + 1)), "warming")

    def test_calibrated_needs_more_units_and_beating_the_baseline(self):
        mins = [60, 140] * 6                  # a median-only guess is off by about 40% every time
        good = [dict(s, est=s["min"]) for s in self.own(12, mins=mins)]
        self.assertEqual(est.confidence(good), "calibrated")
        self.assertEqual(est.confidence(good[:est.CALIBRATED_UNITS]), "warming")  # not more than 10
        bad = [dict(s, est=400) for s in self.own(12, mins=mins)]
        self.assertEqual(est.confidence(bad), "warming")

    def test_errors_compare_the_estimate_with_the_median_known_before(self):
        own = self.own(3, mins=[100, 200, 100])
        own[1]["est"], own[2]["est"] = 200, 100
        err, base, n = est.errors(own)
        self.assertEqual((err, n), (0.0, 2))
        self.assertGreater(base, 0)            # the baseline guessed 100 for 200, and 150 for 100

    def test_warming_budgets_have_room_and_calibrated_margins_follow_the_spread(self):
        self.assertEqual(waves.budget(100, 160, "warming"), round(waves.budget(100, 160) * waves.WARMING_MARGIN))
        units = [unit(1), unit(2)]
        t = {1: 80, 2: 80}                    # lane 150, parallel 130: not 20 min faster
        self.assertEqual(waves.plan(units, times=t)["mode"], "lane")
        self.assertEqual(waves.plan(units, times=t, spread=1.2)["mode"], "parallel")  # margin 15


class FixedCost(unittest.TestCase):
    root = "/work/shop"

    def ev(self, tool, cmd, minutes, cwd=None, rc=0):
        return {"tool": tool, "cmd": cmd, "sec": minutes * 60, "rc": rc, "cwd": cwd or self.root + "/.claude/worktrees/s-1"}

    def test_the_fixed_cost_is_measured_install_plus_suites_plus_planning(self):
        events = [self.ev("bg:install", "bash install-deps.sh", 10), self.ev("heavy", "npx vitest run", 15)]
        got, why = est.fixed_cost(self.root, {"install": [{"dir": ".", "cmd": "npm ci"}]}, events)
        self.assertEqual(got, 10 + est.VERIFY_ROUNDS * 15 + est.PLAN_MIN)
        self.assertIn("measured", why)

    def test_only_this_repositorys_successful_latest_commands_count(self):
        events = [self.ev("bg:install", "x", 99)] * 3 + [self.ev("bg:install", "x", 10)] * est.FIXED_RECENT + [
            self.ev("bg:install", "x", 500, rc=1),
            self.ev("bg:install", "x", 500, cwd="/work/shop-other"),       # a sibling folder, not this repo
            "not an event", {"cwd": self.root, "rc": 0, "sec": "soon", "tool": "bg:install"},
            self.ev("heavy", "npm test", 5, cwd="\\WORK\\Shop")]           # case and slashes differ
        got, _ = est.fixed_cost(self.root, None, events)
        self.assertEqual(got, 10 + est.VERIFY_ROUNDS * 5 + est.PLAN_MIN)

    def test_a_git_bash_path_matches_a_windows_root(self):
        events = [self.ev("bg:install", "x", 4, cwd="/c/Users/me/shop/.claude/worktrees/a"),
                  self.ev("heavy", "bun test", 3, cwd="C:\\Users\\me\\shop")]
        self.assertEqual(est.fixed_cost("C:/Users/me/shop", None, events)[0], 4 + est.VERIFY_ROUNDS * 3 + est.PLAN_MIN)

    def test_nothing_measured_gives_no_fixed_cost(self):
        self.assertEqual(est.fixed_cost(self.root, None, [])[0], None)
        self.assertEqual(est.fixed_cost(None, None, [])[0], None)
        only_install = [self.ev("bg:install", "x", 10)]
        self.assertIsNone(est.fixed_cost(self.root, {"suite": {"dir": ".", "cmd": "npm test"}}, only_install)[0])
        # A profile with no suite needs no suite measurement.
        self.assertEqual(est.fixed_cost(self.root, {"install": [{"cmd": "npm ci"}], "suite": None}, only_install)[0],
                         10 + est.PLAN_MIN)

    def test_the_measured_fixed_cost_is_the_minutes_before_the_first_item(self):
        model = est.calibration("p", [], fixed=60)
        self.assertEqual(est.unit_minutes(unit(1, items=5), model), round(60 + 5 * est.KIND_RATE["ac"]))

    def test_plan_waves_reads_the_fixed_cost_from_the_event_log(self):
        store = tempfile.mkdtemp()
        root = os.path.join(store, "shop")
        os.makedirs(root)
        write_jsonl(os.path.join(store, "events.jsonl"), [
            self.ev("bg:install", "x", 20, cwd=root), self.ev("heavy", "npm test", 10, cwd=root)])
        out, saved, _ = plan_script(store, root, [unit(1, items=10)])
        self.assertIn("before the first item 60 (measured", out)
        self.assertEqual(saved["unit_estimates"]["1"]["p50"], round(60 + 10 * est.KIND_RATE["ac"]))


def events_for(root, install, suite):
    """Heavy-command log lines that measure <root>'s fixed cost."""
    return [{"tool": "bg:install", "cmd": "bash install-deps.sh", "sec": install * 60, "rc": 0, "cwd": root},
            {"tool": "heavy", "cmd": "npm test", "sec": suite * 60, "rc": 0, "cwd": root}]


class ItemKinds(unittest.TestCase):
    def test_the_worked_example_learns_within_three_units(self):
        """AC-2: 5 ACs, about 60 min of fixed cost and 15 min per AC take 135 min;
        the old model said 51 and, clamped at 8 min per item, stayed near 80."""
        store = tempfile.mkdtemp()
        root = os.path.join(store, "feature-app")
        os.makedirs(root)
        install, suite = 20, (60 - 20 - est.PLAN_MIN) / est.VERIFY_ROUNDS   # a fixed cost of 60
        write_jsonl(os.path.join(store, "events.jsonl"), events_for(root, install, suite))
        write_jsonl(os.path.join(store, "runs.jsonl"), [
            dict(measured("feature-app", *[("M", 135, 5, 51)] * 3), unit_minutes=[
                {"id": i, "size": "M", "min": 135, "items": 5, "est": 51, "kind": "ac"} for i in (1, 2, 3)])])
        out, saved, _ = plan_script(store, root, [unit(1, items=5, kind="ac")])
        p50 = saved["unit_estimates"]["1"]["p50"]
        self.assertLessEqual(abs(p50 - 135) / 135, 0.25, out)
        self.assertEqual(saved["confidence"]["state"], "warming")

    def test_each_kind_has_its_own_rate(self):
        rows = [{"project": "p", "unit_minutes": [{"id": i, "size": "M", "min": 52, "items": 10, "kind": "finding"}
                                                  for i in range(6)]}]
        model = est.calibration("p", rows)
        self.assertLess(model["rate"]["finding"], est.KIND_RATE["finding"])          # learned: 2.2 -> faster
        self.assertEqual(model["rate"]["ac"], est.KIND_RATE["ac"])                   # untouched by findings
        self.assertEqual(model["rate_source"]["ac"], "default")
        self.assertGreater(est.unit_minutes(unit(1, items=10, kind="ac"), model),
                           est.unit_minutes(unit(1, items=10, kind="finding"), model))

    def test_a_learned_rate_is_not_clamped_at_eight_minutes(self):
        rows = [{"project": "p", "unit_minutes": [{"id": i, "size": "L", "min": 40 + 15 * 10, "items": 10,
                                                   "kind": "finding"} for i in range(10)]}]
        self.assertGreater(est.calibration("p", rows)["rate"]["finding"], 8.0)

    def test_an_unknown_or_missing_kind_is_the_default(self):
        for u in ({}, {"kind": None}, {"kind": "change"}, {"kind": 7}, {"kind": " Bug "}):
            self.assertEqual(est.kind_of(u), "bug" if u.get("kind") == " Bug " else est.DEFAULT_KIND, u)

    def test_a_plan_without_kinds_still_plans_with_the_kind_defaulted(self):
        """AC-5."""
        store = tempfile.mkdtemp()
        out, saved, _ = plan_script(store, store, [unit(1, items=4), {"id": "2", "title": "old", "size": "s"}])
        self.assertEqual([u["kind"] for u in saved["units"]], [est.DEFAULT_KIND] * 2)
        self.assertEqual(saved["unit_estimates"]["1"]["p50"], round(est.BASE_ITEMS + 4 * est.KIND_RATE["ac"]))
        self.assertEqual(sum(line.startswith("Mode: ") for line in out.splitlines()), 1)

    def test_cost_report_keeps_each_units_kind_and_phases(self):
        cost = load("cost_report_kind", "cost-report.py")
        run_dir = load("run_dir_kind", "run_dir.py")
        store = tempfile.mkdtemp()
        root = os.path.join(tempfile.mkdtemp(), "my-repo")
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            folder = run_dir.run_dir(root, "s1", create=True)
            with open(os.path.join(folder, "s1-plan.json"), "w", encoding="utf-8") as f:
                json.dump({"units": [unit(1, items=3, kind="bug"), unit(2)]}, f)
            got = cost.unit_minutes({"worker_spans": [{"unit": 1, "start": "a", "min": 90, "phases": {"plan": 20}},
                                                      {"unit": 2, "start": "b", "min": 40, "phases": {}}]}, "s1", root)
        self.assertEqual(got, [{"id": 1, "size": "M", "min": 90, "items": 3, "kind": "bug", "phases": {"plan": 20}},
                               {"id": 2, "size": "M", "min": 40}])


def item_units(project, kind, base, rate, items):
    return {"project": project, "unit_minutes": [{"id": i, "size": "M", "min": base + rate * n, "items": n,
                                                  "kind": kind} for i, n in enumerate(items, 1)]}


class LearnTheBase(unittest.TestCase):
    def test_a_rate_of_fifteen_minutes_is_learned_as_fifteen(self):
        """AC-4: the learned rate is not capped below the recorded per-item cost."""
        rows = [item_units("p", "finding", 40, 15, range(5, 15))]
        model = est.calibration("p", rows)
        self.assertEqual(model["rate"]["finding"], 15)
        self.assertIn("fitted to 10 units of p", model["rate_source"]["finding"])

    def test_the_base_is_fitted_once_there_are_enough_units(self):
        rows = [item_units("p", "ac", 90, 6, range(1, est.FIT_MIN + 1))]
        model = est.calibration("p", rows, fixed=60)
        self.assertEqual((model["base"], model["rate"]["ac"]), (90, 6))   # not the measured 60
        self.assertEqual(model["rate_source"]["bug"], "default")          # a kind it never saw keeps its prior
        few = [item_units("p", "ac", 90, 6, range(1, est.FIT_MIN))]
        self.assertEqual(est.calibration("p", few, fixed=60)["base"], 60)

    def test_one_outlier_does_not_move_the_fit(self):
        rows = [item_units("p", "ac", 50, 10, range(1, 11))]
        rows[0]["unit_minutes"][4]["min"] = 900
        model = est.calibration("p", rows)
        self.assertEqual((model["base"], model["rate"]["ac"]), (50, 10))

    def test_no_fit_without_two_item_counts_and_no_negative_numbers(self):
        self.assertEqual(est.fit([{"items": 5, "min": 100, "kind": "ac"}] * 9), (None, {}))
        base, rate = est.fit([{"items": n, "min": 300 - 40 * n, "kind": "ac"} for n in range(1, 10)])
        self.assertEqual(rate, {"ac": est.RATE_FLOOR})
        self.assertGreaterEqual(base, 0)


NPM = {"install": [{"dir": ".", "cmd": "npm ci --no-audit"}], "suite": {"dir": ".", "cmd": "npm run test"},
       "targeted": {"dir": ".", "test": "npx vitest run <files> --reporter=dot"}}
BUN = {"install": [{"dir": ".", "cmd": "bun install --frozen-lockfile"}], "suite": {"dir": ".", "cmd": "bun test"},
       "targeted": {"dir": ".", "test": "bun test <files>"}}


def write_profile(root, prof):
    os.makedirs(os.path.join(root, ".claude"), exist_ok=True)
    with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w", encoding="utf-8") as f:
        json.dump(prof, f)


class SimilarProjects(unittest.TestCase):
    """AC-3: another project's runs are at most a weak prior, and nothing when
    its stack or the work kind differs."""
    sonar_findings = item_units("sonar", "finding", 40, 2.2, [20] * 6 + [30] * 6)
    sonar_acs = item_units("sonar", "ac", 40, 2, [20] * 12)

    def model(self, rows, stack, sonar_stack):
        return est.calibration("feature", [rows], stack=est.stack_of(stack),
                               project_stacks={"sonar": est.stack_of(sonar_stack)})

    def test_another_stack_contributes_nothing(self):
        alone = est.calibration("feature", [], stack=est.stack_of(BUN))
        got = self.model(self.sonar_acs, BUN, NPM)
        self.assertEqual((got["rate"], got["size"]), (alone["rate"], alone["size"]))
        self.assertEqual(got["rate_source"]["ac"], "default")

    def test_another_kind_contributes_nothing(self):
        got = self.model(self.sonar_findings, NPM, NPM)
        self.assertEqual(got["rate"]["ac"], est.KIND_RATE["ac"])
        self.assertEqual(got["size"]["ac"], est.DEFAULT)

    def test_a_similar_project_is_only_a_weak_prior(self):
        got = self.model(self.sonar_acs, NPM, NPM)
        prior, theirs = est.KIND_RATE["ac"], 2
        # Twelve units of theirs count as POOL_WEIGHT, no more than half way.
        self.assertEqual(got["rate"]["ac"], (est.POOL_WEIGHT * theirs + est.K * prior) / (est.POOL_WEIGHT + est.K))
        self.assertGreaterEqual(got["rate"]["ac"], (prior + theirs) / 2)
        self.assertEqual(got["rate_source"]["ac"], "12 similar")
        self.assertEqual(got["state"], "cold")                    # their units are not this project's

    def test_the_stack_comes_from_the_profile_and_unknown_is_never_similar(self):
        self.assertEqual(est.stack_of(NPM), {"pm": "npm", "suite": "npm run test", "runner": "vitest"})
        self.assertEqual(est.stack_of(BUN)["runner"], "bun")
        self.assertIsNone(est.stack_of(None))
        self.assertTrue(est.similar(est.stack_of(NPM), est.stack_of(dict(NPM, suite={"cmd": "npm  run   test"}))))
        self.assertFalse(est.similar(est.stack_of(NPM), est.stack_of(BUN)))
        no_suite = est.stack_of(dict(NPM, suite=None))
        self.assertFalse(est.similar(no_suite, no_suite))
        self.assertFalse(est.similar(None, None))
        self.assertIsNone(est.stack_of({"install": "npm ci", "targeted": ["x"]})["pm"])  # garbage shapes

    def test_plan_waves_stores_each_projects_stack_and_pools_by_it(self):
        store = tempfile.mkdtemp()
        sonar, feature = os.path.join(store, "sonar"), os.path.join(store, "feature")
        write_profile(sonar, NPM)
        write_profile(feature, NPM)
        write_jsonl(os.path.join(store, "runs.jsonl"), [self.sonar_acs])
        plan_script(store, sonar, [unit(1, items=4)])
        with open(os.path.join(store, "models", "sonar.json"), encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual((saved["project"], saved["stack"]["runner"], saved["state"]), ("sonar", "vitest", "warming"))
        out, _, _ = plan_script(store, feature, [unit(1, items=4)])
        self.assertIn("per item ac 6.0 (12 similar)", out)
        write_profile(feature, BUN)
        out, _, _ = plan_script(store, feature, [unit(1, items=4)])
        self.assertIn("per item ac 10.0 (default)", out)

    def test_a_changed_profile_re_measures_the_fixed_cost(self):
        store = tempfile.mkdtemp()
        root = os.path.join(store, "shop")
        write_profile(root, dict(NPM, fingerprint="before"))
        old = [dict(e, end="2026-01-01T00:00:00+00:00") for e in events_for(root, 30, 30)]
        write_jsonl(os.path.join(store, "events.jsonl"), old)
        out, _, _ = plan_script(store, root, [unit(1, items=1)])
        self.assertIn("before the first item 110 (measured", out)
        write_profile(root, dict(NPM, fingerprint="after"))
        out, _, _ = plan_script(store, root, [unit(1, items=1)])
        self.assertIn("before the first item 40 (default; no install measured", out)
        new = [dict(e, end="9999-01-01T00:00:00+00:00") for e in events_for(root, 5, 5)]
        write_jsonl(os.path.join(store, "events.jsonl"), old + new)
        out, _, _ = plan_script(store, root, [unit(1, items=1)])
        self.assertIn("before the first item 35 (measured", out)

    def test_whole_run_p80s_come_from_this_projects_runs_only(self):
        runs = [{"project": "p", "mode": "Mode: lane (≈100 min; x)", "min_wall": r, "workers": 1}
                for r in (100, 120, 150, 200, 300)]
        self.assertEqual(waves.mode_spread("lane", runs, 1.9, "p")[0], 3.0)
        self.assertEqual(waves.mode_spread("lane", runs, 1.9, "q")[0], 1.9)

    def test_a_model_file_of_another_project_or_garbage_is_ignored(self):
        store = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            os.makedirs(os.path.join(store, "models"))
            with open(os.path.join(store, "models", "a.json"), "w") as f:
                f.write("{not json")
            with open(os.path.join(store, "models", "b.json"), "w") as f:
                json.dump({"project": "c", "stack": None}, f)
            self.assertEqual(est.load_model("a"), {})
            self.assertEqual(est.load_model("b"), {})
            self.assertEqual(est.stacks(), {"c": None})
            est.save_model("we/ird:name", {"stack": None})
            self.assertEqual(est.load_model("we/ird:name")["project"], "we/ird:name")


def recalibrate(store, path, *args):
    return subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), "--recalibrate", path, *args],
                          capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=store))


class WithinARun(unittest.TestCase):
    def planned(self):
        store = tempfile.mkdtemp()
        root = os.path.join(store, "app")
        os.makedirs(root)
        units = [unit(i, items=5, kind="ac") for i in (1, 2, 3)] + [unit(4, deps=[1, 2, 3], items=5, kind="ac")]
        _, saved, path = plan_script(store, root, units)
        return store, path, saved

    def test_finished_units_re_estimate_the_later_waves_only(self):
        store, path, before = self.planned()
        self.assertEqual([w["units"] for w in before["waves"]], [[1, 2, 3], [4]])
        r = recalibrate(store, path, "2", "1=135", "2=135", "3=135")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Recalibrated: warming estimate, 3 unit(s) of app measured (3 in this run)", r.stdout)
        after = json.load(open(path, encoding="utf-8"))
        self.assertEqual(after["measured"], {"1": 135.0, "2": 135.0, "3": 135.0})
        for k in "123":
            self.assertEqual(after["unit_estimates"][k], before["unit_estimates"][k])   # already run: kept
        e4 = after["unit_estimates"]["4"]
        self.assertGreater(e4["p50"], before["unit_estimates"]["4"]["p50"])            # learned: slower
        self.assertIs(e4["cut"], True)                                                 # no longer cold
        self.assertEqual(e4["planner"], before["unit_estimates"]["4"]["planner"])
        self.assertEqual((after["waves"], after["mode"]), (before["waves"], before["mode"]))
        self.assertEqual(after["confidence"]["state"], "warming")

    def test_measurements_add_up_across_waves_and_are_not_counted_twice(self):
        store, path, _ = self.planned()
        recalibrate(store, path, "2", "1=135")
        r = recalibrate(store, path, "2", "1=135", "2=135")
        self.assertIn("2 unit(s) of app measured (2 in this run)", r.stdout)
        self.assertIn("cold estimate", r.stdout)                                       # two are not enough

    def test_bad_input_changes_nothing(self):
        store, path, before = self.planned()
        for args in (["2", "9=100"], ["3", "1=100"], ["0"], ["2", "1=0"], ["2", "1=soon"], ["x"], []):
            r = recalibrate(store, path, *args)
            self.assertEqual(r.returncode, 2, args)
            self.assertEqual(json.load(open(path, encoding="utf-8")), before, args)

    def test_cost_report_splits_a_units_minutes_by_phase(self):
        cost = load("cost_report_phase", "cost-report.py")

        def agent(i, meta, start, end, text="go"):
            lines = [{"timestamp": f"2026-11-01T{start}:00Z", "message": {"content": text}},
                     {"timestamp": f"2026-11-01T{end}:00Z"}]
            return f"log{i}", (dict(meta, toolUseId=f"t{i}", spawnDepth=2), lines)
        worker = [{"message": {"content": [{"type": "tool_use", "id": f"t{i}", "name": "Agent", "input": {}}
                                           for i in range(1, 5)]}}]
        subs = dict([agent(1, {"agentType": "bmad-batch-planner"}, "10:00", "10:20"),
                     agent(2, {"agentType": "haiku-implementer"}, "10:25", "11:05"),
                     agent(3, {}, "11:10", "11:30"), agent(4, {}, "11:20", "11:40"),   # two reviewers overlap
                     agent(5, {"agentType": "haiku-implementer"}, "12:00", "13:00")])  # another worker's coder
        self.assertEqual(cost.phase_minutes(worker, subs), {"code": 40, "plan": 20, "review": 30})


def est_units(project, pairs):
    """A recorded run of <project> whose M units are (minutes, recorded estimate)."""
    return {"project": project, "unit_minutes": [{"id": i, "size": "M", "min": m, "est": e}
                                                 for i, (m, e) in enumerate(pairs, 1)]}


class DriftAndGate(unittest.TestCase):
    def own(self, pairs):
        return est.samples_of([est_units("p", pairs)])

    def test_drift_is_the_latest_errors_rising_over_the_older_ones(self):
        steady = [(100, 110)] * est.DRIFT_WINDOW
        self.assertTrue(est.drifting(self.own(steady + [(300, 100)] * est.DRIFT_WINDOW)))
        self.assertFalse(est.drifting(self.own(steady + [(100, 110)] * est.DRIFT_WINDOW)))
        self.assertFalse(est.drifting(self.own(steady + [(300, 100)] * (est.DRIFT_WINDOW - 1))))  # too few
        self.assertFalse(est.drifting(self.own([(m, None) for m in [100] * 5 + [300] * 5])))       # no estimates

    def test_a_drifting_project_trains_on_its_latest_units_and_is_not_calibrated(self):
        pairs = [(100, 100)] * 10 + [(300, 100)] * est.DRIFT_WINDOW
        model = est.calibration("p", [est_units("p", pairs)])
        self.assertTrue(model["drift"])
        self.assertEqual(model["size"]["ac"]["M"], round((8 * 300 + est.K * 100) / (8 + est.K)))  # latest 8: 3x100, 5x300
        self.assertNotEqual(model["state"], "calibrated")
        self.assertEqual(model["measured"], 15)

    def test_estimates_that_lose_to_the_baseline_never_cut(self):
        worse = est.calibration("p", [est_units("p", [(100, 400)] * est.BEAT_MIN + [(100, 400)])])
        self.assertEqual((worse["state"], worse["gate"], worse["cut"]), ("warming", "worse", False))
        unproven = est.calibration("p", [est_units("p", [(100, 400)] * est.COLD_UNITS)])
        self.assertEqual((unproven["gate"], unproven["cut"]), ("unproven", True))

    def test_the_gate_reaches_the_plan_and_straggler(self):
        store = tempfile.mkdtemp()
        root = os.path.join(store, "p")
        os.makedirs(root)
        write_jsonl(os.path.join(store, "runs.jsonl"), [est_units("p", [(100, 400)] * 6)])
        out, saved, path = plan_script(store, root, [unit(1)])
        self.assertIn("against the project's median: worse", out)
        self.assertIs(saved["unit_estimates"]["1"]["cut"], False)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "straggler.py"), path, "1=9999"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0)

    def test_accuracy_reports_each_project_against_its_baseline(self):
        rows = [est_units("good", [(m, m) for m in [60, 140] * 3]), est_units("bad", [(100, 400)] * 6),
                est_units("new", [(100, 90)] * 2)]
        text = "\n".join(waves.accuracy(rows=rows))
        self.assertRegex(text, r"good: estimate 0\.00, baseline 0\.\d+ over 5 unit\(s\); beats the baseline")
        self.assertIn("bad: estimate 1.39, baseline 0.00 over 5 unit(s); does not beat the baseline", text)
        self.assertIn("new: estimate 0.11, baseline 0.00 over 1 unit(s); needs 5 units", text)
        only = "\n".join(waves.accuracy("bad", rows=rows))
        self.assertNotIn("good:", only)


T0 = dt.datetime(2026, 11, 29, 8, 0, tzinfo=dt.timezone.utc)


class Heartbeat(unittest.TestCase):
    """Handoff 1 #8: the orchestrator can see a parallel wave while it runs."""

    def plan(self, cut=True):
        folder = tempfile.mkdtemp()
        path = os.path.join(folder, "demo-plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"unit_estimates": {"1": {"p50": 100, "p80": 160, "budget": 250, "cut": cut},
                                          "2": {"p50": 100, "p80": 160, "budget": 250, "cut": cut}}}, f)
        return path

    def beat(self, path, unit, step, minutes):
        straggler.append(path, unit, step, T0 + dt.timedelta(minutes=minutes))

    def watch(self, path, at, limit=straggler.WATCH_MIN):
        clock = [T0 + dt.timedelta(minutes=at)]

        def sleep(sec):
            clock[0] += dt.timedelta(seconds=sec)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = straggler.watch(path, limit, clock=lambda: clock[0], sleep=sleep)
        return code, out.getvalue()

    def test_a_worker_beats_into_the_run_folder(self):
        path = self.plan()
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "straggler.py"), "beat", path, "2", "round-1"],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0)
        with open(os.path.join(os.path.dirname(path), "demo-heartbeat.jsonl"), encoding="utf-8") as f:
            line = json.loads(f.read())
        self.assertEqual((line["unit"], line["step"]), (2, "round-1"))
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "straggler.py"), "beat", "/no/such/dir/x-plan.json",
                            "1", "start"], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0)                      # never fails the worker
        self.assertIn("could not read its input", r.stdout)

    def test_the_watch_reports_each_level_once(self):
        path = self.plan()
        self.beat(path, 1, "start", 0)
        self.beat(path, 2, "start", 0)
        self.beat(path, 1, "round-3", 240)
        self.beat(path, 2, "done", 120)
        code, out = self.watch(path, at=245)
        self.assertEqual((code, out.split(":")[0]), (0, "Slow"))    # past its p80 first
        self.assertNotIn("unit 2", out)                           # done
        code, out = self.watch(path, at=246)
        self.assertEqual(code, 1, out)
        self.assertEqual(len(out.splitlines()), 1)
        self.assertIn("Straggler: unit 1 has run 251 min", out)   # the first poll past its budget of 250
        code, out = self.watch(path, at=260, limit=5)
        self.assertEqual(code, 0)
        self.assertIn("Still running: unit 1 (265 min)", out)     # not reported again

    def test_a_cold_unit_is_only_slow(self):
        path = self.plan(cut=False)
        self.beat(path, 1, "start", 0)
        self.beat(path, 1, "round-9", 290)
        code, out = self.watch(path, at=300)
        self.assertEqual(code, 0)
        self.assertIn("not cut", out)

    def test_a_silent_unit_and_a_restarted_one(self):
        path = self.plan()
        self.beat(path, 1, "start", 0)
        self.beat(path, 2, "start", 0)
        self.beat(path, 2, "done", 30)
        self.beat(path, 2, "start", 50)                            # fixed in place: a new start
        self.beat(path, 2, "round-1", 100)
        code, out = self.watch(path, at=100)
        self.assertIn("Silent: unit 1 has written no heartbeat for 100 min", out)
        self.assertNotIn("unit 2", out)                           # 50 min since its new start
        state = straggler.units_of(straggler.read_beats(path))
        self.assertEqual(state[2]["start"], T0 + dt.timedelta(minutes=50))

    def test_the_watch_ends_with_the_wave_or_its_time(self):
        path = self.plan()
        code, out = self.watch(path, at=0, limit=3)
        self.assertIn("no heartbeat yet", out)
        self.beat(path, 1, "start", 0)
        self.beat(path, 1, "done", 50)
        code, out = self.watch(path, at=60)
        self.assertEqual(code, 0)
        self.assertIn("Wave done", out)

    def test_the_worker_beats_and_the_orchestrator_watches(self):
        skill = os.path.dirname(SCRIPTS)
        worker = open(os.path.join(skill, "references", "worker.md"), encoding="utf-8").read()
        for line in ("Plan: <plan>", 'straggler.py" beat "<plan>" <n> start', "`planned`", "`round-<k>`", "`done`",
                     "`<budget>` is\n  `none`"):
            self.assertIn(line, worker)
        skill_md = open(os.path.join(skill, "references", "launch.md"), encoding="utf-8").read()
        for line in ('straggler.py" watch "<runs>/<slug>-plan.json"', "run_in_background: true",
                     'plan-waves.py" --recalibrate "<runs>/<slug>-plan.json" <next wave>'):
            self.assertIn(line, skill_md)

    def test_bad_heartbeat_lines_are_skipped(self):
        path = self.plan()
        with open(straggler.heartbeat_path(path), "w", encoding="utf-8") as f:
            f.write('{"unit": 1, "step": "start", "t": "2026-11-29T08:00:00"}\n'   # no time zone
                    'not json\n5\n{"unit": "x", "step": "s", "t": "2026-11-29T08:00:00+00:00"}\n')
        self.assertEqual(straggler.read_beats(path), [])


class BigFiles(unittest.TestCase):
    """The big-file term: each unit's lines over BIG_FILE are recorded with its
    minutes, so a project's own rate can be learned from them."""

    def test_the_plan_and_the_recorded_unit_carry_big_lines(self):
        """AC-5: a new runs.jsonl unit record carries big_lines, the lines over
        BIG_FILE across its files as planned (each file once); a plan from
        before has none, and none is recorded rather than a made-up 0."""
        store = tempfile.mkdtemp()
        root = os.path.join(store, "app")
        os.makedirs(root)
        for name, n in (("big.ts", 6500), ("small.ts", 100)):
            with open(os.path.join(root, name), "w", encoding="utf-8") as f:
                f.write("x\n" * n)
        _, saved, _ = plan_script(store, root, [unit(1, items=5, files=["big.ts", "small.ts", "big.ts"]),
                                                unit(2, items=5, files=["small.ts"])])
        self.assertEqual(saved["unit_estimates"]["1"]["big_lines"], 6500 - est.BIG_FILE)
        self.assertEqual(saved["unit_estimates"]["2"]["big_lines"], 0)
        # Without --root no file can be read: big_lines is unknown, so left out.
        bare = os.path.join(store, "bare-plan.json")
        with open(bare, "w", encoding="utf-8") as f:
            json.dump({"units": [unit(1, items=5, files=["big.ts"])]}, f)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), bare, "--project", "app"],
                           capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=store))
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(bare, encoding="utf-8") as f:
            self.assertNotIn("big_lines", json.load(f)["unit_estimates"]["1"])
        cost = load("cost_report_big", "cost-report.py")
        run_dir = load("run_dir_big", "run_dir.py")
        repo = os.path.join(tempfile.mkdtemp(), "my-repo")
        spans = {"worker_spans": [{"unit": 1, "start": "a", "min": 200}, {"unit": 2, "start": "b", "min": 60}]}
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            folder = run_dir.run_dir(repo, "s1", create=True)
            with open(os.path.join(folder, "s1-plan.json"), "w", encoding="utf-8") as f:
                json.dump(saved, f)
            got = cost.unit_minutes(spans, "s1", repo)
            self.assertEqual([u.get("big_lines") for u in got], [6500 - est.BIG_FILE, 0])
            with open(os.path.join(folder, "s1-plan.json"), "w", encoding="utf-8") as f:
                json.dump({"units": saved["units"]}, f)                     # a plan from before big_lines
            got = cost.unit_minutes(spans, "s1", repo)
            self.assertEqual([u.get("big_lines", "absent") for u in got], ["absent", "absent"])

    RATE = 90  # the project's true minutes per 1000 big-file lines, three times the prior

    def rows(self, n_big, old=0):
        """Ten units without big files (base 40, 10 min per ac item), n_big
        with 10 items and 1000..n_big x 1000 big-file lines at RATE, and old
        rows from before big_lines: units as slow as big ones, but no field."""
        units = [{"id": i, "size": "M", "min": 40 + 10 * i, "items": i} for i in range(1, 11)]
        units += [{"id": 10 + k, "size": "M", "min": 140 + self.RATE * k, "items": 10, "big_lines": 1000 * k}
                  for k in range(1, n_big + 1)]
        units += [{"id": 100 + k, "size": "M", "min": 140 + self.RATE * k, "items": 10} for k in range(1, old + 1)]
        return [{"project": "p", "unit_minutes": units}]

    def test_enough_big_file_units_learn_the_projects_rate(self):
        """With BIG_FIT_MIN or more units with big files, the rate is their
        median slope moved off BIG_FILE_MIN by K, and it converges on the
        true rate as units add up; a new unit's estimate uses it."""
        five, forty = (est.calibration("p", self.rows(n)) for n in (est.BIG_FIT_MIN, 40))
        for model, n in ((five, est.BIG_FIT_MIN), (forty, 40)):
            self.assertAlmostEqual(model["big_rate"], (n * self.RATE + est.K * est.BIG_FILE_MIN) / (n + est.K))
            self.assertIn(f"fitted to {n} units with big files in p", model["big_source"])
            self.assertEqual((model["base"], model["rate"]["ac"]), (40, 10))   # big units don't skew the items
        self.assertLess(abs(forty["big_rate"] - self.RATE), 0.1 * self.RATE)
        self.assertLess(abs(forty["big_rate"] - self.RATE), abs(five["big_rate"] - self.RATE))
        u = {"size": "M", "items": 10, "big_lines": 2000}
        self.assertEqual(est.unit_minutes(u, forty), round(140 + 2 * forty["big_rate"]))

    def test_under_the_minimum_the_constant_is_used(self):
        """Fewer than BIG_FIT_MIN units with big files keep BIG_FILE_MIN; old
        rows without big_lines load as 0 and don't count toward it."""
        model = est.calibration("p", self.rows(est.BIG_FIT_MIN - 1, old=10))
        self.assertEqual(model["big_rate"], est.BIG_FILE_MIN)
        self.assertIn(f"default; {est.BIG_FIT_MIN - 1} of {est.BIG_FIT_MIN}", model["big_source"])
        self.assertEqual(est.unit_minutes({"size": "M", "items": 10, "big_lines": 2000}, model),
                         round(model["base"] + 10 * model["rate"]["ac"] + 2 * est.BIG_FILE_MIN))
        # Enough units, but all with the same big_lines and nothing to compare
        # them with: no slope, so still the constant.
        same = [{"project": "p", "unit_minutes": [{"id": k, "size": "M", "min": 300, "items": 10, "big_lines": 1000}
                                                  for k in range(1, est.BIG_FIT_MIN + 1)]}]
        self.assertEqual(est.calibration("p", same)["big_rate"], est.BIG_FILE_MIN)

    def test_mixed_rows_plan_report_and_print_the_rate(self):
        """New rows with big_lines beside old rows without: --accuracy and
        runs-summary.py still run, and the plan prints the learned rate."""
        store = tempfile.mkdtemp()
        run = {"session": "s1", "slug": "s1", "start": "2026-11-20T10:00:00Z", "usd": 12.5, "min_wall": 300,
               "min_user_wait": 20, "min_slowest_worker": 120, "min_synthesis": 50, "min_rest": 30, "workers": 2,
               "units_reviewed": 2, "first_review_high_medium": 1, "fix_merge_commits": 0,
               "mtok_w1h_subagents": 1.0, "turn_budget_hit": [], "mode": "Mode: lane (≈200 min; lane ≈200 min)"}
        write_jsonl(os.path.join(store, "runs.jsonl"), [dict(run, **r) for r in self.rows(est.BIG_FIT_MIN, old=3)])
        env = dict(os.environ, BMAD_RUNS_DIR=store)
        for script, args in (("plan-waves.py", ["--accuracy"]), ("runs-summary.py", [])):
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        root = os.path.join(store, "p")
        os.makedirs(root)
        out, _, _ = plan_script(store, root, [unit(1, items=5)])
        rate = (est.BIG_FIT_MIN * self.RATE + est.K * est.BIG_FILE_MIN) / (est.BIG_FIT_MIN + est.K)
        self.assertIn(f"per 1000 lines over {est.BIG_FILE} in a file {rate:.0f} "
                      f"(fitted to {est.BIG_FIT_MIN} units with big files in p)", out)

    def test_recalibrating_within_a_run_learns_from_its_big_files(self):
        """--recalibrate passes each finished unit's planned big_lines on, so
        a run's own big-file units move the later waves' estimates."""
        store = tempfile.mkdtemp()
        root = os.path.join(store, "app")
        os.makedirs(root)
        for k in range(1, 7):
            with open(os.path.join(root, f"f{k}.ts"), "w", encoding="utf-8") as f:
                f.write("x\n" * (est.BIG_FILE + 1000 * min(k, 4)))
        first = [unit(k, items=5, files=[f"f{k}.ts"]) for k in range(1, 6)]
        _, saved, path = plan_script(store, root, first + [unit(6, deps=range(1, 6), items=5, files=["f6.ts"])])
        self.assertEqual(saved["unit_estimates"]["6"]["p50"], round(est.BASE_ITEMS + 50 + 4 * est.BIG_FILE_MIN))
        waves_after = [str(i) for i, w in enumerate(saved["waves"], 1) if 6 in w["units"]]
        done = [f"{k}={est.BASE_ITEMS + 50 + self.RATE * min(k, 4)}" for k in range(1, 6)]
        r = recalibrate(store, path, waves_after[0], *done)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(path, encoding="utf-8") as f:
            after = json.load(f)
        rate = (5 * self.RATE + est.K * est.BIG_FILE_MIN) / (5 + est.K)
        self.assertEqual(after["unit_estimates"]["6"]["p50"], round(est.BASE_ITEMS + 50 + 4 * rate))


class OldRows(unittest.TestCase):
    def test_rows_that_are_not_well_formed_are_skipped(self):
        rows = ["garbage", {"unit_minutes": "x"}, {"project": "p", "unit_minutes": [
            1, {"size": "M", "min": "abc"}, {"size": "M", "min": 0}, {"size": "M", "min": -5},
            {"size": "XL", "min": 100, "items": "7"}, {"min": 50}]}]
        got = est.samples_of(rows)
        self.assertEqual(got, [{"project": "p", "size": "L", "min": 100.0, "kind": "ac", "items": 7, "est": None,
                                "big_lines": 0}])

    def test_old_rows_still_plan_and_report(self):
        """AC-6: rows from before kinds, estimates, phases and states still load,
        and --accuracy and runs-summary.py keep working."""
        store = tempfile.mkdtemp()
        row = {"project": "legacy", "session": "s1", "slug": "s1", "start": "2026-10-01T10:00:00Z", "usd": 12.5, "min_wall": 300,
               "min_user_wait": 20, "min_slowest_worker": 120, "min_synthesis": 50, "min_rest": 30, "workers": 2,
               "units_reviewed": 2, "first_review_high_medium": 1, "fix_merge_commits": 0,
               "mtok_w1h_subagents": 1.0, "turn_budget_hit": [], "mode": "Mode: lane (≈200 min; lane ≈200 min)",
               "unit_minutes": [{"id": 1, "size": "M", "min": 120, "items": 30}, {"id": 2, "size": "S", "min": 50}]}
        old = [row, dict(row, session="s2", slug="s2", unit_minutes=None), "{broken json"]
        write_jsonl(os.path.join(store, "runs.jsonl"), old)
        env = dict(os.environ, BMAD_RUNS_DIR=store)
        for script, args in (("plan-waves.py", ["--accuracy"]), ("plan-waves.py", ["--accuracy", "--project", "legacy"]),
                             ("runs-summary.py", [])):
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            if script == "plan-waves.py":
                self.assertIn("Accuracy over 2 unit(s)", r.stdout)
                self.assertIn("legacy: needs 5 units", r.stdout)
        root = os.path.join(store, "legacy")
        os.makedirs(root)
        _, saved, _ = plan_script(store, root, [unit(1, items=30)])
        self.assertEqual(saved["confidence"]["measured"], 2)

    def test_cost_report_records_the_state_the_run_was_planned_in(self):
        cost = load("cost_report_state", "cost-report.py")
        run_dir = load("run_dir_state", "run_dir.py")
        store = tempfile.mkdtemp()
        root = os.path.join(tempfile.mkdtemp(), "my-repo")
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            folder = run_dir.run_dir(root, "s1", create=True)
            path = os.path.join(folder, "s1-plan.json")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"units": [unit(1)], "confidence": {"state": "warming", "measured": 4}}, f)
            self.assertEqual(cost.estimate_state("s1", root), "warming")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"units": [unit(1)]}, f)                     # a plan from before the states
            self.assertIsNone(cost.estimate_state("s1", root))


if __name__ == "__main__":
    unittest.main()
