"""Unit tests for the skill's Python scripts. Run by scripts/self-test.sh.

Each fix to a script should add a case here that fails without the fix.
"""
import contextlib
import glob
import importlib.util
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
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


waves = load("plan_waves", "plan-waves.py")
est = load("estimate", "estimate.py")
straggler = load("straggler", "straggler.py")
journal = load("journal", "journal.py")
log_event = load("log_event", "log-event.py")


SKILL_DIR = os.path.dirname(SCRIPTS)
DASHBOARD_DIR = os.path.join(os.path.dirname(SKILL_DIR), "bmad-batch-dashboard")
SPLIT_SKILL = os.path.join(os.path.dirname(SKILL_DIR), "bmad-batch-build-split", "SKILL.md")
# The orchestrator's instructions: SKILL.md is a spine, and each phase's steps
# live in one of these references, read when the run reaches that phase.
PHASE_REFS = ("setup.md", "intake.md", "schedule.md", "approval.md", "launch.md", "gate.md",
              "synthesis-dispatch.md", "report.md")


def skill_file(*parts):
    with open(os.path.join(SKILL_DIR, *parts), encoding="utf-8") as fh:
        return fh.read()


def split_skill():
    with open(SPLIT_SKILL, encoding="utf-8") as fh:
        return fh.read()


def skill_instructions():
    """SKILL.md and every phase reference, the text the orchestrator follows."""
    return "\n".join([skill_file("SKILL.md")] + [skill_file("references", f) for f in PHASE_REFS])


def frontmatter_errors(text):
    """Problems a strict YAML parser (the `skills` installer) finds in a file's
    frontmatter. Claude Code reads frontmatter leniently, so a broken one still
    works locally and only fails on a fresh install."""
    if not text.startswith("---"):
        return ["no frontmatter"]
    head = text.split("---", 2)[1]
    try:
        import yaml
    except ImportError:
        # Without PyYAML, catch the mistake that happened: a quote inside a
        # single-quoted value (it must be doubled, '').
        bad = [k for k, v in (ln.split(":", 1) for ln in head.splitlines() if ":" in ln and not ln.startswith(" "))
               if v.strip().startswith("'") and "'" in v.strip()[1:-1].replace("''", "")]
        return [f"unescaped quote in {k}" for k in bad]
    try:
        data = yaml.safe_load(head)
    except yaml.YAMLError as exc:
        return [str(exc).splitlines()[0]]
    return [] if isinstance(data, dict) and data.get("name") and data.get("description") else ["no name or description"]


class Frontmatter(unittest.TestCase):
    def test_skill_and_agents_parse_strictly(self):
        files = [os.path.join(SKILL_DIR, "SKILL.md")] + [
            os.path.join(SKILL_DIR, "agents", f) for f in os.listdir(os.path.join(SKILL_DIR, "agents"))] + [
            os.path.join(DASHBOARD_DIR, "SKILL.md"),
            os.path.join(os.path.dirname(SKILL_DIR), "bmad-batch-build-split", "SKILL.md")]
        for f in files:
            self.assertEqual(frontmatter_errors(open(f, encoding="utf-8").read()), [], f)

    def test_a_quote_inside_single_quotes_is_caught(self):
        self.assertTrue(frontmatter_errors("---\nname: x\ndescription: 'the units' sizes'\n---\n"))


def unit(i, size="M", deps=()):
    return {"id": i, "title": f"u{i}", "size": size, "depends_on": list(deps)}


class PlanWaves(unittest.TestCase):
    def test_independent_units_run_in_parallel(self):
        self.assertEqual(waves.plan([unit(1), unit(2), unit(3)])["mode"], "parallel")

    def test_a_chain_runs_as_a_lane(self):
        self.assertEqual(waves.plan([unit(1), unit(2, deps=[1]), unit(3, deps=[2])])["mode"], "lane")

    def test_dependencies_make_waves(self):
        r = waves.plan([unit(1, "L"), unit(2, "L"), unit(3, deps=[1, 2]), unit(4, deps=[1]), unit(5, deps=[2])])
        self.assertEqual(r["mode"], "waves")
        self.assertEqual([w["units"] for w in r["waves"]], [[1, 2], [3, 4, 5]])
        self.assertLess(r["estimate"], r["lane"])

    def test_two_small_units_stay_in_one_lane(self):
        self.assertEqual(waves.plan([unit(1, "S"), unit(2, "S")])["mode"], "lane")

    def test_a_large_independent_group_is_capped_into_several_waves(self):
        r = waves.plan([unit(i) for i in range(1, 13)], max_par=4)
        self.assertEqual([w["units"] for w in r["waves"]], [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12]])
        self.assertEqual(r["mode"], "waves")
        self.assertEqual(r["capped"], 4)
        self.assertIn("exceeds the cap of 4", waves.mode_line([unit(i) for i in range(1, 13)], r))

    def test_the_cap_tightens_with_other_active_runs(self):
        self.assertEqual([waves.cap_for(n) for n in (0, 1, 2, 5)], [4, 3, 2, 2])

    def test_advice_for_a_chain(self):
        units = [unit(1), unit(2, deps=[1]), unit(3, deps=[2])]
        self.assertIn("chain", waves.advise(units, waves.plan(units))[0])

    def test_advice_for_a_narrow_run(self):
        units = [unit(1, "L"), unit(2, "L"), unit(3, "L", deps=[1, 2]), unit(4, "L", deps=[1, 2]),
                 unit(5, "L", deps=[3, 4]), unit(6, "L", deps=[3, 4])]
        r = waves.plan(units)
        self.assertEqual(r["mode"], "waves")
        self.assertIn("narrow", waves.advise(units, r)[0])

    def test_advice_without_tests(self):
        # like the 2026-10-27 POC: a foundation, shared logic, then screens, 3 at most at once
        units = [unit(1, "L"), unit(2, deps=[1]), unit(3, deps=[1]),
                 unit(4, deps=[2]), unit(5, deps=[2]), unit(6, deps=[2])]
        r = waves.plan(units)
        self.assertEqual(waves.advise(units, r), [])
        self.assertIn("no tests", waves.advise(units, r, no_tests=True)[0])

    def test_no_advice_for_wide_independent_work(self):
        units = [unit(i) for i in range(1, 5)]
        self.assertEqual(waves.advise(units, waves.plan(units), no_tests=True), [])

    def test_a_cycle_is_rejected(self):
        with self.assertRaises(SystemExit):
            waves.plan([unit(1, deps=[2]), unit(2, deps=[1])])


class PlanEstimates(unittest.TestCase):
    """sonar-zero-5 (2026-11-07) was estimated at 6 h and took 13.4 h: a unit
    took 315 min, and nothing in the plan could say so."""

    def model(self, rows=()):
        return est.calibration(rows=list(rows))

    def test_items_drive_the_minutes_and_size_is_the_fallback(self):
        m = self.model()
        self.assertEqual(est.unit_minutes(unit(1, "S"), m), 50)
        self.assertEqual(est.unit_minutes(dict(unit(1, "S"), items=21, kind="finding"), m), 86)   # 85 min
        self.assertEqual(est.unit_minutes(dict(unit(1, "S"), items=46, kind="finding"), m), 141)  # 140 min

    def test_a_huge_file_adds_minutes(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "route.ts"), "w") as f:
            f.write("x\n" * 6500)
        u = dict(unit(7, "L"), items=64, kind="finding", files=["route.ts"])
        self.assertAlmostEqual(est.unit_minutes(u, self.model(), d), 315, delta=20)  # measured: 315

    def test_one_measurement_already_moves_the_estimate(self):
        rows = [{"project": "a", "unit_minutes": [{"id": 1, "size": "M", "min": 300}]}]
        m = est.calibration("a", rows)
        self.assertEqual(m["size"]["ac"]["M"], 150)        # (1 x 300 + 3 x 100) / 4
        self.assertEqual(m["size"]["ac"]["S"], 50)
        self.assertEqual(m["size_source"]["ac"]["M"], "1 in a")

    def test_a_projects_own_runs_train_its_model_and_no_other(self):
        rows = [{"project": "big", "unit_minutes": [{"id": i, "size": "M", "min": 300}]} for i in range(3)] + \
               [{"project": "small", "unit_minutes": [{"id": 9, "size": "M", "min": 40}]}]
        a, b = est.calibration("big", rows), est.calibration("small", rows)
        self.assertEqual(a["size"]["ac"]["M"], 200)        # (3 x 300 + 3 x 100) / 6
        self.assertEqual(b["size"]["ac"]["M"], 85)         # (1 x 40 + 3 x 100) / 4: big's runs count for nothing

    def test_minutes_per_item_are_learned(self):
        rows = [{"project": "a", "unit_minutes": [{"id": i, "size": "L", "min": 40 + 5 * 20, "items": 20,
                                                    "kind": "finding"} for i in range(1, 6)]}]
        self.assertGreater(est.calibration("a", rows)["rate"]["finding"], est.KIND_RATE["finding"])

    def test_the_spread_is_a_default_until_there_are_measurements(self):
        self.assertEqual(self.model()["spread"], est.COLD_SPREAD)  # nothing measured: cold
        rows = [{"project": "a", "unit_minutes": [{"id": i, "size": "M", "min": m} for i, m in
                                                   enumerate([100, 100, 100, 100, 100, 400, 400, 400], 1)]}]
        self.assertGreater(est.calibration("a", rows)["spread"], est.COLD_SPREAD)

    def test_a_budget_is_twice_the_estimate_and_at_least_an_hour_over(self):
        self.assertEqual((waves.budget(200), waves.budget(20)), (400, 80))

    def test_the_critical_path_unit_goes_first_when_a_wave_is_full(self):
        # 1 (small) holds up 3 (large); 2 and 4 are large and independent. With
        # two workers the first wave must hold 1, not a second large unit.
        units = [unit(1, "S"), unit(2, "L"), unit(3, "L", deps=[1]), unit(4, "L")]
        r = waves.plan(units, max_par=2)
        self.assertEqual([w["units"] for w in r["waves"]], [[1, 2], [3, 4]])

    def test_similar_units_share_a_wave(self):
        units = [unit(1, "S"), unit(2, "L"), unit(3, "S"), unit(4, "L")]
        r = waves.plan(units, max_par=2)
        self.assertEqual([w["units"] for w in r["waves"]], [[2, 4], [1, 3]])
        in_order = waves.plan([unit(1, "L"), unit(2, "S"), unit(3, "L"), unit(4, "S")], max_par=2)["waves_total"]
        self.assertEqual(r["waves_total"], in_order)

    def test_a_ready_unit_fills_a_wave_that_a_level_would_leave_short(self):
        # 3 needs only 1: it joins 2 and 4 in the second wave, so three waves become two.
        units = [unit(1), unit(2), unit(3, deps=[1]), unit(4)]
        self.assertEqual(len(waves.plan(units, max_par=2)["waves"]), 2)

    def test_critical_path_and_stragglers(self):
        units = [unit(1, "S"), unit(2, "L", deps=[1]), unit(3, "S"), unit(4, "S")]
        t = {1: 50, 2: 300, 3: 50, 4: 50}
        self.assertEqual(waves.critical_path(units, t), ([1, 2], 350))
        self.assertEqual(len(waves.stragglers(units, t)), 1)
        self.assertEqual(waves.stragglers([unit(1), unit(2)], {1: 300, 2: 100}), [])

    def test_queued_suites_stretch_a_parallel_wave(self):
        units = [unit(i) for i in range(1, 5)]
        free = waves.plan(units)["estimate"]
        busy = waves.plan(units, queue=waves.contention(0, ncpu=4, slots=4))["estimate"]
        self.assertGreater(busy, free)
        self.assertEqual(waves.contention(0, ncpu=12, slots=12)(4), 1.0)   # 4 suites of 3 workers fit 12 CPUs
        self.assertGreater(waves.contention(2, ncpu=12, slots=12)(4), 1.0)

    def test_units_sharing_a_file_are_chained(self):
        units = [dict(unit(1), files=["a.ts", "r.ts"]), dict(unit(2), files=["r.ts"]), dict(unit(3), files=["b.ts"])]
        added = waves.chain_same_file(units)
        self.assertEqual(added, [(2, 1, "r.ts")])
        self.assertEqual(units[1]["depends_on"], [1])
        self.assertIn("r.ts", units[1]["reason"])
        self.assertEqual(units[2]["depends_on"], [])
        self.assertEqual(waves.chain_same_file(units), [])  # nothing left to chain

    def test_a_dependency_through_another_unit_already_orders_two_units(self):
        units = [dict(unit(1), files=["r.ts"]), unit(2, deps=[1]), dict(unit(3, deps=[2]), files=["r.ts"])]
        self.assertEqual(waves.chain_same_file(units), [])

    def test_the_split_line_says_how_a_one_file_unit_is_cut(self):
        line = waves.too_big([dict(unit(7), items=64, files=["route.ts"])])[0]
        self.assertIn("run in turn", line)
        self.assertIn("route.ts", line)

    def test_a_long_run_is_compared_with_building_directly(self):
        result = {"waves": [{"units": [1], "run": "lane", "minutes": 300}], "mode": "waves", "estimate": 300}
        self.assertIn("long", waves.advise([unit(1)], result, t={1: 300})[0])
        self.assertEqual(waves.advise([unit(1)], dict(result, estimate=100), t={1: 100}), [])
        self.assertEqual(waves.advise([unit(1)], dict(result, estimate=100), t={1: 900}), [])

    def test_a_long_p80_suggests_shipping_the_first_wave(self):
        two = {"waves": [{"units": [1, 2], "run": "parallel"}, {"units": [3], "run": "lane"}]}
        self.assertIn("unit 1, 2", waves.long_run(two, 400))
        self.assertIsNone(waves.long_run(two, 200))
        self.assertIsNone(waves.long_run({"waves": [{"units": [1], "run": "lane"}]}, 900))

    def test_accuracy_says_whether_estimates_run_low(self):
        rows = [{"project": "a", "mode": "Mode: waves (≈100 min; x)", "min_wall": 250, "workers": 1,
                 "unit_minutes": [{"id": 1, "size": "M", "min": 250, "est": 100},
                                  {"id": 2, "size": "S", "min": 120}]}]
        text = "\n".join(waves.accuracy(rows=rows))
        self.assertIn("2 unit(s)", text)
        self.assertIn("estimates run low", text)
        self.assertIn("1 had the estimate recorded", text)
        self.assertIn("whole runs: 1", text)
        self.assertIn("no measured units", waves.accuracy(rows=[])[0])

    def run_script(self, units, *extra, profile=None):
        d = tempfile.mkdtemp()
        if profile is not None:
            os.makedirs(os.path.join(d, ".claude"))
            with open(os.path.join(d, ".claude", "bmad-batch-project.json"), "w", encoding="utf-8") as f:
                f.write(profile if isinstance(profile, str) else json.dumps(profile))
        path = os.path.join(d, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"units": units}, f)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), path, "--root", d, *extra],
                           capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=d))
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(path, encoding="utf-8") as f:
            return r.stdout, json.load(f)

    def test_the_script_prints_a_range_budgets_and_the_critical_path(self):
        out, saved = self.run_script([dict(unit(1), items=20), dict(unit(2, deps=[1]), items=30)])
        self.assertIn("p80 ≈", out)
        self.assertIn("Critical path: 1 → 2", out)
        self.assertIn("budget", out)
        self.assertGreater(saved["estimate_p80"], saved["estimate"])
        e = saved["unit_estimates"]["1"]
        self.assertEqual(e["budget"], waves.budget(e["p50"], e["p80"], "cold"))
        self.assertEqual(saved["critical_path"]["units"], [1, 2])

    def test_the_script_chains_units_that_share_a_file_and_saves_it(self):
        out, saved = self.run_script([dict(unit(1), files=["r.ts"]), dict(unit(2), files=["r.ts"])])
        self.assertIn("Chained: unit 2 now depends on unit 1", out)
        self.assertEqual(saved["units"][1]["depends_on"], [1])

    def test_only_small_low_risk_units_plan_on_sonnet_and_only_when_the_profile_opts_in(self):
        units = [dict(unit(1, "S"), risk="low"), dict(unit(2, "S"), risk="med"), dict(unit(3, "M"), risk="low"),
                 unit(4, "S")]  # no risk: no intake
        out, saved = self.run_script(units, profile={"sonnet_planner": True})
        planners = {k: v["planner"] for k, v in saved["unit_estimates"].items()}
        self.assertEqual(planners, {"1": "sonnet", "2": "opus", "3": "opus", "4": "opus"})
        self.assertIn("Planner: sonnet for unit 1 ", out)
        # Off by default, and fails closed on a missing, false or broken profile.
        for profile in (None, {}, {"sonnet_planner": False}, {"sonnet_planner": "true"}, "{not json", "[]"):
            out, saved = self.run_script([dict(unit(1, "S"), risk="low")], profile=profile)
            self.assertEqual(saved["unit_estimates"]["1"]["planner"], "opus", profile)
            self.assertNotIn("Planner:", out)

    def test_accuracy_runs_from_the_command_line(self):
        d = tempfile.mkdtemp()
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), "--accuracy"],
                           capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=d))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no measured units", r.stdout)

    def test_cost_report_keeps_items_and_the_estimate_for_the_accuracy_check(self):
        cost = load("cost_report_est", "cost-report.py")
        run_dir = load("run_dir_est", "run_dir.py")
        store = tempfile.mkdtemp()
        root = os.path.join(tempfile.mkdtemp(), "my-repo")
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            folder = run_dir.run_dir(root, "s1", create=True)
            with open(os.path.join(folder, "s1-plan.json"), "w", encoding="utf-8") as f:
                json.dump({"units": [dict(unit(1), items=20), unit(2)],
                           "unit_estimates": {"1": {"p50": 84, "p80": 134, "budget": 168}}}, f)
            got = cost.unit_minutes({"worker_spans": [{"unit": 1, "start": "a", "min": 90},
                                                      {"unit": 2, "start": "b", "min": 40}]}, "s1", root)
        self.assertEqual(got, [{"id": 1, "size": "M", "min": 90, "items": 20, "est": 84},
                               {"id": 2, "size": "M", "min": 40}])


class Straggler(unittest.TestCase):
    PLAN = {"unit_estimates": {"1": {"p50": 100, "p80": 160, "budget": 200}, "2": {"p50": 50, "p80": 80, "budget": 110}}}

    def test_a_unit_past_its_budget_is_a_straggler_and_past_its_p80_slow(self):
        got = dict(straggler.check(self.PLAN, {1: 150, 2: 120}))
        self.assertEqual(sorted(got), ["straggler"])
        self.assertIn("Straggler: unit 2 has run 120 min, over its budget of 110", got["straggler"])
        slow = straggler.check(self.PLAN, {1: 170, 2: 10})
        self.assertEqual([level for level, _ in slow], ["slow"])
        self.assertEqual(straggler.check(self.PLAN, {1: 90}), [])
        self.assertEqual(straggler.check(self.PLAN, {9: 999}), [])  # a unit without an estimate

    def run_it(self, *args):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "plan.json")
        with open(path, "w") as f:
            json.dump(self.PLAN, f)
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "straggler.py"), path, *args],
                              capture_output=True, text=True, encoding="utf-8")

    def test_exit_code_is_1_only_for_a_straggler(self):
        self.assertEqual(self.run_it("1=90").returncode, 0)
        self.assertEqual(self.run_it("1=170").returncode, 0)
        self.assertEqual(self.run_it("1=250").returncode, 1)

    def test_bad_input_does_not_fail_the_caller(self):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "straggler.py"), "/no/such/plan.json", "x"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0)
        self.assertIn("could not read", r.stdout)


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("".join(json.dumps(r) + "\n" for r in rows))


def call(i, name, inp, t):
    return {"type": "assistant", "timestamp": t,
            "message": {"id": f"m{i}", "content": [{"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}]}}


def result(i, text, t, error=True):
    return {"type": "user", "timestamp": t,
            "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{i}", "is_error": error, "content": text}]}}


class Journal(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.session = os.path.join(self.dir, "s1.jsonl")
        os.makedirs(os.path.join(self.dir, "s1", "subagents"))
        t = "2026-10-26T10:00:00Z"
        write_jsonl(self.session, [
            {"type": "user", "timestamp": t, "message": {"content": "<command-name>/bmad-batch-build</command-name>"}},
            call(1, "Agent", {"description": "worker 1", "prompt": "x"}, t),
            call(2, "Bash", {"command": "bash check-unit.sh wt br spec"}, t),
            result(2, "Exit code 1\nNOT READY: status is 'missing'", t),
            call(3, "SendMessage", {"to": "aw1", "message": "go on"}, t),
            call(4, "Bash", {"command": "python cost-report.py --record run --root D:/repo"}, "2026-10-26T11:00:00Z"),
            # After --record: later work in the session, not the run's.
            call(5, "Bash", {"command": "grep x y"}, "2026-10-26T11:05:00Z"),
            result(5, "Exit code 1\nfatal: later investigation", "2026-10-26T11:05:00Z"),
        ])
        late = os.path.join(self.dir, "s1", "subagents", "agent-late")
        write_jsonl(late + ".jsonl", [
            {"type": "user", "timestamp": "2026-10-26T12:00:00Z", "message": {"content": "look into x"}},
            call(30, "Bash", {"command": "sleep 60"}, "2026-10-26T12:00:00Z"),
            result(30, "<tool_use_error>Blocked: sleep 60 followed by: x</tool_use_error>", "2026-10-26T12:00:00Z"),
        ])
        json.dump({"agentType": "general-purpose"}, open(late + ".meta.json", "w"))
        sub = os.path.join(self.dir, "s1", "subagents", "agent-aw1")
        write_jsonl(sub + ".jsonl", [
            {"type": "user", "timestamp": t, "message": {"content": "You are a Build Auto worker for one unit.\nUnit: 1"}},
            call(10, "Bash", {"command": "sleep 60; tail x.log"}, t),
            result(10, "<tool_use_error>Blocked: sleep 60 followed by: tail x.log</tool_use_error>", t),
            call(11, "Bash", {"command": "rm -rf node_modules"}, t),
            result(11, "Permission for this action was denied by the Claude Code auto mode classifier. "
                       "Reason: [Interfere With Workloads]. More text", t),
            call(12, "Bash", {"command": "cat > a <<'EOF'"}, t),
            result(12, "Exit code 2\n/usr/bin/bash: eval: line 1: unexpected EOF while looking for matching `)'", t),
            call(13, "Bash", {"command": "npm test"}, "2026-10-26T10:30:00Z"),
            result(13, "Exit code 1\nRangeError: options.minThreads and options.maxThreads must not conflict",
                   "2026-10-26T10:30:00Z"),
            {"type": "assistant", "timestamp": "2026-10-26T10:40:00Z", "message": {"id": "m99", "content": [
                {"type": "text", "text": "SPEC: /x/spec.md\nSTATUS: done\nBLOCKED: none\nHEAD: abc\n"
                                         "INTERFACES: none\nSKILL ISSUES: heavy.sh broke vitest | bg.sh wait too short; it returned early"}]}},
        ])
        json.dump({"agentType": "bmad-batch-worker", "toolUseId": "t1"}, open(sub + ".meta.json", "w"))
        self.store = os.path.join(self.dir, "store")
        os.makedirs(self.store)
        write_jsonl(os.path.join(self.store, "events.jsonl"), [
            {"end": "2026-10-26T10:20:00+00:00", "tool": "bg:test", "cwd": "D:/repo/.claude/worktrees/run-1",
             "rc": 1, "cmd": "npm test", "error": "RangeError: conflict"},
            {"end": "2026-10-26T10:20:00+00:00", "tool": "heavy", "cwd": "D:/other", "rc": 1, "cmd": "x", "error": "e"},
            # Another run in the same project, whose slug merely starts the same.
            {"end": "2026-10-26T10:20:00+00:00", "tool": "heavy", "cwd": "D:/repo/.claude/worktrees/runaway-1",
             "rc": 1, "cmd": "y", "error": "e"},
            {"end": "2026-10-20T10:20:00+00:00", "tool": "heavy", "cwd": "D:/repo", "rc": 1, "cmd": "old", "error": "e"},
        ])

    def test_buckets(self):
        j = journal.build(self.session, "run", "D:/repo", self.store)
        c = j["counts"]
        self.assertEqual(c.get("gate_failed"), 1)
        self.assertEqual(c.get("harness_block"), 1)
        self.assertEqual(c.get("classifier_denial"), 1)
        self.assertEqual(c.get("shell_syntax"), 1)
        self.assertEqual(c.get("command_failed"), 1)
        self.assertEqual(c.get("skill_issue"), 2)
        self.assertEqual(c.get("resume"), 1)
        # Only the event inside the run's window and root counts.
        self.assertEqual(c.get("wrapper_failed"), 1)

    def test_labels_and_reply(self):
        j = journal.build(self.session, "run", "D:/repo", self.store)
        whos = {it["who"] for it in j["items"]}
        self.assertIn("worker u1", whos)
        self.assertIn("resumed worker u1", {it["detail"] for it in j["items"] if it["bucket"] == "resume"})
        self.assertEqual(j["timeline"][0]["result"], "STATUS done")
        self.assertIn("Interfere With Workloads", journal.markdown(j))

    def test_synthesis_escapes_are_gate_escapes(self):
        # The escapes synthesis recorded are what the unit gate let through.
        runs = os.path.join(self.dir, "runs")
        d = os.path.join(runs, "runs", "repo", "run")
        os.makedirs(d)
        with open(os.path.join(d, "run-scenarios.json"), "w", encoding="utf-8") as f:
            json.dump({"escapes": [{"unit": "U2", "what": "own typecheck broke"}, "bare text"]}, f)
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": runs}):
            j = journal.build(self.session, "run", "D:/repo", self.store)
        got = [(it["who"], it["detail"]) for it in j["items"] if it["bucket"] == "gate_escape"]
        self.assertEqual(got, [("unit U2", "own typecheck broke"), ("unit ?", "bare text")])
        self.assertIn("Defects the unit gate let through", journal.markdown(j))

    def test_missing_reply(self):
        sub = os.path.join(self.dir, "s1", "subagents", "agent-aw1.jsonl")
        lines = open(sub, encoding="utf-8").read().splitlines()[:-1]
        open(sub, "w", encoding="utf-8").write("\n".join(lines) + "\n")
        j = journal.build(self.session, "run", "D:/repo", self.store)
        self.assertEqual(j["counts"].get("missing_reply"), 1)

    def test_tickets_pending_in_the_run_file_is_a_problem(self):
        """#21: a ticket script that still failed after its re-runs was only
        mentioned at the end; the run file's TICKETS pending line now reaches
        the journal and the report."""
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": self.store}):
            rf = os.path.join(journal.run_dir.run_dir("D:/repo", "run", create=True), "run.md")
            with open(rf, "w", encoding="utf-8") as fh:
                fh.write("# run\nTICKETS pending: az boards failed: TF400813. Not authorized.\n")
            j = journal.build(self.session, "run", "D:/repo", self.store)
        notes = [it["detail"] for it in j["items"] if it["who"] == "run file (tickets)"]
        self.assertEqual(notes, ["TICKETS pending: az boards failed: TF400813. Not authorized."])


class LogEvent(unittest.TestCase):
    def test_error_line_is_the_last_error(self):
        f = tempfile.NamedTemporaryFile("w", delete=False, suffix=".log", encoding="utf-8")
        f.write("RUN v2\n\x1b[31mRangeError: options.minThreads conflict\x1b[0m\n  at x\n Tests no tests\n")
        f.close()
        self.assertEqual(log_event.error_line(f.name), "RangeError: options.minThreads conflict")


class CheckTestEnv(unittest.TestCase):
    def test_a_missing_root_fails_instead_of_passing_as_none(self):
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        r = subprocess.run([bash, os.path.join(SCRIPTS, "check-test-env.sh"), "D:/no/such/root\r"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("BROKEN", r.stdout)


class HeavyShell(unittest.TestCase):
    def run_heavy(self, *cmd):
        env = dict(os.environ, BMAD_RUNS_DIR=tempfile.mkdtemp(), BMAD_HEAVY_DIR=tempfile.mkdtemp())
        # self-test.sh passes its own bash: on Windows a bare "bash" can be WSL's.
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        return subprocess.run([bash, os.path.join(SCRIPTS, "heavy.sh"), *cmd], capture_output=True, text=True, env=env)

    def test_exit_code_passes_through(self):
        self.assertEqual(self.run_heavy("exit 3").returncode, 3)

    def test_separate_words_all_run(self):
        # `heavy.sh npm ci --no-audit` once ran a bare `npm` (batch-parallelism).
        r = self.run_heavy("--weight", "1", "printf", "%s|", "a b", "c")
        self.assertEqual((r.returncode, r.stdout), (0, "a b|c|"))
        self.assertEqual(self.run_heavy("echo x | tr x y").stdout, "y\n")

    def stub_machine(self, uname, sysctl=None, vm_stat=None, proc=None):
        """heavy.sh on another OS: uname, sysctl and vm_stat stubs on PATH, and
        BMAD_HEAVY_PROC at <proc>, an empty folder (no /proc) by default."""
        stub = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, stub, True)
        tools = {"uname": f"echo {uname}"}
        if sysctl is not None:
            tools["sysctl"] = 'case "$2" in ' + " ".join(f"{k}) echo '{v}' ;;" for k, v in sysctl.items()) + " *) exit 1 ;; esac"
        if vm_stat is not None:
            tools["vm_stat"] = f"printf '{vm_stat}'"
        for name, body in tools.items():
            with open(os.path.join(stub, name), "w", newline="\n") as fh:
                fh.write(f"#!/bin/sh\n{body}\n")
            os.chmod(os.path.join(stub, name), 0o755)
        env = dict(os.environ, PATH=stub + os.pathsep + os.environ["PATH"], BMAD_HEAVY_PROC=proc or tempfile.mkdtemp(),
                   BMAD_RUNS_DIR=tempfile.mkdtemp(), BMAD_HEAVY_DIR=tempfile.mkdtemp())
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        return lambda *a: subprocess.run([bash, os.path.join(SCRIPTS, "heavy.sh"), *a], capture_output=True,
                                         text=True, env=env).stdout

    MAC = {"vm.loadavg": "{ 1000.00 1.00 1.00 }", "kern.memorystatus_vm_pressure_level": "4",
           "vm.swapusage": "total = 2048.00M  used = 1536.00M  free = 512.00M  (encrypted)"}
    VM_STAT = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\\nPages free:  1000.\\n"
               "Pages active:  9.\\nPages inactive:  500.\\nPages speculative:  100.\\n")

    def test_macos_pressure_comes_from_sysctl(self):
        # /proc/pressure does not exist on macOS, so every stall read 0 there.
        heavy = self.stub_machine("Darwin", self.MAC, self.VM_STAT)
        self.assertIn("free RAM 25 MB (floor 2048), swap 75% used, stalls (sysctl): memory 100%, cpu 100%",
                      heavy("--status"))
        self.assertTrue(heavy("--machine").startswith("MACHINE macos: cpus "), heavy("--machine"))
        self.assertIn(", pressure sysctl (memory level and load average, approximate), memory vm_stat, scopes none,",
                      heavy("--machine"))
        calm = dict(self.MAC, **{"vm.loadavg": "{ 0.50 1.00 1.00 }", "kern.memorystatus_vm_pressure_level": "1"})
        self.assertIn("stalls (sysctl): memory 0%, cpu 0%", self.stub_machine("Darwin", calm, self.VM_STAT)("--status"))

    def test_a_machine_with_no_pressure_source_says_so(self):
        out = self.stub_machine("MINGW64_NT-10.0-19045")("--machine")
        self.assertIn("MACHINE windows: cpus ", out)
        self.assertIn("pressure none (stalls are not measured: only the CPU slots and free RAM are checked), "
                      "memory none, scopes none", out)

    def test_linux_reads_psi(self):
        proc = tempfile.mkdtemp()
        os.makedirs(os.path.join(proc, "pressure"))
        for res, pct in (("memory", "33.10"), ("cpu", "7.00")):
            with open(os.path.join(proc, "pressure", res), "w") as fh:
                fh.write(f"some avg10={pct} avg60=0.00 avg300=0.00 total=1\n")
        heavy = self.stub_machine("Linux", proc=proc)
        self.assertIn("stalls (psi): memory 33%, cpu 7%", heavy("--status"))
        self.assertIn("pressure psi, memory none", heavy("--machine"))

    def test_ps_bash_runs_stdin_as_powershell_sends_it(self):
        # A here-string from PowerShell can arrive with a byte order mark and
        # \r\n line ends; quotes and $(...) reach bash unchanged.
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        cmd = "\ufeffecho \"it's $((1+2))\" | tr 3 4\r\nexit 5\r\n"
        r = subprocess.run([bash, os.path.join(SCRIPTS, "ps-bash.sh")], input=cmd.encode("utf-8"), capture_output=True)
        self.assertEqual((r.returncode, r.stdout), (5, b"it's 4\n"), r.stderr)
        r = subprocess.run([bash, os.path.join(SCRIPTS, "ps-bash.sh")], input=b" \r\n", capture_output=True)
        self.assertEqual((r.returncode, r.stderr), (2, b"ps-bash.sh: no command on stdin\n"))

    def test_vitest_minimum_not_above_maximum(self):
        out = self.run_heavy("echo $VITEST_MIN_THREADS $VITEST_MAX_THREADS $VITEST_MIN_FORKS $VITEST_MAX_FORKS").stdout
        lo_t, hi_t, lo_f, hi_f = map(int, out.split())
        self.assertLessEqual(lo_t, hi_t)
        self.assertLessEqual(lo_f, hi_f)


class VerifyLogFolder(unittest.TestCase):
    """verify.sh named its log folder only after every check ended, so a
    synthesis waiting on it saw an empty verify.log for the whole verify
    (test-cases, intake-toolchain-ux, empty-repo-default-branch)."""

    def test_log_folder_is_printed_before_the_checks_end(self):
        import threading
        root = tempfile.mkdtemp().replace("\\", "/")
        os.makedirs(os.path.join(root, ".claude"))
        # One check that runs until the test lets it end.
        with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w") as fh:
            json.dump({"base": "main", "checks": [
                {"name": "slow", "dir": ".", "cmd": "while [ ! -f go ]; do sleep 0.2; done"}]}, fh)
        subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        p = subprocess.Popen([bash, os.path.join(SCRIPTS, "verify.sh"), root],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        first = []
        reader = threading.Thread(target=lambda: first.append(p.stdout.readline()), daemon=True)
        reader.start()
        try:
            reader.join(20)
            self.assertTrue(first and first[0].startswith("logs: "), "no log folder while the check runs")
            # Asked of bash: Windows Python cannot open Git Bash's /tmp.
            folder = first[0][len("logs: "):].strip()
            self.assertEqual(subprocess.run([bash, "-c", f'[ -d "{folder}" ]']).returncode, 0, folder)
            self.assertIsNone(p.poll())
        finally:
            open(os.path.join(root, "go"), "w").close()
            try:
                out = p.communicate(timeout=30)[0]
            except subprocess.TimeoutExpired:
                p.kill()
                out = p.communicate()[0]
            shutil.rmtree(root, ignore_errors=True)
        # The end of the output is unchanged: the folder, then one rc line per check.
        self.assertTrue(out.rstrip().endswith("slow.rc:0"), out)


class BgWait(unittest.TestCase):
    # The Bash tool moves a foreground call to the background at its 120 s
    # default timeout (sonar-zero-5: 12 synthesis waits) and at about 180 s
    # with a longer one, so `bg.sh wait` must give up before 120 s and print
    # "still running" (run empty-repo-default-branch: every agent's 240 s wait was moved).
    def test_default_and_maximum_wait_end_before_the_tool_backgrounds_the_call(self):
        import re
        with open(os.path.join(SCRIPTS, "bg.sh"), encoding="utf-8") as f:
            src = f.read()
        m = re.search(r"^\s*max_wait=(\d+)\s*$", src, re.M)
        self.assertIsNotNone(m, "bg.sh wait has no max_wait")
        self.assertLessEqual(int(m.group(1)), 100)
        self.assertIn('limit=${4:-$max_wait}', src)
        self.assertIn('[ "$limit" -gt "$max_wait" ] && limit=$max_wait', src)

    def test_wait_on_a_running_job_reports_still_running(self):
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        wt = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", wt], check=True)
        gd = os.path.join(wt, ".git", "bmad")
        os.makedirs(gd, exist_ok=True)
        with open(os.path.join(gd, "job.pid"), "w") as f:
            f.write("1\n")
        r = subprocess.run([bash, os.path.join(SCRIPTS, "bg.sh"), "wait", wt.replace("\\", "/"), "job", "6"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("job: still running", r.stdout)

    def test_a_worker_waits_on_its_subagent_through_expect_and_done(self):
        # A subagent that ends its turn to wait is handed back, so a worker
        # blocks on the subagent's done file instead.
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        wt = tempfile.mkdtemp().replace("\\", "/")
        subprocess.run(["git", "init", "-q", wt], check=True)
        bg = os.path.join(SCRIPTS, "bg.sh")

        def sh(*args):
            return subprocess.run([bash, bg, *args], capture_output=True, text=True, timeout=60)

        try:
            self.assertEqual(sh("expect", wt, "review-1").returncode, 0)
            # expect leaves the pid marker that keeps wait from answering
            # "not started" once its 30 s start grace is over.
            gd = subprocess.run(["git", "-C", wt, "rev-parse", "--absolute-git-dir"], capture_output=True,
                                text=True).stdout.strip()
            self.assertTrue(os.path.exists(os.path.join(gd, "bmad", "review-1.pid")))
            r = sh("wait", wt, "review-1", "1")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("review-1: still running", r.stdout)
            self.assertEqual(sh("done", wt, "review-1").returncode, 0)
            r = sh("wait", wt, "review-1")
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "review-1: ok"), r.stderr)
            sh("expect", wt, "impl-2")
            sh("done", wt, "impl-2", "1")
            r = sh("wait", wt, "impl-2")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("impl-2: failed (rc 1)", r.stdout)
            self.assertNotIn("No such file", r.stderr)  # no log to tail for an agent
        finally:
            shutil.rmtree(wt, ignore_errors=True)


class PrepareWorktree(unittest.TestCase):
    def pinned(self, with_api, extra=(), with_apps=False, graph=False, apps_pkg="", profile=None):
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        root = tempfile.mkdtemp().replace("\\", "/")
        os.makedirs(os.path.join(root, "_bmad", "custom"))
        os.makedirs(os.path.join(root, ".claude", "skills"))
        # The commands come from what detect finds (no layout is assumed): a
        # vitest package at the root, or a workspace whose api/ member has it.
        vitest = '{"scripts": {"test": "vitest run", "typecheck": "tsc"}, "devDependencies": {"vitest": "2"}}'
        if with_api:
            os.makedirs(os.path.join(root, "api"))
            with open(os.path.join(root, "api", "package.json"), "w") as f:
                f.write(vitest)
        if with_apps:
            os.makedirs(os.path.join(root, "apps"))
            with open(os.path.join(root, "apps", "package.json"), "w") as f:
                f.write(apps_pkg or '{"scripts": {"typecheck": "tsc"}}')
            open(os.path.join(root, "apps", "bun.lock"), "w").close()
        with open(os.path.join(root, "package.json"), "w") as f:
            f.write('{"workspaces": ["api"], "scripts": {"test": "npm -w api test"}}' if with_api else vitest)
        with open(os.path.join(root, "package-lock.json"), "w") as f:
            f.write("{}")
        git = ["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(["git", "init", "-q", root], check=True)
        subprocess.run(git + ["add", "package.json", "package-lock.json"] + (["api"] if with_api else [])
                       + (["apps"] if with_apps else []), check=True)
        subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
        if profile is not None:
            with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w") as f:
                json.dump(profile, f)
        if graph:
            os.makedirs(os.path.join(root, "graphify-out", "cache"))
            for f in ("graph.json", "GRAPH_REPORT.md", os.path.join("cache", "big.bin")):
                open(os.path.join(root, "graphify-out", f), "w").close()
        r = subprocess.run([bash, os.path.join(SCRIPTS, "prepare-worktree.sh"), root, "u1", "b1",
                            "--no-install", "--base", "HEAD", *extra], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = r.stdout.strip().splitlines()[-1]
        with open(os.path.join(wt, "_bmad", "custom", "bmad-build-auto.toml"), encoding="utf-8") as f:
            return wt, f.read()

    def test_handoff_names_no_api_dir_in_a_repo_without_one(self):
        wt, toml = self.pinned(with_api=False)
        self.assertNotIn(wt + "/api", toml)
        self.assertIn("cd " + wt + " && npx vitest run", toml)

    def test_handoff_uses_api_dir_when_the_repo_has_one(self):
        wt, toml = self.pinned(with_api=True)
        self.assertIn("cd " + wt + "/api && npx vitest run", toml)

    def test_handoff_checks_apps_files_with_bun_inside_apps(self):
        # The handoff named only api/ and npx vitest, so apps units had to
        # rewrite it (sonar-zero-4 unit 2, intake-toolchain-ux u1). apps/ is a
        # bun package beside the workspace (other_packages): its own commands.
        wt, toml = self.pinned(with_api=True, with_apps=True)
        self.assertIn("cd " + wt + "/apps && bun test <files>", toml)
        self.assertIn("cd " + wt + "/apps && bun run typecheck", toml)
        self.assertIn("cd " + wt + "/api && npx vitest run", toml)  # api files keep theirs
        # The root suite never reaches apps/ (sonar-zero-5 units 6 and 7).
        # The affected run covers apps/ too: one job, the apps suite only when forced.
        self.assertIn("cd " + wt + "/apps && bun test`", toml)
        self.assertNotIn(" apps-suite", toml)
        self.assertIn("affected-tests.sh " + wt, toml)
        self.tomllib_ok(toml)
        wt, toml = self.pinned(with_api=True)
        self.assertNotIn(wt + "/apps", toml)

    def test_handoff_runs_vitest_in_a_bun_apps_that_declares_it(self):
        # ti-port: bun test is bun's own runner and ignored vitest.config
        # (no jsdom, no coverage thresholds); 5 workers worked around it.
        pkg = '{"scripts": {"test": "vitest run --coverage"}, "devDependencies": {"vitest": "^4"}}'
        wt, toml = self.pinned(with_api=True, with_apps=True, apps_pkg=pkg)
        self.assertIn("cd " + wt + "/apps && bunx vitest run <files>", toml)
        self.assertIn("cd " + wt + "/apps && bun run test`", toml)
        self.assertNotIn("bun test", toml)
        self.tomllib_ok(toml)

    def test_the_apps_suite_is_its_test_script_when_it_has_one(self):
        # hive-factory's apps "test" is "bun test"; running the script keeps
        # whatever it really is, as verify.sh does.
        pkg = '{"scripts": {"test": "bun test --coverage"}}'
        wt, toml = self.pinned(with_api=True, with_apps=True, apps_pkg=pkg)
        self.assertIn("cd " + wt + "/apps && bun run test`", toml)
        self.assertIn("cd " + wt + "/apps && bun run test <files>", toml)
        self.assertNotIn("bun test <files>", toml)

    def test_a_profile_without_other_packages_gets_no_apps_clause(self):
        # The profile already names where and how apps/ is checked.
        prof = {"base": "main", "install": [], "checks": [],
                "suite": {"dir": "apps", "cmd": "bun run test"},
                "targeted": {"dir": "apps", "test": "bunx vitest run <files>", "typecheck": "bun run typecheck"}}
        wt, toml = self.pinned(with_api=True, with_apps=True, profile=prof)
        self.assertNotIn("Files under apps/", toml)
        self.assertNotIn(" apps-suite", toml)
        self.assertIn("cd " + wt + "/apps && bunx vitest run <files>", toml)
        self.tomllib_ok(toml)

    def test_profile_commands_with_quotes_and_backslashes_stay_valid_toml(self):
        # fix-flaky-login-token: a suite command with "$(cat '...')" went into a
        # TOML basic string unescaped, and render_skill.py halted on the file.
        suite = 'GOOGLE_CREDENTIALS="$(cat \'a\\b.json\')" npm run test:all'
        prof = {"base": "main", "install": [], "checks": [],
                "suite": {"dir": "api", "cmd": suite},
                "targeted": {"dir": "api", "test": 'npx jest "<files>"', "typecheck": 'echo "\\ok"'}}
        _, toml = self.pinned(with_api=True, profile=prof)
        try:
            import tomllib
        except ImportError:
            self.skipTest("tomllib needs Python 3.11")
        doc = tomllib.loads(toml)["workflow"]
        self.assertIn(suite, " ".join(doc["persistent_facts"]))
        self.assertIn('npx jest "<files>"', doc["implementation_handoff"])
        self.assertIn('echo "\\ok"', doc["implementation_handoff"])

    def test_the_worktree_env_stays_out_of_git_status(self):
        # fix-flaky-login-token: the main checkout had no .env, so the worktree's
        # .env held only the Vitest caps; untracked, it failed check-unit's
        # clean-tree check and forced the full suite in affected-tests.sh.
        wt, _ = self.pinned(with_api=True)
        self.assertTrue(os.path.isfile(os.path.join(wt, ".env")))
        st = subprocess.run(["git", "-C", wt, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(st, "")

    def test_remove_worktree_unlinks_directory_symlinks_without_cygpath(self):
        # fix-flaky-login-token: on Linux, remove-worktree.sh called cygpath for
        # every symlinked folder (npm workspace links) and failed.
        wt, _ = self.pinned(with_api=True)
        root = os.path.dirname(os.path.dirname(os.path.dirname(wt)))
        os.makedirs(os.path.join(wt, "node_modules"))
        try:
            os.symlink(os.path.join(wt, "api"), os.path.join(wt, "node_modules", "api"), target_is_directory=True)
        except OSError:
            self.skipTest("no symlinks here")
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        r = subprocess.run([bash, os.path.join(SCRIPTS, "remove-worktree.sh"), root, "u1", "b1"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(wt))
        self.assertTrue(os.path.isfile(os.path.join(root, "api", "package.json")))  # the link's target is kept

    def test_every_subagent_gets_the_current_scripts_and_the_run_rules(self):
        # sonar-zero-5: coders used another project's or an old version's
        # heavy.sh, called TaskStop, committed with their own trailer, parsed
        # lcov by hand, and large fix rounds came back partial.
        _, toml = self.pinned(with_api=True)
        self.tomllib_ok(toml)
        import tomllib
        doc = tomllib.loads(toml)["workflow"]
        mine = SCRIPTS.replace(chr(92), "/")
        handoff = doc["implementation_handoff"]
        import re
        posix = re.sub(r"^([A-Za-z]):", lambda m: "/" + m.group(1).lower(), mine)
        for text in (handoff, " ".join(doc["persistent_facts"])):
            text = text.replace(chr(92), "/")
            self.assertTrue(mine + "/heavy.sh" in text or posix + "/heavy.sh" in text, text[-400:])
            # Windows Python cannot open /c/..., so the reader needs C:/...
            self.assertIn("python " + mine + "/lcov-gaps.py", text)
            self.assertIn("TaskStop", text)
        self.assertIn("Do not commit", handoff)
        facts = " ".join(doc["persistent_facts"])
        self.assertIn("You commit the implementation subagent's work yourself", facts)
        self.assertIn("at most about 15 findings or 3 files per round", facts)

    def test_the_code_graph_is_copied_in_and_kept_out_of_git_status(self):
        # CLAUDE.md says to query graphify-out/graph.json when it exists; an
        # untracked graph never reached the worktrees (sonar-zero-5).
        wt, _ = self.pinned(with_api=False, graph=True)
        self.assertTrue(os.path.isfile(os.path.join(wt, "graphify-out", "graph.json")))
        self.assertTrue(os.path.isfile(os.path.join(wt, "graphify-out", "GRAPH_REPORT.md")))
        self.assertFalse(os.path.exists(os.path.join(wt, "graphify-out", "cache")))
        st = subprocess.run(["git", "-C", wt, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertNotIn("graphify-out", st)

    def test_fallback_agents_launch_the_coder_as_general_purpose(self):
        # A copied install's first run: the session has not loaded the run's
        # agents, so the coder runs as general-purpose on Haiku with the
        # agent's instructions read from the skill ("batch-build did not launch").
        wt, toml = self.pinned(with_api=False, extra=("--agents", "general-purpose"))
        # The guard knows the run's general-purpose agents by this marker (#13),
        # which goes with the run's last worktree.
        root = os.path.dirname(os.path.dirname(os.path.dirname(wt)))
        marker = os.path.join(root, ".claude", "worktrees", ".bmad-fallback")
        self.assertTrue(os.path.isfile(marker))
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "remove-worktree.sh"), root, "u1", "b1"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(marker))
        self.assertNotIn("general-purposehaiku-implementer", toml)
        self.assertIn("subagent_type: general-purpose", toml)
        self.assertIn("model: haiku", toml)
        self.assertIn("agents/haiku-implementer.md and follow it as your standing instructions", toml)
        wt, toml = self.pinned(with_api=False)
        self.assertIn("subagent_type: haiku-implementer`)", toml)  # unchanged without fallback
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(wt), ".bmad-fallback")))
        # A Windows session with only PowerShell pipes the bash commands to ps-bash.sh.
        self.assertIn("as a PowerShell verbatim here-string: a line @', the command, a line '@ | bash ", toml)
        self.tomllib_ok(toml)

    def tomllib_ok(self, toml):
        try:
            import tomllib
        except ImportError:
            return
        tomllib.loads(toml)

    def test_script_paths_survive_compaction_in_the_git_dir(self):
        # ti-port: implementers lost the heavy.sh/bg.sh paths after compaction
        # and ran stale copies, which the guard refused 6 times.
        wt, toml = self.pinned(with_api=False)
        gd = subprocess.run(["git", "-C", wt, "rev-parse", "--absolute-git-dir"],
                            capture_output=True, text=True).stdout.strip()
        env = open(os.path.join(gd, "bmad", "scripts.env"), encoding="utf-8").read()
        import re
        found = dict(re.findall(r"^(\w+)='(.*)'$", env, re.M))
        self.assertEqual(set(found), {"HEAVY", "BG", "LCOV", "APP_CHECK", "SCRIPTS"})
        for k, f in (("HEAVY", "heavy.sh"), ("BG", "bg.sh"), ("LCOV", "lcov-gaps.py")):
            self.assertTrue(found[k].endswith("/" + f), found[k])
            self.assertTrue(os.path.basename(found[k]) == f)
        import tomllib
        doc = tomllib.loads(toml)["workflow"]
        lookup = f'cat "$(git -C {wt} rev-parse --absolute-git-dir)/bmad/scripts.env"'
        self.assertIn(lookup, doc["implementation_handoff"])
        self.assertIn(lookup, " ".join(doc["persistent_facts"]))
        st = subprocess.run(["git", "-C", wt, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertNotIn("scripts.env", st)
        # The agent files, both copies, say where to look.
        for d in (os.path.join(SKILL_DIR, "agents"),
                  os.path.join(os.path.dirname(os.path.dirname(SKILL_DIR)), "agents")):
            for f in ("haiku-implementer.md", "bmad-batch-worker.md", "bmad-batch-synthesis.md"):
                text = open(os.path.join(d, f), encoding="utf-8").read()
                self.assertIn("rev-parse --absolute-git-dir)/bmad/scripts.env", text, f)

    def test_review_layers_are_sized_by_risk(self):
        # 2.2: the blind hunter's finding floor gave 854 findings, 60% low and
        # 3 high. 2.3: small units get edge-case and verification-gap only, the
        # intent auditor (56% rejected, no high) only L units or CHANGED
        # interfaces, and the two cheaper layers run on Sonnet.
        _, toml = self.pinned(with_api=False)
        import tomllib
        doc = tomllib.loads(toml)["workflow"]
        layers = {l["id"]: l for l in doc["review_layers"]}
        self.assertEqual(set(layers), {"blind-hunter", "intent-alignment"})  # the other two keep their defaults
        bh, ia = layers["blind-hunter"], layers["intent-alignment"]
        for l in (bh, ia):
            self.assertTrue(l["name"] and "{diff_file}" in l["instruction"])
            self.assertIn("model: sonnet", l["instruction"])
            self.assertIn("do not spawn subagents of your own", l["instruction"])
        self.assertNotIn("floor", bh["instruction"])
        self.assertNotIn("do not stop with an empty list", bh["instruction"])
        self.assertIn("return an empty list", bh["instruction"])
        self.assertIn("Size: S", bh["when"])
        self.assertIn("fewer than 400 changed lines", bh["when"])
        for w in ("contract", "migration", "auth"):
            self.assertIn(w, bh["when"])
        self.assertIn("With no Size line, run it", bh["when"])
        self.assertIn("Size: L", ia["when"])
        self.assertIn("CHANGED", ia["when"])
        self.assertIn("{verbatim_intent}", ia["instruction"])
        facts = " ".join(doc["persistent_facts"])
        self.assertIn("This replaces step-04's rule that all review subagents run at the same model", facts)
        self.assertIn("Verification Gap Reviewer, Intent Alignment Auditor) with `model: sonnet`", facts)
        self.assertNotIn("at the session model (no", facts)
        # The size the gates read reaches the worker.
        worker = open(os.path.join(SKILL_DIR, "references", "worker.md"), encoding="utf-8").read()
        self.assertIn("Size: <size>", worker)
        self.assertIn("--db-template <template>", worker)

    def test_every_retry_stops_after_two_but_a_failing_test_is_fixed_until_it_passes(self):
        # One rule for every loop in a run: at most 2 retries, then it is a failure.
        # A failing test is the exception (fix the code until it passes), and a
        # failed unit is fixed in place, never rebuilt from scratch.
        wt, toml = self.pinned(with_api=False)
        self.assertIn("A failing test is fixed until it passes, with no round limit", toml)
        self.assertIn("Any other failure (a typecheck or check) gets at most 2 fix rounds", toml)
        read = lambda *p: open(os.path.join(*p), encoding="utf-8").read()
        skill = skill_instructions()
        for text in ("**Two retries, then stop.**", "A failing test is the exception: fix the code until it passes",
                     "**Fix it, then leave it out (Recommended)**", "fix the unit in place",
                     "fewer than 2 fix attempts", "re-run it, at most twice;", "Resume one agent at most twice",
                     "never removed and rebuilt from scratch"):
            self.assertIn(text, skill)
        for gone in ("remove-worktree.sh\" \"<root>\" \"<name>\" \"<branch>\"`, then\n  `git -C \"<root>\" branch -D",
                     "Discard this unit's commits and build it again", "**Re-dispatch"):
            self.assertNotIn(gone, skill)
        worker = read(SKILL_DIR, "references", "worker.md")
        self.assertIn("## Fixing a failed unit in place", worker)
        self.assertIn("Don't plan again and don't rebuild: keep\n  every commit and the spec.", worker)
        synth = read(SKILL_DIR, "references", "synthesis.md")
        self.assertIn("A failing test is fixed until it\npasses", synth)
        self.assertIn("A failing test is fixed until it passes, unless two rounds in a row leave", synth)
        for agents in (os.path.join(SKILL_DIR, "agents"), os.path.join(SKILL_DIR, "..", "..", "agents")):
            self.assertIn("run it again until it passes", read(agents, "haiku-implementer.md"))
            self.assertIn("Never weaken, skip or delete the test", read(agents, "haiku-implementer.md"))
            self.assertIn("A failing test is the exception", read(agents, "bmad-batch-worker.md"))
        self.assertEqual(load("plan_review_gates", "plan-review.py").GATES[0], "Fix it, then leave it out")

    def test_a_failing_test_stops_when_two_rounds_make_no_progress(self):
        # "No round limit" let a test failing for the environment or a flake
        # burn the whole unit budget (2x its estimate). Every loop that fixes a
        # failing test stops after two rounds with the same failure.
        phrase = "the same tests failing with the same error"
        wt, toml = self.pinned(with_api=False)
        self.assertIn(f"When two fix rounds in a row leave {phrase}, stop", toml)
        read = lambda *p: open(os.path.join(*p), encoding="utf-8").read()
        flat = lambda text: re.sub(r"\s+", " ", text)
        for path in [(SKILL_DIR, "SKILL.md"), (SKILL_DIR, "references", "worker.md"),
                     (SKILL_DIR, "references", "synthesis.md")]:
            self.assertIn(phrase, flat(read(*path)), path[-1])
        self.assertEqual(flat(read(SKILL_DIR, "references", "synthesis.md")).count(phrase), 2)
        for agents in (os.path.join(SKILL_DIR, "agents"), os.path.join(SKILL_DIR, "..", "..", "agents")):
            for name in ("haiku-implementer.md", "bmad-batch-worker.md"):
                self.assertIn(phrase, flat(read(agents, name)), name)

    def test_build_is_not_banned_when_the_project_requires_it(self):
        # An unconditional "Never run npm run build" made workers skip a build
        # that the intent or AGENTS.md required (healthpro-seed-fix, healthpro-cyber).
        wt, toml = self.pinned(with_api=False)
        self.assertNotIn("Never run", toml)
        self.assertIn("unless the intent, the spec's Verification or AGENTS.md requires one", toml)


class PushHook(unittest.TestCase):
    """guard.py is a regex denylist on the commands an agent types. Every
    prepared worktree also gets a git pre-push hook, in that worktree alone,
    that refuses force pushes, remote deletions and pushes to a protected
    branch whatever runs the push, and still runs the project's hooks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp().replace("\\", "/")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.remote = self.tmp + "/remote.git"
        self.root = self.tmp + "/repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.remote], check=True)
        subprocess.run(["git", "clone", "-q", self.remote, self.root], check=True, capture_output=True)
        os.makedirs(os.path.join(self.root, "_bmad", "custom"))
        self.write(self.root + "/.gitignore", "_bmad/\n.claude/\n")
        self.git(self.root, "add", ".gitignore")
        self.git(self.root, "commit", "-qm", "init")
        self.git(self.root, "push", "-q", "origin", "HEAD:main")
        self.git(self.root, "push", "-q", "origin", "HEAD:release/1")

    def write(self, path, text, mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", newline="\n") as fh:
            fh.write(text)
        if mode:
            os.chmod(path, mode)

    def git(self, where, *args, check=True):
        return subprocess.run(["git", "-C", where, "-c", "user.name=t", "-c", "user.email=t@t", *args],
                              capture_output=True, text=True, check=check)

    def prepare(self, name="u1"):
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "prepare-worktree.sh"), self.root, name, "feat/" + name,
                            "--no-install", "--base", "origin/main"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = r.stdout.strip().splitlines()[-1]
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "work")
        return wt, r.stderr

    def push(self, wt, *args):
        return self.git(wt, "push", "-q", "origin", *args, check=False)

    def test_the_run_branch_pushes_and_protected_or_forced_pushes_are_refused(self):
        wt, err = self.prepare()
        self.assertIn("push hook: ", err)
        self.assertEqual(self.push(wt, "HEAD").returncode, 0)
        for args, why in ((["HEAD:main"], "pushing to the protected branch main"),
                          (["HEAD:release/1"], "pushing to the protected branch release/1"),
                          (["--delete", "feat/u1"], "deleting refs/heads/feat/u1")):
            r = self.push(wt, *args)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn("push hook: refused: " + why, r.stderr)
        self.git(wt, "commit", "-q", "--amend", "--allow-empty", "-m", "rewritten")
        r = self.push(wt, "--force", "HEAD")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not a fast-forward of the remote (a force push)", r.stderr)

    def test_the_profile_base_is_protected(self):
        self.write(self.root + "/.claude/bmad-batch-project.json", json.dumps({"base": "contoso-stable"}))
        wt, _ = self.prepare()
        r = self.push(wt, "HEAD:contoso-stable")
        self.assertIn("refused: pushing to the protected branch contoso-stable", r.stderr)

    def test_only_the_worktree_is_hooked_and_the_projects_hooks_still_run(self):
        log = self.tmp + "/hooks.log"
        for name in ("pre-push", "commit-msg"):
            self.write(self.root + "/.git/hooks/" + name, f'#!/bin/sh\necho "{name} $(cat | wc -l)" >> "{log}"\n', 0o755)
        wt, _ = self.prepare()
        self.git(wt, "commit", "-q", "--allow-empty", "-m", "second")
        self.assertEqual(self.push(wt, "HEAD").returncode, 0)
        with open(log) as fh:
            lines = fh.read().split()
        self.assertIn("commit-msg", lines)
        self.assertEqual(lines[lines.index("pre-push") + 1], "1")  # the pushed ref, passed on
        # The main checkout keeps its own hooks folder and may push main.
        self.assertEqual(self.git(self.root, "config", "--worktree", "core.hooksPath", check=False).stdout, "")
        self.git(self.root, "commit", "-q", "--allow-empty", "-m", "on main")
        self.assertEqual(self.push(self.root, "HEAD:main").returncode, 0)

    def test_push_hook_false_in_the_profile_installs_no_hook_and_leaves_worktree_config_off(self):
        self.write(self.root + "/.claude/bmad-batch-project.json", json.dumps({"base": "main", "push_hook": False}))
        wt, err = self.prepare()
        self.assertIn("push hook: off (push_hook: false in the profile)", err)
        self.assertEqual(self.git(self.root, "config", "extensions.worktreeConfig", check=False).stdout, "")
        self.assertEqual(self.git(wt, "config", "core.hooksPath", check=False).stdout, "")
        self.assertFalse(os.path.exists(self.git(wt, "rev-parse", "--absolute-git-dir").stdout.strip() + "/bmad/hooks"))
        self.assertEqual(self.push(wt, "HEAD:main").returncode, 0)  # nothing local refuses it now

    def test_push_hook_true_in_the_profile_keeps_the_hook(self):
        self.write(self.root + "/.claude/bmad-batch-project.json", json.dumps({"base": "main", "push_hook": True}))
        wt, err = self.prepare()
        self.assertNotIn("push hook: off", err)
        self.assertEqual(self.git(self.root, "config", "--bool", "extensions.worktreeConfig").stdout.strip(), "true")
        self.assertIn("refused: pushing to the protected branch main", self.push(wt, "HEAD:main").stderr)

    def test_a_hooks_path_pointing_back_at_the_worktree_hooks_does_not_loop(self):
        wt, _ = self.prepare()
        own = self.git(wt, "config", "--worktree", "core.hooksPath").stdout.strip()
        self.git(self.root, "config", "core.hooksPath", own)
        r = subprocess.run(["git", "-C", wt, "push", "-q", "origin", "HEAD"], capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_a_hooks_path_set_after_the_install_is_followed(self):
        # husky sets core.hooksPath (relative) when npm ci runs, after the worktree exists.
        wt, _ = self.prepare()
        log = self.tmp + "/husky.log"
        self.write(wt + "/.husky/_/pre-push", f'#!/bin/sh\necho ran >> "{log}"\nexit 1\n', 0o755)
        self.git(wt, "config", "core.hooksPath", ".husky/_")
        r = self.push(wt, "HEAD")
        self.assertNotEqual(r.returncode, 0)  # the project's hook refused it
        self.assertTrue(os.path.exists(log))


class Metrics(unittest.TestCase):
    """metrics.py export leaves nothing identifying in a bundle, and import dedupes."""

    ROW = {"session": "s1", "start": "2026-10-27T01:00:00Z", "usd": 12.5, "min_wall": 90, "workers": 3,
           "project": "ClientSecretProject", "slug": "client-feature-x",
           "mode": "Mode: waves (≈460 min). Order: 1,6 → {2,3}.",
           "hardware": {"host": "XT-0032-SECRET-HOST", "os": "Windows", "cpus": 12, "ram_gb": 32},
           "worker_spans": [{"wt": "client-feature-x-1", "unit": 1, "min": 20}],
           "unit_minutes": [{"id": 1, "size": "M", "min": 20}],
           "skill_issues": ["prepare failed in D:\\Clients\\Secret\\repo\\api",
                            "merged acme/feat-client-x into clientsecretproject main"],
           "journal": {"counts": {"tool_error": 2},
                       "outcome": {"pr": "https://dev.azure.com/acme/Clients/_git/x/pullrequest/7",
                                   "merged": "Client billing export (b1a00db4); Client audit log (2f1969fb)"},
                       "items": [{"bucket": "tool_error", "who": "worker u1", "count": 1,
                                  "detail": "cat /home/someone/secret/file.ts failed"}]}}
    EVENT = {"end": "2026-10-27T02:00:00+00:00", "tool": "bg:suite", "rc": 1, "sec": 300,
             "cwd": "D:/Clients/Secret/repo", "cmd": "cd D:/Clients/Secret/repo && npm test",
             "error": "npm error in D:/Clients/Secret/repo"}

    def setUp(self):
        self.store = tempfile.mkdtemp()
        self.old = os.environ.get("BMAD_RUNS_DIR")
        os.environ["BMAD_RUNS_DIR"] = self.store
        for name, row in (("runs.jsonl", self.ROW), ("events.jsonl", self.EVENT)):
            with open(os.path.join(self.store, name), "w", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
        self.m = load("metrics", "metrics.py")

    def tearDown(self):
        if self.old is None:
            os.environ.pop("BMAD_RUNS_DIR", None)
        else:
            os.environ["BMAD_RUNS_DIR"] = self.old
        shutil.rmtree(self.store, ignore_errors=True)

    def test_export_drops_identifying_data(self):
        for text in (False, True):
            b = self.m.bundle(text=text)
            dump = json.dumps(b)
            for secret in ("SECRET-HOST", "ClientSecretProject", "client-feature-x", "Clients", "/home/someone",
                           "npm test", "acme", "billing", "b1a00db4"):
                self.assertNotIn(secret.lower(), dump.lower(), f"{secret} leaked (include_text={text})")
            self.assertEqual(b["schema"], self.m.SCHEMA)
            run = b["runs"][0]
            self.assertEqual((run["usd"], run["mode"], run["hardware"]["cpus"]), (12.5, "waves", 12))
            self.assertTrue(run["pr_opened"])
            self.assertEqual(b["events"][0]["kind"], "test")
            self.assertEqual(run["installation_id"], b["installation_id"])
        self.assertIn("<path>", b["runs"][0]["skill_issues"][0])
        self.assertEqual(self.m.installation_id(), b["installation_id"])  # stable across calls

    def test_import_merges_and_dedupes(self):
        other = self.m.bundle()
        other["installation_id"] = "other"
        for r in other["runs"] + other["events"]:
            r["installation_id"] = "other"
        path = os.path.join(self.store, "other.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(other, fh)
        for _ in range(2):
            self.m.import_bundles([path])
        runs = self.m.read_jsonl(os.path.join(self.store, "metrics", "runs.jsonl"))
        events = self.m.read_jsonl(os.path.join(self.store, "metrics", "events.jsonl"))
        self.assertEqual(len(runs), 2)  # one per installation, not doubled
        self.assertEqual(len(events), 2)
        own = [r for r in runs if r["installation_id"] != "other"][0]
        self.assertEqual(own["project"], "ClientSecretProject")  # own rows keep their names

    def test_two_runs_of_one_session_stay_two_rows(self):
        # The old dataset row merged the session's runs; the new rows replace it.
        inst = self.m.installation_id()
        self.m.write_jsonl(os.path.join(self.store, "metrics", "runs.jsonl"),
                           [{"installation_id": inst, "session": "s1", "slug": "merged", "start": "a"}])
        second = dict(self.ROW, slug="client-feature-y", start="2026-10-27T05:00:00Z", min_ask=4, min_typed=2,
                      questions=3)
        with open(os.path.join(self.store, "runs.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(second) + "\n")
        self.m.import_bundles([])
        runs = self.m.read_jsonl(os.path.join(self.store, "metrics", "runs.jsonl"))
        self.assertEqual(sorted(r["slug"] for r in runs), ["client-feature-x", "client-feature-y"])
        self.assertEqual([(r["min_ask"], r["min_typed"], r["questions"]) for r in runs if r["slug"].endswith("y")],
                         [(4, 2, 3)])
        # Exported, the two slugs stay apart but hashed.
        slugs = [r["slug"] for r in self.m.bundle()["runs"]]
        self.assertEqual(len(set(slugs)), 2)
        self.assertTrue(all(s.startswith("r-") for s in slugs))


class RunsPerSession(unittest.TestCase):
    """One session can hold several runs. Rows were keyed by session alone and
    the main span ran from the first invocation to the last synthesis result,
    so a second run overwrote the first (ti-ux-perf-orgs, qa-postgres-b2s
    lost) or merged with it (24847c3e held four runs in one row)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.session = os.path.join(self.dir, "s1.jsonl")
        subs = os.path.join(self.dir, "s1", "subagents")
        os.makedirs(subs)
        runs = "D:/store/runs/proj"
        perm = result(10, "ok", "2026-10-26T12:15:00Z", error=False)
        perm["permissionDecision"] = {"decision": "accept", "source": "user_temporary"}
        write_jsonl(self.session, [
            {"type": "user", "timestamp": "2026-10-26T10:00:00Z",
             "message": {"content": "<command-name>/bmad-batch-build</command-name>"}},
            call(1, "Bash", {"command": 'python "D:/s/scripts/run_dir.py" alpha --root D:/repo'}, "2026-10-26T10:01:00Z"),
            call(2, "Write", {"file_path": f"{runs}/alpha/alpha.md", "content": "x"}, "2026-10-26T10:02:00Z"),
            call(3, "AskUserQuestion", {"questions": [{"question": "a"}, {"question": "b"}]}, "2026-10-26T10:03:00Z"),
            result(3, "answered", "2026-10-26T10:13:00Z", error=False),
            call(4, "Agent", {"description": "Unit 1 worker", "prompt": "Project root: D:/repo/.claude/worktrees/alpha-1"},
                 "2026-10-26T10:14:00Z"),
            result(4, "Async agent launched", "2026-10-26T10:14:00Z", error=False),
            {"type": "user", "timestamp": "2026-10-26T10:20:00Z", "message": {"content": "go on"}},
            call(5, "Agent", {"description": "Final synthesis", "prompt": "merge alpha"}, "2026-10-26T11:00:00Z"),
            result(5, "RESULT: pr", "2026-10-26T11:30:00Z", error=False),
            # A second batch, asked for in plain words: no new invocation.
            {"type": "user", "timestamp": "2026-10-26T11:50:00Z", "message": {"content": "now the next batch"}},
            call(6, "Bash", {"command": 'python "D:/s/scripts/run_dir.py" beta --root D:/repo'}, "2026-10-26T12:00:00Z"),
            call(7, "Write", {"file_path": f"{runs}/beta/beta.md", "content": "x"}, "2026-10-26T12:01:00Z"),
            call(8, "Agent", {"description": "Unit 1 worker", "prompt": "Project root: D:/repo/.claude/worktrees/beta-1"},
                 "2026-10-26T12:02:00Z"),
            result(8, "Async agent launched", "2026-10-26T12:02:00Z", error=False),
            call(10, "Bash", {"command": "rm x"}, "2026-10-26T12:10:00Z"),
            perm,
            call(9, "Agent", {"description": "beta synthesis", "prompt": "merge"}, "2026-10-26T12:30:00Z"),
            result(9, "RESULT: pr", "2026-10-26T13:00:00Z", error=False),
        ])

        def agent(name, meta, start, end, first="x"):
            write_jsonl(os.path.join(subs, name + ".jsonl"), [
                {"type": "user", "timestamp": start, "message": {"content": first}},
                {"type": "user", "timestamp": end, "message": {"content": "done"}}])
            json.dump(meta, open(os.path.join(subs, name + ".meta.json"), "w"))

        agent("agent-wa", {"agentType": "bmad-batch-worker", "toolUseId": "t4"},
              "2026-10-26T10:14:00Z", "2026-10-26T10:50:00Z")
        agent("agent-sa", {"agentType": "bmad-batch-synthesis", "toolUseId": "t5"},
              "2026-10-26T11:00:00Z", "2026-10-26T11:40:00Z")
        agent("agent-wb", {"agentType": "bmad-batch-worker", "toolUseId": "t8"},
              "2026-10-26T12:02:00Z", "2026-10-26T12:25:00Z")
        with open(os.path.join(subs, "agent-wb.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps(call(50, "Agent", {"description": "implement", "prompt": "x"},
                                     "2026-10-26T12:05:00Z")) + "\n")
        agent("agent-hb", {"agentType": "haiku-implementer", "toolUseId": "t50"},
              "2026-10-26T12:05:00Z", "2026-10-26T12:20:00Z")
        agent("agent-sb", {"agentType": "bmad-batch-synthesis", "toolUseId": "t9"},
              "2026-10-26T12:30:00Z", "2026-10-26T13:00:00Z")
        self.cost = load("cost_report_runs", "cost-report.py")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def row(self, slug):
        with contextlib.redirect_stdout(io.StringIO()):
            return self.cost.report([self.session], slug)[0]

    def test_each_run_gets_its_own_span_and_agents(self):
        runs = self.cost.runs_in(self.cost.load(self.session))
        self.assertEqual([r["slug"] for r in runs], ["alpha", "beta"])
        self.assertEqual(runs[0]["start"], 0)  # the invocation, not the run file
        a, b = self.row("alpha"), self.row("beta")
        # alpha: 10:00 to its synthesis agent's end at 11:40.
        self.assertEqual((a["min_wall"], a["workers"], a["min_synthesis"]), (100, 1, 40))
        # beta starts at its run file (12:00) and ends at its own synthesis result.
        self.assertEqual((b["min_wall"], b["workers"], b["min_synthesis"]), (60, 1, 30))
        self.assertEqual(b["start"], "2026-10-26T12:00:00Z")
        # The coder its worker launched goes with beta, not alpha.
        self.assertIn("haiku", b["usd_by_role"])
        self.assertNotIn("haiku", a["usd_by_role"])
        self.assertEqual(a["session_runs"], ["alpha", "beta"])
        # Without a slug, the whole session as before.
        self.assertEqual(self.row(None)["workers"], 2)

    def test_user_wait_splits_into_questions_and_typed(self):
        a, b = self.row("alpha"), self.row("beta")
        self.assertEqual((a["min_ask"], a["min_typed"], a["questions"], a["min_user_wait"]), (10, 6, 2, 16))
        # A permission prompt the user answered counts as asking.
        self.assertEqual((b["min_ask"], b["min_typed"], b["questions"]), (5, 0, 0))

    def test_rows_are_kept_per_run(self):
        store = os.path.join(self.dir, "store")
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            for slug in ("alpha", "beta", "alpha"):
                self.cost.save_row({"session": "s1", "slug": slug, "start": "x", "usd": 1})
            # A row from before slugs were keyed stays as it is.
            self.cost.save_row({"session": "s0", "start": "w"})
            rows = self.cost.load_rows()
        self.assertEqual(sorted((r["session"], r.get("slug")) for r in rows),
                         [("s0", None), ("s1", "alpha"), ("s1", "beta")])
        # An old row, written before session_runs, is recorded again once by
        # --collect, but not by the quick sweep after --record.
        self.assertFalse(self.cost.is_current([{"slug": "alpha", "session_mtime": 10}], 5))
        self.assertTrue(self.cost.is_current([{"slug": "alpha", "session_mtime": 10}], 5, migrate=False))
        new = [{"slug": "alpha", "session_mtime": 10, "session_runs": ["alpha", "beta"]},
               {"slug": "beta", "session_mtime": 4, "session_runs": ["alpha", "beta"]}]
        self.assertTrue(self.cost.is_current(new, 5))
        self.assertFalse(self.cost.is_current(new[:1], 5))  # beta has no row yet

    def test_each_run_gets_its_own_journal(self):
        store = os.path.join(self.dir, "store")
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            for slug, other in (("beta", "alpha"), ("alpha", "beta")):
                row = self.row(slug)
                self.cost.add_journal(row, self.session, slug, None)
                j = self.cost.journal.build(self.session, slug, None, store,
                                            *self.cost.RUN_PARTS[(self.session, slug)])
                stamps = [t["start"] for t in j["timeline"]]
                self.assertTrue(os.path.exists(os.path.join(store, "journals", f"s1-{slug}.md")))
                # Only this run's agents: beta's from 12:00, alpha's before.
                self.assertEqual(len(stamps), 2, stamps)  # its worker and its synthesis
                for s in stamps + [j["start"].replace("T", " ")]:
                    self.assertEqual(s >= "2026-10-26 12", slug == "beta", (slug, s))

    def test_collect_finds_every_run(self):
        invoked, slugs, _, _ = self.cost.session_info(self.session)
        self.assertTrue(invoked)
        self.assertEqual(slugs, ["alpha", "beta"])


class Setup(unittest.TestCase):
    """setup.sh resolves a project without asking: ignore rule, base branch,
    tickets and PR mode from the remote, agents copied (BMAD already present
    here, so nothing is downloaded)."""

    def test_setup_on_a_github_project(self):
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        root = tempfile.mkdtemp().replace("\\", "/")
        os.makedirs(os.path.join(root, "_bmad", "scripts"))
        open(os.path.join(root, "_bmad", "scripts", "render_skill.py"), "w").close()
        os.makedirs(os.path.join(root, ".claude", "skills", "bmad-build-auto"))
        open(os.path.join(root, ".claude", "skills", "bmad-build-auto", "SKILL.md"), "w").close()
        subprocess.run(["git", "init", "-q", "-b", "trunk", root], check=True)
        subprocess.run(["git", "-C", root, "remote", "add", "origin", "https://github.com/acme/app.git"], check=True)
        subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "init"], check=True)
        # A stub gh, so the result doesn't depend on this machine's gh sign-in.
        stub = tempfile.mkdtemp()
        gh = os.path.join(stub, "gh")

        def with_gh(code):
            with open(gh, "w", newline="\n") as f:
                f.write(f"#!/bin/sh\nexit {code}\n")
            os.chmod(gh, 0o755)
            return dict(os.environ, PATH=stub + os.pathsep + os.environ["PATH"])

        r = subprocess.run([bash, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True, text=True,
                           env=with_gh(1))
        out = r.stdout
        self.assertEqual(r.returncode, 0, out + r.stderr)
        self.assertIn("SETUP ok", out)
        self.assertRegex(out, r"PYTHON python")
        self.assertRegex(out, r"UV (ok|installed)")
        # The plugin ships the agents itself; a copied install gets them in the project.
        plugin = os.path.exists(os.path.join(SKILL_DIR, "..", "..", ".claude-plugin", "plugin.json"))
        # A copied install's run states fallback mode's reduced limits (#13).
        self.assertIn("AGENTS plugin" if plugin else "general-purpose agents, with no turn limit, no 1-hour cache and "
                                                     "no tool limits", out)
        self.assertEqual(os.path.exists(os.path.join(root, ".claude", "agents", "bmad-batch-worker.md")), not plugin)
        self.assertIn("GUARD ok" if plugin else "GUARD off", out)
        self.assertIn("IGNORE added", out)
        self.assertRegex(out, r"(?m)^MACHINE \S+: cpus \d+, pressure \S+")
        self.assertIn("BASE trunk", out)
        self.assertIn("REMOTE github", out)
        self.assertIn("TICKETS off (GitHub remote, but the gh CLI is missing or not signed in", out)
        r = subprocess.run([bash, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True, text=True,
                           env=with_gh(0))
        self.assertIn("IGNORE ok", r.stdout)  # the rule is added once
        self.assertIn("AGENTS plugin" if plugin else "AGENTS project", r.stdout)
        self.assertIn("TICKETS gh", r.stdout)  # gh signed in: GitHub issues
        self.assertIn("PR gh", r.stdout)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(stub, ignore_errors=True)

    def test_fork_mode_warning(self):
        # Fork mode starts every subagent in the background, so a worker that
        # ends its turn to wait is handed back (sonar-zero-5: 14 resumes).
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        root = tempfile.mkdtemp().replace("\\", "/")
        os.makedirs(os.path.join(root, "_bmad", "scripts"))
        open(os.path.join(root, "_bmad", "scripts", "render_skill.py"), "w").close()
        os.makedirs(os.path.join(root, ".claude", "skills", "bmad-build-auto"))
        open(os.path.join(root, ".claude", "skills", "bmad-build-auto", "SKILL.md"), "w").close()
        subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
        try:
            for value, want in ((None, "FORK on (CLAUDE_CODE_FORK_SUBAGENT is unset)"),
                                ("1", "FORK on (CLAUDE_CODE_FORK_SUBAGENT is 1)"), ("0", "FORK off")):
                env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_FORK_SUBAGENT"}
                if value is not None:
                    env["CLAUDE_CODE_FORK_SUBAGENT"] = value
                r = subprocess.run([bash, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True,
                                   text=True, env=env)
                self.assertIn(want, r.stdout, r.stdout + r.stderr)
                self.assertIn("SETUP ok", r.stdout)  # a warning, never a block
                fork = [ln for ln in r.stdout.splitlines() if ln.startswith("FORK")][0]
                if value != "0":
                    self.assertIn('"CLAUDE_CODE_FORK_SUBAGENT": "0"', fork)
                # bg.sh runs on background Bash calls, which this setting turns off.
                self.assertNotIn("DISABLE_BACKGROUND_TASKS", fork)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_lapsed_az_sign_in_turns_ado_tickets_off(self):
        # `az account show` passes on a cached profile after the sign-in lapsed;
        # only a token request shows it, so a stub az answers that one per test.
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        root = tempfile.mkdtemp().replace("\\", "/")
        os.makedirs(os.path.join(root, "_bmad", "scripts"))
        open(os.path.join(root, "_bmad", "scripts", "render_skill.py"), "w").close()
        os.makedirs(os.path.join(root, ".claude", "skills", "bmad-build-auto"))
        open(os.path.join(root, ".claude", "skills", "bmad-build-auto", "SKILL.md"), "w").close()
        subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
        subprocess.run(["git", "-C", root, "remote", "add", "origin",
                        "https://dev.azure.com/acme/proj/_git/app"], check=True)
        subprocess.run(["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "init"], check=True)
        stub = tempfile.mkdtemp()
        az = os.path.join(stub, "az")

        def with_az(token_code):
            with open(az, "w", newline="\n") as f:
                f.write('#!/bin/sh\ncase "$*" in *get-access-token*) exit %d ;; esac\nexit 0\n' % token_code)
            os.chmod(az, 0o755)
            return dict(os.environ, PATH=stub + os.pathsep + os.environ["PATH"])

        r = subprocess.run([bash, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True, text=True,
                           env=with_az(1))
        self.assertIn("REMOTE ado", r.stdout, r.stdout + r.stderr)
        self.assertIn("TICKETS off (Azure DevOps remote", r.stdout)
        self.assertIn("PR none", r.stdout)
        r = subprocess.run([bash, os.path.join(SCRIPTS, "setup.sh"), root], capture_output=True, text=True,
                           env=with_az(0))
        self.assertIn("TICKETS ado", r.stdout, r.stdout + r.stderr)
        self.assertIn("PR az", r.stdout)
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(stub, ignore_errors=True)

    def test_ado_remote_parsing(self):
        tickets = load("ado_tickets", "ado_tickets.py")
        root = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", root], check=True)
        cases = {
            "https://org1@dev.azure.com/org1/My%20Project/_git/repo": ("https://dev.azure.com/org1", "My Project"),
            "git@ssh.dev.azure.com:v3/org2/Proj/repo": ("https://dev.azure.com/org2", "Proj"),
            "https://org3.visualstudio.com/DefaultCollection/P3/_git/r": ("https://org3.visualstudio.com", "P3"),
            "https://github.com/acme/app.git": (None, None),
        }
        old = os.getcwd()
        try:
            os.chdir(root)
            for url, want in cases.items():
                subprocess.run(["git", "remote", "remove", "origin"], capture_output=True)
                subprocess.run(["git", "remote", "add", "origin", url], check=True)
                self.assertEqual(tickets.ado_remote(), want, url)
        finally:
            os.chdir(old)
            shutil.rmtree(root, ignore_errors=True)

    def test_gh_remote_parsing(self):
        tickets = load("gh_tickets", "gh_tickets.py")
        root = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", root], check=True)
        cases = {
            "https://github.com/acme/app.git": "acme/app",
            "https://tok@github.com/acme/my.app": "acme/my.app",
            "git@github.com:acme/app.git": "acme/app",
            "ssh://git@github.com/acme/app.git": "acme/app",
            "https://dev.azure.com/org1/P/_git/repo": None,
        }
        old = os.getcwd()
        try:
            os.chdir(root)
            for url, want in cases.items():
                subprocess.run(["git", "remote", "remove", "origin"], capture_output=True)
                subprocess.run(["git", "remote", "add", "origin", url], check=True)
                self.assertEqual(tickets.gh_remote(), want, url)
        finally:
            os.chdir(old)
            shutil.rmtree(root, ignore_errors=True)

    def test_gh_work_items_line(self):
        """The link step replaces the PR's Work items: line, or adds one above
        the footer, so a re-run never adds a second line."""
        tickets = load("gh_tickets", "gh_tickets.py")
        line = "Work items: Closes #1, Closes #2"
        body = "## What changed\n- a\n\nWork items: #1 #2\n\n🤖 Generated with [Claude Code](x)"
        self.assertEqual(tickets.with_work_items(body, line),
                         "## What changed\n- a\n\n" + line + "\n\n🤖 Generated with [Claude Code](x)")
        self.assertEqual(tickets.with_work_items("## What changed\n\n🤖 Generated with x", line),
                         "## What changed\n\n" + line + "\n\n🤖 Generated with x")
        self.assertEqual(tickets.with_work_items("Summary\n", line), "Summary\n\n" + line + "\n")
        self.assertEqual(tickets.with_work_items("a\r\nWork items: #1\r\nb", line), "a\r\n" + line + "\r\nb")

    def fake_gh(self, tickets, replies):
        """Replace gh_tickets.gh with a fake that records each call and answers
        from `replies`, a function of the call's arguments."""
        calls = []

        def gh(*args, stdin=None):
            calls.append((args, stdin))
            return replies(args, stdin)
        tickets.gh = gh
        tickets.REPO = "acme/app"
        return calls

    def write_plan(self, plan):
        fd, path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(plan, f)
        self.addCleanup(os.remove, path)
        return path

    def test_gh_tickets_create(self):
        """New issues are created and attached as sub-issues by database id;
        existing ones are reused untouched; a failed attach keeps the number."""
        tickets = load("gh_tickets", "gh_tickets.py")
        ids = iter([(10, 1010), (11, 1011), (12, 1012), (13, 1013)])

        def replies(args, stdin):
            if args[:2] == ("api", "user"):
                return "me"
            if args[-2:] == ("--input", "-") and args[3].endswith("/issues"):
                number, db_id = next(ids)
                return json.dumps({"number": number, "id": db_id})
            if args[3:4] == ("repos/acme/app/issues/10/sub_issues",) and json.loads(stdin)["sub_issue_id"] == 1013:
                raise RuntimeError("gh api -X failed: sub-issues disabled")
            return ""
        calls = self.fake_gh(tickets, replies)
        path = self.write_plan({
            "stories": [{"key": "s1", "id": None, "title": "S", "description": "story"},
                        {"key": "s2", "id": 5, "title": "Old", "description": "x"}],
            "tasks": [{"unit": 1, "story": "s1", "id": None, "title": "T1", "description": "one"},
                      {"unit": 2, "story": "s2", "id": None, "title": "T2", "description": "two"},
                      {"unit": 3, "story": "s1", "id": None, "title": "T3", "description": "three"},
                      {"unit": 4, "story": "s2", "id": 7, "title": "T4", "description": "four"}],
        })
        with self.assertRaises(SystemExit) as exit_:
            tickets.main(path)
        self.assertEqual(exit_.exception.code, 1)  # unit 3's attach failed
        with open(path, encoding="utf-8") as f:
            plan = json.load(f)
        self.assertEqual([s["id"] for s in plan["stories"]], [10, 5])
        self.assertEqual([t["id"] for t in plan["tasks"]], [11, 12, 13, 7])  # 13 kept although its attach failed
        creates = [json.loads(s) for a, s in calls if a[-2:] == ("--input", "-") and a[3].endswith("/issues")]
        self.assertEqual(len(creates), 4)  # the story and units 1 to 3; reused items make no call
        self.assertTrue(creates[1]["body"].endswith("Part of #10"))
        self.assertTrue(creates[2]["body"].endswith("Part of #5"))
        self.assertEqual(creates[0]["assignees"], ["me"])
        self.assertEqual(creates[0]["labels"], ["bmad-parallel-build"])
        attach = [(a[3], json.loads(s)) for a, s in calls if a[3:4] and a[3].endswith("/sub_issues")]
        self.assertEqual(attach, [("repos/acme/app/issues/10/sub_issues", {"sub_issue_id": 1011}),
                                  ("repos/acme/app/issues/5/sub_issues", {"sub_issue_id": 1012}),
                                  ("repos/acme/app/issues/10/sub_issues", {"sub_issue_id": 1013})])

    def link_case(self, merged, base="main", closing=None, open_subs="4\n5"):
        """Runs link() on a two-unit plan; returns (stdout, the body written, the calls, exit code).
        `open_subs` is what the story's open sub-issues query prints, or an
        exception it raises."""
        tickets = load("gh_tickets", "gh_tickets.py")
        written = []

        def replies(args, stdin):
            if any(a.endswith("/issues/3/sub_issues") for a in args):
                if isinstance(open_subs, Exception):
                    raise open_subs
                return open_subs
            if args[:2] == ("pr", "view") and "body,baseRefName" in args:
                return json.dumps({"body": "Summary\n\n🤖 Generated with x", "baseRefName": base})
            if args[:2] == ("pr", "edit"):
                with open(args[args.index("--body-file") + 1], encoding="utf-8", newline="") as f:
                    written.append(f.read())
            if args[:2] == ("repo", "view"):
                return "main"
            if "closingIssuesReferences" in args:
                return "\n".join(closing or [])
            return ""
        calls = self.fake_gh(tickets, replies)
        path = self.write_plan({
            "stories": [{"key": "s1", "id": 3, "title": "S", "description": ""}],
            "tasks": [{"unit": 1, "story": "s1", "id": 4, "title": "A", "description": ""},
                      {"unit": 2, "story": "s1", "id": 5, "title": "B", "description": ""}],
        })
        out, code = io.StringIO(), 0
        with contextlib.redirect_stdout(out):
            try:
                tickets.link(path, "9", set(merged))
            except SystemExit as exc:
                code = exc.code
        return out.getvalue(), written[0], calls, code

    def test_gh_link_all_merged(self):
        out, body, _, code = self.link_case(["1", "2"], closing=["3", "4", "5"])
        self.assertEqual(code, 0)
        self.assertIn("Work items: Closes #3, Closes #4, Closes #5\n\n🤖", body)
        self.assertIn("close-on-complete: on", out)

    def test_gh_link_unit_left_out(self):
        out, body, calls, _ = self.link_case(["1"])
        self.assertIn("Work items: Refs #3, Refs #4\n", body)  # #5 did not merge
        self.assertIn("close-on-complete: off (a unit was left out)", out)
        self.assertFalse(any("closingIssuesReferences" in a for a, _ in calls))

    def test_gh_link_not_default_branch(self):
        out, _, calls, code = self.link_case(["1", "2"], base="develop")
        self.assertEqual(code, 0)
        self.assertIn("close-on-complete: off (the PR targets develop", out)
        self.assertFalse(any("closingIssuesReferences" in a for a, _ in calls))

    def test_gh_story_with_other_open_sub_issues_is_not_closed(self):
        # db-pool-error-handler: a reused story with open tasks outside the run
        # was closed by the run's PR (the ADO side; GitHub had the same bug).
        out, body, _, code = self.link_case(["1", "2"], closing=["4", "5"], open_subs="4\n5\n7")
        self.assertEqual(code, 0)
        self.assertIn("Work items: Refs #3, Closes #4, Closes #5\n", body)
        self.assertIn("story #3 not closed: open sub-issues outside this PR (#7)", out)
        # The query failing never risks closing the story.
        out, body, _, code = self.link_case(["1", "2"], closing=["4", "5"],
                                            open_subs=RuntimeError("gh api failed"))
        self.assertEqual(code, 0)
        self.assertIn("Work items: Refs #3, Closes #4, Closes #5\n", body)
        self.assertIn("story #3 not closed", out)
        # Only the run's own sub-issues open: the story closes with them.
        _, body, calls, _ = self.link_case(["1", "2"], closing=["3", "4", "5"])
        self.assertIn("Work items: Closes #3, Closes #4, Closes #5\n", body)
        self.assertTrue(any("repos/acme/app/issues/3/sub_issues" in a for a, _ in calls))

    def test_gh_link_missing_reference(self):
        _, _, _, code = self.link_case(["1", "2"], closing=["3", "4"])
        self.assertEqual(code, "not linked: 5")

    def test_gh_link_only_replaces_the_not_linked_line(self):
        """#21: a PR opened while the ticket script failed. --link-only creates
        the missing issue and puts the Work items: line where synthesis wrote
        "Tickets: not linked", without a second line."""
        tickets = load("gh_tickets", "gh_tickets.py")
        written = []
        body = "Summary\r\nTickets: not linked (gh api failed: 502)\r\nWork items: Refs #3\r\nEnd"

        def replies(args, stdin):
            if args[:2] == ("api", "user"):
                return "me"
            if args[-2:] == ("--input", "-") and args[3].endswith("/issues"):
                return json.dumps({"number": 5, "id": 1005})
            if args[:2] == ("pr", "view") and "body,baseRefName" in args:
                return json.dumps({"body": body, "baseRefName": "develop"})
            if args[:2] == ("pr", "edit"):
                with open(args[args.index("--body-file") + 1], encoding="utf-8", newline="") as f:
                    written.append(f.read())
            if args[:2] == ("repo", "view"):
                return "main"
            return ""
        calls = self.fake_gh(tickets, replies)
        path = self.write_plan({
            "stories": [{"key": "s1", "id": 3, "title": "S", "description": ""}],
            "tasks": [{"unit": 1, "story": "s1", "id": 4, "title": "A", "description": ""},
                      {"unit": 2, "story": "s1", "id": None, "title": "B", "description": "b"}]})
        with contextlib.redirect_stdout(io.StringIO()):
            tickets.link_only(path, "9", {"1", "2"})
        with open(path, encoding="utf-8") as f:
            self.assertEqual([t["id"] for t in json.load(f)["tasks"]], [4, 5])
        self.assertEqual(written, ["Summary\r\nWork items: Closes #3, Closes #4, Closes #5\r\nEnd"])
        self.assertEqual(sum(1 for a, _ in calls if a[-2:] == ("--input", "-") and a[3].endswith("/issues")), 1)

    def test_gh_link_only_links_what_exists_and_fails_while_one_is_missing(self):
        tickets = load("gh_tickets", "gh_tickets.py")
        written = []

        def replies(args, stdin):
            if args[:2] == ("api", "user"):
                return "me"
            if args[-2:] == ("--input", "-") and args[3].endswith("/issues"):
                raise RuntimeError("gh api -X failed: 502")
            if args[:2] == ("pr", "view") and "body,baseRefName" in args:
                return json.dumps({"body": "Summary\nTickets: not linked (502)\n", "baseRefName": "main"})
            if args[:2] == ("pr", "edit"):
                with open(args[args.index("--body-file") + 1], encoding="utf-8", newline="") as f:
                    written.append(f.read())
            return ""
        self.fake_gh(tickets, replies)
        path = self.write_plan({
            "stories": [{"key": "s1", "id": 3, "title": "S", "description": ""}],
            "tasks": [{"unit": 1, "story": "s1", "id": 4, "title": "A", "description": ""},
                      {"unit": 2, "story": "s1", "id": None, "title": "B", "description": "b"}]})
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as exit_:
                tickets.link_only(path, "9", {"1", "2"})
        self.assertIn("still missing", str(exit_.exception.code))
        # Unit 2 has no issue, so not every task is in the PR: Refs, not Closes.
        self.assertEqual(written, ["Summary\nWork items: Refs #3, Refs #4\n"])

    def test_gh_link_leaves_an_unchanged_body_alone(self):
        tickets = load("gh_tickets", "gh_tickets.py")
        calls = self.fake_gh(tickets, lambda args, stdin: json.dumps(
            {"body": "x\nWork items: Refs #3, Refs #4\n", "baseRefName": "main"}) if args[:2] == ("pr", "view") else "")
        path = self.write_plan(self.PLAN2)
        with contextlib.redirect_stdout(io.StringIO()):
            tickets.link(path, "9", {"1"})
        self.assertFalse(any(a[:2] == ("pr", "edit") for a, _ in calls))

    PLAN2 = {"stories": [{"key": "s1", "id": 3, "title": "S", "description": ""}],
             "tasks": [{"unit": 1, "story": "s1", "id": 4, "title": "A", "description": ""},
                       {"unit": 2, "story": "s1", "id": 5, "title": "B", "description": ""}]}

    def test_ado_link_only_adds_only_what_the_pr_lacks(self):
        ado = load("ado_tickets", "ado_tickets.py")
        calls, linked, described = [], {"4"}, []

        def az(*args):
            calls.append(args)
            if args[:3] == ("account", "show", "--query"):
                return "me@contoso.com"
            if args[:3] == ("boards", "work-item", "create"):
                return "5"
            if args[:4] == ("repos", "pr", "work-item", "list"):
                return "\n".join(sorted(linked))
            if args[:4] == ("repos", "pr", "work-item", "add"):
                linked.update(args[args.index("--work-items") + 1:args.index("-o")])
            if args[:3] == ("repos", "pr", "show"):
                return json.dumps(described[-1] if described else "Summary\r\nTickets: not linked (az: TF401019)\r\nEnd")
            if args[:3] == ("repos", "pr", "update") and "--description" in args:
                with open(args[args.index("--description") + 1][1:], encoding="utf-8", newline="") as f:
                    described.append(f.read())
            if args[:3] == ("boards", "query", "--wiql"):
                return "4\n5"
            return ""
        ado.az = az
        path = self.write_plan(json.loads(json.dumps(self.PLAN2)))
        with open(path, "r+", encoding="utf-8") as f:
            plan = json.load(f)
            plan["tasks"][1]["id"] = None
            f.seek(0), f.truncate(), json.dump(plan, f)
        with contextlib.redirect_stdout(io.StringIO()):
            ado.link_only(path, "9", {"1", "2"})
        adds = [a for a in calls if a[:4] == ("repos", "pr", "work-item", "add")]
        self.assertEqual([a[a.index("--work-items") + 1:a.index("-o")] for a in adds], [("3", "5")])
        self.assertEqual(described, ["Summary\r\nWork items: #3 #4 #5\r\nEnd"])
        self.assertIn(("repos", "pr", "update", "--id", "9", "--transition-work-items", "true", "-o", "none"), calls)
        # Run again: nothing left to add, and the description is already right.
        calls.clear()
        with contextlib.redirect_stdout(io.StringIO()):
            ado.link_only(path, "9", {"1", "2"})
        self.assertFalse([a for a in calls if a[:4] == ("repos", "pr", "work-item", "add")])
        self.assertEqual(len(described), 1)

    def test_ado_link_pr_still_adds_every_id(self):
        ado = load("ado_tickets", "ado_tickets.py")
        calls = []

        def az(*args):
            calls.append(args)
            return "3\n4" if args[:4] == ("repos", "pr", "work-item", "list") else ""
        ado.az = az
        with contextlib.redirect_stdout(io.StringIO()):
            ado.link(self.write_plan(self.PLAN2), "9", {"1"})
        self.assertEqual([a[:4] for a in calls if a[:2] == ("repos", "pr")],
                         [("repos", "pr", "work-item", "add"), ("repos", "pr", "work-item", "list")])


class NewRepo(unittest.TestCase):
    """A small project without a lockfile or a remote: what the first fresh
    install hit after setup.sh (profile left empty, origin/main missing)."""

    def setUp(self):
        self.root = tempfile.mkdtemp().replace("\\", "/")
        with open(os.path.join(self.root, "package.json"), "w") as fh:
            json.dump({"name": "x", "scripts": {"test": "node --test"}}, fh)
        subprocess.run(["git", "init", "-q", "-b", "main", self.root], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@t", "add", "-A"], check=True)
        subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "i"], check=True)
        self.profile = load("profile_mod", "profile.py")

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_detects_a_package_json_without_lockfile(self):
        prof = self.profile.detect(self.root)
        self.assertEqual(prof["install"], [])  # no dependencies, nothing to install
        self.assertEqual(prof["suite"], {"dir": ".", "cmd": "npm run test"})
        self.assertEqual(prof["targeted"]["test"], "npm test -- <files>")
        self.assertEqual(prof["base"], "main")
        self.assertFalse(prof["notes"])

    def test_set_changes_one_field_without_an_edit(self):
        py = sys.executable
        script = os.path.join(SCRIPTS, "profile.py")
        subprocess.run([py, script, "set", self.root, "suite", '{"dir": ".", "cmd": "npm test"}'], check=True,
                       capture_output=True)
        subprocess.run([py, script, "set", self.root, "targeted.test", "node --test <files>"], check=True,
                       capture_output=True)
        prof = json.load(open(os.path.join(self.root, ".claude", "bmad-batch-project.json"), encoding="utf-8"))
        self.assertEqual(prof["suite"]["cmd"], "npm test")
        self.assertEqual(prof["targeted"]["test"], "node --test <files>")
        self.assertIsNone(prof["confirmed"])

    def test_base_ref_without_a_remote(self):
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        lib = os.path.join(SCRIPTS, "lib-profile.sh").replace("\\", "/")
        r = subprocess.run([bash, "-c", f'. "{lib}"; base_ref "{self.root}"'], capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "main")


class RunDir(unittest.TestCase):
    """0.12.10 moved each run's files out of <root>/.claude/worktrees/_runs/ into
    one folder per run under the store; old session logs and runs still use the old place."""

    def setUp(self):
        self.store = tempfile.mkdtemp()
        self.root = os.path.join(tempfile.mkdtemp(), "my-repo")
        self.old = os.environ.get("BMAD_RUNS_DIR")
        os.environ["BMAD_RUNS_DIR"] = self.store
        self.rd = load("run_dir", "run_dir.py")

    def tearDown(self):
        if self.old is None:
            os.environ.pop("BMAD_RUNS_DIR", None)
        else:
            os.environ["BMAD_RUNS_DIR"] = self.old
        shutil.rmtree(self.store, ignore_errors=True)
        shutil.rmtree(os.path.dirname(self.root), ignore_errors=True)

    def test_the_folder_is_per_project_and_slug_under_the_store(self):
        path = self.rd.run_dir(self.root, "my-run", create=True)
        self.assertEqual(path, os.path.normpath(os.path.join(self.store, "runs", "my-repo", "my-run")))
        self.assertTrue(os.path.isdir(path))

    def test_find_prefers_the_run_folder_and_falls_back_to_legacy(self):
        legacy = self.rd.legacy_dir(self.root)
        os.makedirs(legacy)
        open(os.path.join(legacy, "r-plan.json"), "w").close()
        self.assertEqual(self.rd.find(self.root, "r", "-plan.json"), os.path.join(legacy, "r-plan.json"))
        new = os.path.join(self.rd.run_dir(self.root, "r", create=True), "r-plan.json")
        open(new, "w").close()
        self.assertEqual(self.rd.find(self.root, "r", "-plan.json"), new)
        self.assertIsNone(self.rd.find(self.root, "r", ".md"))

    def test_creating_the_folder_adopts_only_that_runs_legacy_files(self):
        legacy = self.rd.legacy_dir(self.root)
        os.makedirs(legacy)
        for name in ("r.md", "r-synthesis.md", "r-bar.md", "r-bar-plan.json", "dbg.log"):
            with open(os.path.join(legacy, name), "w") as fh:
                fh.write("old")
        path = self.rd.run_dir(self.root, "r")
        os.makedirs(path)
        with open(os.path.join(path, "r-synthesis.md"), "w") as fh:
            fh.write("new")
        self.rd.run_dir(self.root, "r", create=True)
        self.assertEqual(sorted(os.listdir(path)), ["r-synthesis.md", "r.md"])
        self.assertEqual(open(os.path.join(path, "r-synthesis.md")).read(), "new")
        self.assertEqual(sorted(os.listdir(legacy)), ["dbg.log", "r-bar-plan.json", "r-bar.md", "r-synthesis.md"])

    def test_session_lines_name_the_slug_in_either_layout(self):
        cases = {
            r'"file_path":"C:\Users\me\.claude\bmad-batch-runs\runs\repo\my-run\my-run.md"': "my-run",
            "/home/me/.claude/bmad-batch-runs/runs/repo/my-run/my-run.md": "my-run",
            "D:/repo/.claude/worktrees/_runs/old-run.md": "old-run",
            r'"D:\repo\.claude\worktrees\_runs\old-run.md"': "old-run",
            "D:/repo/.claude/worktrees/_runs/old-run-cost.txt": None,
            "/s/runs/repo/my-run/my-run-journal.md and _runs/x-synthesis.md": None,
            "/s/runs/repo/my-run/my-run-synthesis.md then /s/runs/repo/my-run/my-run.md": "my-run",
        }
        for line, slug in cases.items():
            self.assertEqual(self.rd.slug_in(line), slug, line)
        self.assertTrue(self.rd.mentions("x/runs/repo/a/a.md", "a"))
        self.assertFalse(self.rd.mentions("x/runs/repo/a/a.md", "b"))


class RunSkillName(unittest.TestCase):
    """Only the batch build itself counts as a run: its plugin form does, the
    dashboard (a sibling skill in the same plugin) does not."""

    def test_names(self):
        for mod in (load("cost_report", "cost-report.py"), load("install_skill", "install-skill.py")):
            self.assertTrue(mod.is_run_skill("bmad-batch-build"))
            self.assertTrue(mod.is_run_skill("bmad-batch-build:bmad-batch-build"))
            self.assertTrue(mod.is_run_skill("bmad-batch-build-split"))
            self.assertTrue(mod.is_run_skill("bmad-batch-build:bmad-batch-build-split"))
            self.assertFalse(mod.is_run_skill("bmad-batch-build:bmad-batch-dashboard"))
            self.assertFalse(mod.is_run_skill("bmad-batch-dashboard"))
            line = json.dumps({"type": "user", "message": {"content": "<command-name>/bmad-batch-build:bmad-batch-dashboard</command-name>"}})
            self.assertFalse(mod.invokes(line))
            line = json.dumps({"type": "user", "message": {"content": "<command-name>/bmad-batch-build</command-name>"}})
            self.assertTrue(mod.invokes(line))


class Dashboard(unittest.TestCase):
    """dashboard.py embeds the dataset safely and the page script parses."""

    def test_build(self):
        store = tempfile.mkdtemp()
        old = os.environ.get("BMAD_RUNS_DIR")
        os.environ["BMAD_RUNS_DIR"] = store
        try:
            os.makedirs(os.path.join(store, "metrics"))
            row = {"installation_id": "i1", "session": "s1", "start": "2026-10-27T01:00:00Z", "usd": 3.5,
                   "slug": "evil</script><!--x", "usd_by_role": {"main": 1.5, "worker": 2}, "min_wall": 30}
            with open(os.path.join(store, "metrics", "runs.jsonl"), "w", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")
            spec = importlib.util.spec_from_file_location("dashboard", os.path.join(DASHBOARD_DIR, "scripts", "dashboard.py"))
            dash = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(dash)
            out = os.path.join(store, "d.html")
            dash.build(out)
            html = open(out, encoding="utf-8").read()
            self.assertEqual(html.count("</script>"), 3)  # d3, the data, the page script
            self.assertNotIn("<!--x", html)
            data = html.split('<script id="dash-data" type="application/json">', 1)[1].split("</script>", 1)[0]
            self.assertEqual(json.loads(data)["runs"][0]["slug"], row["slug"])
            node = shutil.which("node")
            if node:
                page = os.path.join(store, "page.js")
                with open(page, "w", encoding="utf-8") as fh:
                    fh.write(html.rsplit("<script>", 1)[1].split("</script>", 1)[0])
                r = subprocess.run([node, "--check", page], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
        finally:
            if old is None:
                os.environ.pop("BMAD_RUNS_DIR", None)
            else:
                os.environ["BMAD_RUNS_DIR"] = old
            shutil.rmtree(store, ignore_errors=True)


def git_repo(files):
    """A repository on main with these files committed (path -> text)."""
    root = tempfile.mkdtemp().replace("\\", "/")
    subprocess.run(["git", "init", "-q", "-b", "main", root], check=True)
    for path, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(root, path)) or root, exist_ok=True)
        with open(os.path.join(root, path), "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
    git = ["git", "-C", root, "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
    return root, git


class TrackedBmad(unittest.TestCase):
    """xt-ioc-backend (2026-10-30) tracks _bmad and .claude/skills in git: the
    checkout already had them, `cp -r` copied each inside itself (_bmad/_bmad,
    .claude/skills/skills), render_skill.py found no config.user.toml, and the
    clean-tree check could not pass."""

    def test_tracked_folders_are_not_nested_and_the_tree_stays_clean(self):
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        root, git = git_repo({
            ".gitignore": "_bmad/config.user.toml\n.claude/worktrees/\n.env\n",
            "package.json": "{}",
            "_bmad/core/config.yaml": "x: 1\n",
            "_bmad/custom/.keep": "",
            ".claude/skills/tracked/SKILL.md": "---\nname: tracked\n---\n",
        })
        with open(os.path.join(root, "_bmad", "config.user.toml"), "w") as f:
            f.write('communication_language = "English"\n')
        os.makedirs(os.path.join(root, ".claude", "skills", "local"))
        with open(os.path.join(root, ".claude", "skills", "local", "SKILL.md"), "w") as f:
            f.write("---\nname: local\n---\n")
        r = subprocess.run([bash, os.path.join(SCRIPTS, "prepare-worktree.sh"), root, "u1", "b1",
                            "--no-install", "--base", "HEAD"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = r.stdout.strip().splitlines()[-1]
        self.assertFalse(os.path.exists(os.path.join(wt, "_bmad", "_bmad")))
        self.assertFalse(os.path.exists(os.path.join(wt, ".claude", "skills", "skills")))
        self.assertTrue(os.path.isfile(os.path.join(wt, "_bmad", "config.user.toml")))
        self.assertTrue(os.path.isfile(os.path.join(wt, ".claude", "skills", "local", "SKILL.md")))
        status = subprocess.run(["git", "-C", wt, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(status, "")
        with open(os.path.join(wt, "_bmad", "custom", "bmad-build-auto.toml"), encoding="utf-8") as f:
            toml = f.read()
        PrepareWorktree.tomllib_ok(self, toml)
        # The rules every agent of the unit needs, from the same run's journal.
        self.assertIn("Never write a file or a script through a heredoc", toml)
        self.assertIn("replaces step-04's instruction to re-engage", toml)
        self.assertIn("The one exception is {diff_file}", toml)


    def test_a_fresh_bmad_install_neither_tracked_nor_ignored_stays_out_of_status(self):
        # The 0.22.6 smoke run: setup installed BMAD into a project that
        # neither tracks nor ignores _bmad/ and .claude/, copy_in copied them
        # into the worktree unhidden, and every unit failed its gate on a
        # dirty tree.
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        root, git = git_repo({".gitignore": ".claude/worktrees/\n", "package.json": "{}"})
        for path in ("_bmad/core/config.yaml", "_bmad/custom/.keep", ".claude/skills/bmad-x/SKILL.md",
                     ".claude/agents/a.md"):
            os.makedirs(os.path.dirname(os.path.join(root, path)), exist_ok=True)
            with open(os.path.join(root, path), "w") as f:
                f.write("x\n")
        r = subprocess.run([bash, os.path.join(SCRIPTS, "prepare-worktree.sh"), root, "u1", "b1",
                            "--no-install", "--base", "HEAD"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = r.stdout.strip().splitlines()[-1]
        self.assertTrue(os.path.isfile(os.path.join(wt, ".claude", "skills", "bmad-x", "SKILL.md")))
        status = subprocess.run(["git", "-C", wt, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(status, "")
        # Hidden in the local exclude file only; nothing is committed.
        self.assertEqual(subprocess.run(git + ["status", "--porcelain", "--", ".gitignore"],
                                        capture_output=True, text=True).stdout, "")


class MergeRejected(unittest.TestCase):
    """xt-ioc-backend's commit-msg hook rejected "merge: ...", and
    merge-units.sh reported a CONFLICT that did not exist."""

    def repo(self, profile=None):
        root, git = git_repo({"a.txt": "a\n"})
        hook = os.path.join(root, ".git", "hooks", "commit-msg")
        with open(hook, "w", newline="\n") as f:
            f.write('#!/bin/sh\ngrep -qE "^(feat|fix|chore)(\\(.+\\))?: " "$1" || { echo "bad type" >&2; exit 1; }\n')
        os.chmod(hook, 0o755)
        subprocess.run(git + ["checkout", "-q", "-b", "u1"], check=True)
        with open(os.path.join(root, "b.txt"), "w") as f:
            f.write("b\n")
        subprocess.run(git + ["add", "b.txt"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "feat: b"], check=True)
        subprocess.run(git + ["checkout", "-q", "main"], check=True)
        if profile:
            os.makedirs(os.path.join(root, ".claude"), exist_ok=True)
            with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w") as f:
                json.dump(profile, f)
        bash = os.environ.get("SELF_TEST_BASH") or shutil.which("bash")
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        r = subprocess.run([bash, os.path.join(SCRIPTS, "merge-units.sh"), root, "u1:unit one"],
                           capture_output=True, text=True, env=env)
        return root, r

    def test_a_hook_rejection_is_not_a_conflict(self):
        root, r = self.repo()
        self.assertEqual(r.returncode, 5, r.stdout + r.stderr)
        self.assertIn("REJECTED u1", r.stdout)
        self.assertNotIn("CONFLICT", r.stdout)
        self.assertIn("bad type", r.stdout)
        self.assertTrue(os.path.exists(os.path.join(root, ".git", "MERGE_HEAD")))  # left for the agent to commit

    def test_the_profile_sets_the_merge_message(self):
        root, r = self.repo({"base": "main", "merge_message": "chore(merge): {title} ({branch})"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("MERGED u1", r.stdout)
        msg = subprocess.run(["git", "-C", root, "log", "-1", "--format=%s"], capture_output=True, text=True).stdout
        self.assertEqual(msg.strip(), "chore(merge): unit one (u1)")


class UnitTooBig(unittest.TestCase):
    """sonar-zero-5: unit 7 had 64 findings, one of them in a 6500-line route
    file, and took 315 min and about 12 coder rounds; the split never said so."""

    def test_more_than_50_items_or_a_huge_file_among_others_is_flagged(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "big.tsx"), "w") as f:
            f.write(("x" + chr(10)) * 2600)
        with open(os.path.join(d, "small.ts"), "w") as f:
            f.write(("x" + chr(10)) * 10)
        units = [dict(unit(7, "L"), title="apps", items=64, files=["big.tsx", "small.ts"]),
                 dict(unit(6, "L"), items=45, files=["small.ts"]),
                 dict(unit(5), items=20, files=["big.tsx"])]  # a big file alone is its own unit already
        lines = waves.too_big(units, d)
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("unit 7 (apps): 64 items, over 50: split into 2 units", lines[0])
        self.assertIn("big.tsx has 2600 lines, over 2500: give it a unit of its own", lines[0])

    def test_the_split_line_is_printed_and_saved(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"units": [dict(unit(1), items=51), unit(2)]}, f)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), path, "--root", d],
                           capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=d))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Split: unit 1", r.stdout)
        self.assertEqual(len(json.load(open(path, encoding="utf-8"))["split"]), 1)


class LcovGaps(unittest.TestCase):
    """sonar-zero-5: every coder wrote its own lcov parser, and each one first
    matched nothing: CRLF endings, backslash SF paths, an empty lcov from an
    include glob that matched nothing, and bun's lcov without BRDA or FN names."""

    def run_gaps(self, text, *parts):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "lcov.info")
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "lcov-gaps.py"), p, *parts],
                              capture_output=True, text=True)

    def test_vitest_lcov_with_crlf_and_backslashes(self):
        crlf = chr(13) + chr(10)
        text = crlf.join(["TN:", "SF:src" + chr(92) + "eval" + chr(92) + "a.ts", "FN:3,run", "FN:9,idle",
                          "FNDA:2,run", "FNDA:0,idle", "FNF:2", "FNH:1", "DA:3,2", "DA:4,0", "DA:5,0", "DA:9,0",
                          "BRDA:3,0,0,2", "BRDA:3,0,1,0", "BRDA:4,1,0,-", "end_of_record",
                          "SF:src/other.ts", "DA:1,1", "end_of_record", ""])
        r = self.run_gaps(text, "src/eval/")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("src/eval/a.ts  lines 1/4  branches 1/3  functions 1/2", r.stdout)
        self.assertIn("lines: 4-5, 9", r.stdout)
        self.assertIn("3 (block 0, branch 1)", r.stdout)
        self.assertIn("idle (line 9)", r.stdout)
        self.assertNotIn("other.ts", r.stdout)

    def test_bun_lcov_without_names_or_branches(self):
        text = chr(10).join(["SF:src/b.tsx", "FNF:3", "FNH:2", "DA:1,1", "DA:2,1", "end_of_record", ""])
        r = self.run_gaps(text)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("functions 2/3 (no branch data in this lcov)", r.stdout)
        self.assertIn("1 unnamed", r.stdout)

    def test_an_empty_lcov_says_the_include_matched_nothing(self):
        r = self.run_gaps("TN:" + chr(10))
        self.assertEqual(r.returncode, 2)
        self.assertIn("include matched nothing", r.stdout)

    def test_full_coverage_exits_0(self):
        r = self.run_gaps(chr(10).join(["SF:a.ts", "DA:1,1", "BRDA:1,0,0,1", "FNF:1", "FNH:1", "end_of_record", ""]))
        self.assertEqual(r.returncode, 0, r.stdout)


class Encoding(unittest.TestCase):
    """A Windows console (cp1252) has no '≈': plan-waves.py stopped with
    UnicodeEncodeError while printing the schedule (2026-10-30)."""

    def test_plan_waves_prints_on_a_cp1252_console(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"units": [unit(1), unit(2)]}, f)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), path],
                           capture_output=True, env=dict(os.environ, PYTHONIOENCODING="cp1252", BMAD_RUNS_DIR=d))
        self.assertEqual(r.returncode, 0, r.stderr.decode("utf-8", "replace"))
        self.assertIn("≈", r.stdout.decode("utf-8"))


class Roles(unittest.TestCase):
    """The coder a worker launches (general-purpose, 'implement it') was
    counted as a reviewer, so reports put 50-56% of the cost on review."""

    def test_the_implementer_is_not_a_reviewer(self):
        coder = json.dumps({"message": {"content": "> Read /wt/_bmad-output/spec-u1.md fully and implement it. The spec is the sole source of truth."}})
        reviewer = json.dumps({"message": {"content": "Conduct a review of CONTENT."}})
        for mod in (load("cost_report", "cost-report.py"), journal):
            self.assertEqual(mod.role({"spawnDepth": 2}, coder), "implementer")
            self.assertEqual(mod.role({"spawnDepth": 2}, reviewer), "reviewer")
            self.assertEqual(mod.role({"spawnDepth": 2, "agentType": "haiku-implementer"}, coder), "haiku")

    def test_the_planner_has_its_own_role(self):
        # 0.21.0: the plan moved out of the worker into an Opus planner; its
        # cost must not land on "reviewer" (an unknown depth-2 agent).
        fallback = json.dumps({"message": {"content": "First read /s/agents/bmad-batch-planner.md and follow it as your standing instructions."}})
        for mod in (load("cost_report", "cost-report.py"), journal):
            self.assertEqual(mod.role({"spawnDepth": 2, "agentType": "bmad-batch-planner"}, "{}"), "planner")
            self.assertEqual(mod.role({"spawnDepth": 2, "agentType": "general-purpose"}, fallback), "planner")

    def test_the_scenario_writer_has_its_own_role(self):
        # The orchestrator launches it (depth 1), so its cost landed on "other".
        fallback = json.dumps({"message": {"content": "First read /s/agents/bmad-batch-scenario-writer.md and follow it as your standing instructions."}})
        for mod in (load("cost_report", "cost-report.py"), journal):
            self.assertEqual(mod.role({"spawnDepth": 1, "agentType": "bmad-batch-scenario-writer"}, "{}"), "scenario")
            self.assertEqual(mod.role({"spawnDepth": 1, "agentType": "general-purpose"}, fallback), "scenario")
        dash = open(os.path.join(DASHBOARD_DIR, "assets", "dashboard.html"), encoding="utf-8").read()
        roles = json.loads("[" + re.search(r"var ROLES = \[(.*?)\]", dash).group(1) + "]")
        self.assertIn("scenario", roles)
        self.assertIn('scenario: "Scenario writer"', dash)

    def test_a_sonnet_planner_is_told_apart_by_its_model(self):
        cost = load("cost_report", "cost-report.py")
        turn = lambda model: {"type": "assistant", "message": {"model": model, "content": []}}
        self.assertEqual(cost.first_model([{"type": "user"}, turn("<synthetic>"), turn("claude-sonnet-5-5")]),
                         "claude-sonnet-5-5")
        self.assertEqual(cost.first_model([{"type": "user"}]), "")
        dash = open(os.path.join(DASHBOARD_DIR, "assets", "dashboard.html"), encoding="utf-8").read()
        self.assertIn('"planner_sonnet"', dash)
        # Every role has a colour slot defined, in each theme.
        roles = re.search(r"var ROLES = \[(.*?)\]", dash).group(1).count('"') // 2
        self.assertEqual(dash.count(f"--s{roles}:"), 3)


class AgentFiles(unittest.TestCase):
    """Every run agent ships in both copies, is installed by ensure-bmad.sh and
    is watched by the guard; only the planner runs on Opus."""

    def names(self, d):
        return sorted(f[:-3] for f in os.listdir(d) if f.endswith(".md"))

    def test_agents_are_wired_and_only_the_plan_uses_opus(self):
        skill_agents = os.path.join(SKILL_DIR, "agents")
        plugin_agents = os.path.join(os.path.dirname(os.path.dirname(SKILL_DIR)), "agents")
        names = self.names(skill_agents)
        self.assertIn("bmad-batch-planner", names)
        if os.path.isdir(plugin_agents):
            self.assertEqual(self.names(plugin_agents), names)
            for n in names:
                self.assertEqual(open(os.path.join(plugin_agents, n + ".md"), encoding="utf-8").read(),
                                 open(os.path.join(skill_agents, n + ".md"), encoding="utf-8").read(), n)
        ensure = open(os.path.join(SCRIPTS, "ensure-bmad.sh"), encoding="utf-8").read()
        self.assertEqual(sorted(re.search(r"agents=\((bmad[^)]*)\)", ensure).group(1).split()), names)
        guard = load("guard", "guard.py")
        self.assertEqual(sorted(guard.AGENTS), names)
        guard_sh = open(os.path.join(SCRIPTS, "guard.sh"), encoding="utf-8").read()
        self.assertEqual(sorted(re.search(r"^agents='([^']*)'", guard_sh, re.M).group(1).split("|")), names)
        models = {n: re.search(r"^model: (\S+)$", open(os.path.join(skill_agents, n + ".md"), encoding="utf-8").read(),
                                re.M).group(1) for n in names}
        self.assertEqual([n for n, m in models.items() if m == "opus"], ["bmad-batch-planner"])
        self.assertEqual(models["bmad-batch-worker"], "sonnet")
        self.assertEqual(models["bmad-batch-scenario-writer"], "sonnet")

    def test_the_scenario_writer_sees_only_the_source_prompt(self):
        # The holdout is independent only if its writer never sees the drafted ACs:
        # it reads files and writes one, and SKILL.md hands it the prompt file alone.
        writer = open(os.path.join(SKILL_DIR, "agents", "bmad-batch-scenario-writer.md"), encoding="utf-8").read()
        self.assertRegex(writer, r"(?m)^tools: Read, Write$")
        skill = skill_file("references", "intake.md")
        launch = skill[skill.index("**Holdout scenarios come from a second reader.**"):]
        launch = launch[:launch.index("Then delegate the code mapping")]
        self.assertIn("Source prompt: <runs>/<slug>-prompt.txt\nHoldout: <runs>/<slug>-holdout.md\n", launch)
        self.assertIn('intake.py" scenarios-set "<runs>/<slug>-intake.md"', launch)
        self.assertLess(skill.index("**Holdout scenarios come from a second reader.**"), skill.index("**Fill the intake**"))

    # Tools beyond the shell, file and agent tools that a run agent may list,
    # as {agent: {tool: reason}}. Empty: no role needs the web or a connector
    # (CI logs and tickets come through gh and az in Bash).
    EXTRA_TOOLS = {}
    # What each role needs to wait for its background commands and subagents
    # (bg.sh): Bash to run bg.sh, PowerShell to pipe it to ps-bash.sh where
    # Windows has no Bash tool, Read for a background command's output file,
    # and Agent for the subagents it waits on.
    WAIT_TOOLS = {"bmad-batch-worker": {"Bash", "PowerShell", "Read", "Agent"},
                  "bmad-batch-synthesis": {"Bash", "PowerShell", "Read", "Agent"},
                  "bmad-batch-enhancer": {"Bash", "PowerShell", "Read"}}

    def test_every_agent_has_an_allowlist_without_the_web_or_connectors(self):
        # The run reads untrusted transcripts, tickets and code. A denylist
        # lets in every tool Claude Code adds later, and WebFetch or WebSearch
        # can send code out without touching Bash, where the guard looks.
        skill_agents = os.path.join(SKILL_DIR, "agents")
        listed = {}
        for n in self.names(skill_agents):
            head = open(os.path.join(skill_agents, n + ".md"), encoding="utf-8").read().split("---", 2)[1]
            self.assertNotRegex(head, r"(?m)^disallowedTools:", n)
            tools = re.search(r"^tools: (.+)$", head, re.M)
            self.assertIsNotNone(tools, n)
            listed[n] = {t.strip() for t in tools.group(1).split(",")}
            risky = {t for t in listed[n] if t in ("WebFetch", "WebSearch") or t.startswith("mcp__")}
            self.assertEqual(risky - set(self.EXTRA_TOOLS.get(n, {})), set(), n)
        for n, need in self.WAIT_TOOLS.items():
            self.assertEqual(need - listed[n], set(), n)
        # A Windows session without Git Bash has only PowerShell: every agent
        # that runs shell commands needs it too (the coder's prompt says so).
        for n, tools in listed.items():
            if "Bash" in tools:
                self.assertIn("PowerShell", tools, n)
        self.assertEqual(listed["bmad-batch-planner"],
                         {"Read", "Grep", "Glob", "Bash", "PowerShell", "Write", "Edit", "Agent"})

def bash_path():
    return os.environ.get("SELF_TEST_BASH") or shutil.which("bash")


SPEC = """---
status: done
baseline_revision: '{baseline}'
---
<intent-contract>x</intent-contract>

## Review Triage Log

### 2026-11-02 — Review pass
- findings:
  - `[medium]` `patch` (blind) Error path untested — fixed: test added.
  - `[low]` `reject` (edge) Cosmetic naming — a rename touches 9 files for no visible gain.
  - `[high]` `patch` (intent) Null from the API not checked — fixed.
{extra}"""


def unit_repo(extra="", profile=None):
    """A repository whose branch u1 holds one finished unit: a spec under
    _bmad-output and one commit ahead of main, with b.txt and a test that names
    AC-1."""
    root, git = git_repo({"a.txt": "a\n", ".gitignore": ".env\n"})
    if profile:
        os.makedirs(os.path.join(root, ".claude"), exist_ok=True)
        with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w") as f:
            json.dump(profile, f)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "profile"], check=True)
    subprocess.run(git + ["checkout", "-q", "-b", "u1"], check=True)
    os.makedirs(os.path.join(root, "_bmad-output"))
    spec = os.path.join(root, "_bmad-output", "spec-u1.md").replace("\\", "/")
    head = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    with open(spec, "w", encoding="utf-8", newline="\n") as f:
        f.write(SPEC.replace("{extra}", extra).replace("{baseline}", head))
    with open(os.path.join(root, "b.txt"), "w") as f:
        f.write("b\n")
    os.makedirs(os.path.join(root, "tests"))
    with open(os.path.join(root, "tests", "b.test.ts"), "w") as f:
        f.write("it('AC-1: b is written', () => {})\n")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "feat: b"], check=True)
    return root, git, spec


def gate(*args):
    r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "check-unit.sh"), *args], capture_output=True, text=True)
    return r.returncode, r.stdout.strip()


class BugGate(unittest.TestCase):
    """A bug unit must show the bug failing before the fix and passing after
    it (pstack's bug playbook, Kiro's bugfix specs)."""

    def test_a_bug_unit_needs_red_and_green(self):
        root, _, spec = unit_repo()
        self.assertEqual(gate(root, "u1", spec, "main")[0], 0)  # a change unit needs none
        rc, out = gate("--bug", root, "u1", spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("no RED:", out)
        self.assertIn("no GREEN:", out)

    def test_a_reproduced_bug_is_ready(self):
        extra = "\n## Reproduction\n- RED: npx vitest run a.test.ts -> 1 failed\n- GREEN: npx vitest run a.test.ts -> 1 passed\n"
        root, _, spec = unit_repo(extra)
        rc, out = gate("--bug", root, "u1", spec, "main")
        self.assertEqual(rc, 0, out)
        self.assertTrue(out.startswith("READY"), out)


class BaselineGate(unittest.TestCase):
    """baseline_revision is the commit the implementation started from, not
    any string: a worker that wrote the spec after the code made one up."""

    def set_baseline(self, spec, value):
        text = open(spec, encoding="utf-8").read()
        with open(spec, "w", encoding="utf-8", newline="\n") as f:
            f.write(re.sub(r"baseline_revision: '[^']*'", f"baseline_revision: '{value}'", text))

    def test_a_baseline_that_is_no_commit_fails(self):
        root, git, spec = unit_repo()
        self.assertEqual(gate(root, "u1", spec, "main")[0], 0)
        self.set_baseline(spec, "abc")
        subprocess.run(git + ["commit", "-q", "-am", "spec"], check=True)
        rc, out = gate(root, "u1", spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("baseline_revision 'abc' is not a commit in this repository", out)

    def test_a_baseline_off_the_branch_fails(self):
        root, git, spec = unit_repo()
        subprocess.run(git + ["checkout", "-q", "-b", "side", "main"], check=True)
        subprocess.run(git + ["commit", "-q", "--allow-empty", "-m", "elsewhere"], check=True)
        side = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        subprocess.run(git + ["checkout", "-q", "u1"], check=True)
        self.set_baseline(spec, side)
        subprocess.run(git + ["commit", "-q", "-am", "spec"], check=True)
        rc, out = gate(root, "u1", spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn(f"baseline_revision {side} is not an ancestor of u1", out)


class TriageGate(unittest.TestCase):
    """Every triage finding has a disposition: a route, a reason for a reject,
    a ticket or a deferred: entry for a defer, and no loop left open."""

    def reasons(self, log, front=""):
        mod = load("gate_quality", "gate_quality.py")
        return mod.triage_reasons(f"---\nstatus: done\n{front}---\n\n## Review Triage Log\n\n{log}\n## Next\n")

    def test_a_complete_log_passes(self):
        log = ("### 2026-11-02 — Review pass\n- verdicts: 3 findings\n- findings:\n"
               "  - `[medium]` `[patch]` [edge-case] Null total — fixed: guard added.\n"
               "  - `[false]` `[reject]` [blind-hunter] Race on save — the lock is held at db.ts:40.\n"
               "  - `[medium]` `[defer]` [edge-case] Old export drops rows — AB#4512.\n")
        self.assertEqual(self.reasons(log), [])

    def test_a_row_without_a_route_and_a_bare_reject_fail(self):
        log = ("### 2026-11-02 — Review pass\n- findings:\n"
               "  - Error path untested\n"
               "    - note: seen in two layers\n"  # a note on the row, not a row
               "  - `[low]` `reject` (edge) Cosmetic naming.\n")
        out = self.reasons(log)
        self.assertEqual(len(out), 2, out)
        self.assertIn("triage row with no disposition 'Error path untested'", out[0])
        self.assertNotIn("note: seen", out[0])
        self.assertIn("rejected finding with no reason 'Cosmetic naming.'", out[1])

    def test_a_defer_needs_a_ticket_or_a_deferred_entry(self):
        log = ("### 2026-11-02 — Review pass\n"
               "- `[medium]` `defer` [edge-case] Old export drops rows — pre-existing.\n")
        out = self.reasons(log)
        self.assertEqual(len(out), 1, out)
        self.assertIn("1 deferred finding(s), 0 in the spec's deferred: list", out[0])
        front = "deferred:\n  - summary: >-\n      Old export drops rows\n    evidence: |-\n      seen\n"
        self.assertEqual(self.reasons(log, front), [])
        self.assertEqual(len(self.reasons(log.replace("pre-existing", "see https://example.com/docs"))), 1)
        self.assertEqual(self.reasons(log.replace("pre-existing", "https://github.com/o/r/issues/9")), [])
        # A ticket tracks it; a carried row was recorded by the pass before.
        log2 = log.replace("— pre-existing.", "— AB#77") + (
            "### 2026-11-03 — Review pass\n"
            "- `[medium]` `defer` [edge-case] Old export drops rows — carried: still deferred.\n")
        self.assertEqual(self.reasons(log2), [])

    def test_a_loopback_in_the_last_pass_is_open(self):
        first = "### 2026-11-02 — Review pass\n- `[high]` `bad_spec` [intent-alignment] Wrong surface — spec amended.\n"
        out = self.reasons(first)
        self.assertEqual(len(out), 1, out)
        self.assertIn("the last review pass left 'Wrong surface", out[0])
        self.assertIn("(bad_spec)", out[0])
        second = "### 2026-11-03 — Review pass\n- findings: none\n"
        self.assertEqual(self.reasons(first + second), [])

    def test_the_gate_prints_them(self):
        root, git, spec = unit_repo()
        text = open(spec, encoding="utf-8").read().replace(" — a rename touches 9 files for no visible gain", "")
        with open(spec, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        subprocess.run(git + ["commit", "-q", "-am", "spec"], check=True)
        rc, out = gate(root, "u1", spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("rejected finding with no reason", out)
        self.assertNotIn("quality checks could not run", out)


class AcceptanceTestGate(unittest.TestCase):
    """With an intake, every AC of the unit is named by a test the unit changed."""

    def setUp(self):
        self.root, self.git, self.spec = unit_repo()
        self.intake = write_intake()
        units = "- U1 Invoice total | size M | risk med | depends on: - | touches: api/src/invoice.ts | ACs: AC-1, AC-2"
        text = open(self.intake, encoding="utf-8").read()
        text = re.sub(r"(?m)^- U1 Invoice total .*$", units, text)
        text = text.replace("## Shared interfaces", "- AC-2: Given no lines When GET Then total is 0\n\n"
                                                    "## Shared interfaces", 1)
        with open(self.intake, "w", encoding="utf-8") as f:
            f.write(text)

    def check(self, *extra):
        return gate("--intake", self.intake, "--unit", "1", *extra, self.root, "u1", self.spec, "main")

    def commit(self, path, text):
        os.makedirs(os.path.dirname(os.path.join(self.root, path)) or self.root, exist_ok=True)
        with open(os.path.join(self.root, path), "a", encoding="utf-8", newline="\n") as f:
            f.write(text)
        subprocess.run(self.git + ["add", "-A"], check=True)
        subprocess.run(self.git + ["commit", "-q", "-m", "more"], check=True)

    def test_an_ac_no_changed_test_names_fails(self):
        rc, out = self.check()
        self.assertEqual(rc, 1, out)
        self.assertIn("no test this unit changed names AC-2", out)
        self.assertNotIn("AC-1,", out)
        # AC-12 in a test is not AC-2, and naming an unchanged test file in the spec is not enough.
        self.commit("tests/c.test.ts", "it('AC-12: other', () => {})\n")
        self.commit("_bmad-output/spec-u1.md", "\n## Acceptance Tests\n- AC-2: `src/old.test.ts` zero total\n")
        self.assertEqual(self.check()[0], 1)

    def test_a_spec_line_naming_a_changed_test_maps_the_ac(self):
        self.commit("api/tests/zero.test.ts", "it('zero total', () => {})\n")
        self.commit("_bmad-output/spec-u1.md", "\n## Acceptance Tests\n- AC-2: `tests/zero.test.ts` zero total\n")
        rc, out = self.check()
        self.assertEqual(rc, 0, out)

    def test_it_applies_only_where_the_data_exists(self):
        self.assertEqual(gate(self.root, "u1", self.spec, "main")[0], 0)  # no intake: no ACs to map
        self.assertEqual(gate("--intake", self.intake, "--unit", "7", self.root, "u1", self.spec, "main")[0], 0)
        gd = subprocess.run(["git", "-C", self.root, "rev-parse", "--absolute-git-dir"],
                            capture_output=True, text=True).stdout.strip()
        os.makedirs(os.path.join(gd, "bmad"), exist_ok=True)
        with open(os.path.join(gd, "bmad", "scripts.env"), "w") as f:
            f.write("HEAVY='x'\nTESTS='0'\n")  # prepared for a project that runs no tests
        rc, out = self.check()
        self.assertEqual(rc, 0, out)

    def test_prepare_worktree_says_so_only_when_tests_run(self):
        intake = write_intake()
        wt, toml = PrepareWorktree.pinned(self, with_api=False, extra=("--intake", intake, "--unit", "1"))
        self.assertIn("## Acceptance Tests", toml)
        self.assertIn("a `reject` row says why", toml)
        gd = subprocess.run(["git", "-C", wt, "rev-parse", "--absolute-git-dir"], capture_output=True, text=True).stdout
        self.assertNotIn("TESTS=", open(os.path.join(gd.strip(), "bmad", "scripts.env"), encoding="utf-8").read())
        wt, toml = PrepareWorktree.pinned(self, with_api=False, extra=("--intake", intake, "--unit", "1"),
                                          profile={"base": "main", "targeted": {"dir": ".", "test": ""}})
        self.assertNotIn("## Acceptance Tests", toml)
        gd = subprocess.run(["git", "-C", wt, "rev-parse", "--absolute-git-dir"], capture_output=True, text=True).stdout
        self.assertIn("TESTS='0'", open(os.path.join(gd.strip(), "bmad", "scripts.env"), encoding="utf-8").read())


class CoverageGate(unittest.TestCase):
    """A fresh lcov must cover most changed lines; a stale or missing one is no data."""

    name = "src.ts"

    def setUp(self):
        self.root, self.git, self.spec = unit_repo()
        with open(os.path.join(self.root, self.name), "w", newline="\n") as f:
            f.write("".join(f"line{i}\n" for i in range(1, 11)))
        subprocess.run(self.git + ["add", "-A"], check=True)
        subprocess.run(self.git + ["commit", "-q", "-m", "feat: src"], check=True)
        self.when = int(subprocess.run(self.git + ["log", "-1", "--format=%ct"], capture_output=True,
                                       text=True).stdout)

    def lcov(self, hits, age=0):
        d = os.path.join(self.root, "coverage")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, "lcov.info")
        with open(path, "w", newline="\n") as f:
            f.write(f"SF:{self.root}/{self.name}\n" + "".join(f"DA:{n},{h}\n" for n, h in enumerate(hits, 1))
                    + "end_of_record\n")
        os.utime(path, (self.when - age, self.when - age))
        # The folder is the project's own, ignored as usual.
        with open(os.path.join(self.root, ".git", "info", "exclude"), "a") as f:
            f.write("coverage/\n")

    def test_low_coverage_of_changed_lines_fails(self):
        self.lcov([1, 1, 1, 0, 0, 0, 0, 1, 1, 1])
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("changed lines 6/10 covered (60%, under 80%) by coverage/lcov.info: uncovered src.ts: 4, 5, 6, 7", out)

    def test_enough_coverage_passes(self):
        self.lcov([1, 1, 1, 1, 1, 1, 1, 1, 0, 0])
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 0, out)

    def test_a_stale_lcov_is_ignored(self):
        self.lcov([0] * 10, age=3600)
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 0, out)


class CoverageGateSpacedName(CoverageGate):
    """git ends a +++ name that holds a space with a tab."""
    name = "my src.ts"

    def test_low_coverage_of_changed_lines_fails(self):
        self.lcov([1, 1, 1, 0, 0, 0, 0, 1, 1, 1])
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("uncovered my src.ts: 4, 5, 6, 7", out)


class GateQualityFailure(unittest.TestCase):
    def test_a_check_that_cannot_run_fails_the_unit(self):
        root, _, spec = unit_repo()
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "gate_quality.py"), root, "u1", "no-such-rev", spec],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        rc, out = gate(root, "u1", spec, "no-such-rev")
        self.assertEqual(rc, 1, out)
        self.assertIn("quality checks could not run (rc 3): gate_quality.py failed", out)


class AppGate(unittest.TestCase):
    """With an app in the profile, a unit must pass app-check.sh at the code
    its branch holds: a running-app check, not a report of one."""

    def setUp(self):
        py = sys.executable.replace("\\", "/")
        profile = {"base": "main", "app": {"dir": ".", "start": f'"{py}" -m http.server {{port}} --bind 127.0.0.1',
                                           "url": "http://127.0.0.1:{port}/", "timeout": 60}}
        self.root, self.git, self.spec = unit_repo(profile=profile)

    def check(self, drive_body):
        os.makedirs(os.path.join(self.root, "_bmad-output", "evidence"), exist_ok=True)
        with open(os.path.join(self.root, "_bmad-output", "evidence", "drive.sh"), "w", newline="\n") as f:
            f.write(drive_body)
        subprocess.run(self.git + ["add", "-A"], check=True)
        subprocess.run(self.git + ["commit", "-q", "-m", "evidence"], check=True)
        cmd = f"bash '{SCRIPTS}/app-check.sh' '{self.root}' _bmad-output/evidence/drive.sh".replace("\\", "/")
        return subprocess.run([bash_path(), os.path.join(SCRIPTS, "bg.sh"), "run", self.root, "app-spec-u1", cmd],
                              capture_output=True, text=True, timeout=120)

    def test_no_check_is_not_ready(self):
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("no app check (app-spec-u1)", out)

    def test_a_passing_check_is_ready_until_the_code_changes(self):
        r = self.check('code=$(curl -s -o /dev/null -w "%{http_code}" "$APP_URL"); echo "home: $code"; [ "$code" = 200 ]\n')
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 0, out)
        with open(os.path.join(self.root, ".git", "bmad", "app-spec-u1.log")) as f:
            text = f.read()
        self.assertIn("home: 200", text)
        self.assertIn("APP up after", text)
        with open(os.path.join(self.root, "b.txt"), "w") as f:
            f.write("changed\n")
        subprocess.run(self.git + ["commit", "-q", "-am", "fix: later"], check=True)
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("code changed after the app check", out)

    def test_a_failing_drive_fails_the_gate(self):
        r = self.check("echo 'criterion 1: wrong total'; exit 1\n")
        self.assertEqual(r.returncode, 1)
        rc, out = gate(self.root, "u1", self.spec, "main")
        self.assertEqual(rc, 1, out)
        self.assertIn("app check failed (rc 1", out)


class SynthesisDiff(unittest.TestCase):
    """What synthesis wrote itself (conflict resolutions, fix(merge) commits)
    reached the PR without any review."""

    def test_only_synthesis_changes_are_in_the_diff(self):
        root, git = git_repo({"a.txt": "one\n"})
        for br, text, extra in (("u1", "one-u1\n", "u1.txt"), ("u2", "one-u2\n", "u2.txt")):
            subprocess.run(git + ["checkout", "-q", "-b", br, "main"], check=True)
            for path, body in (("a.txt", text), (extra, "unit file\n")):
                with open(os.path.join(root, path), "w", newline="\n") as f:
                    f.write(body)
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", f"feat: {br}"], check=True)
        subprocess.run(git + ["checkout", "-q", "main"], check=True)
        start = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

        def run():
            return subprocess.run([bash_path(), os.path.join(SCRIPTS, "synthesis-diff.sh"), root, start, "u1", "u2"],
                                  capture_output=True, text=True).stdout.strip()

        subprocess.run(git + ["merge", "-q", "--no-ff", "u1", "-m", "merge: u1"], check=True)
        self.assertEqual(run(), "SYNTH-DIFF none")  # a clean merge is the units' own code
        subprocess.run(git + ["merge", "-q", "--no-ff", "u2", "-m", "merge: u2"], capture_output=True)
        with open(os.path.join(root, "a.txt"), "w", newline="\n") as f:
            f.write("one-resolved\n")
        subprocess.run(git + ["commit", "-q", "-am", "merge: u2"], check=True)
        with open(os.path.join(root, "c.txt"), "w", newline="\n") as f:
            f.write("repair\n")
        subprocess.run(git + ["add", "c.txt"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "fix(merge): repair"], check=True)
        out = run()
        self.assertIn("1 commits, 1 resolved merges", out)
        with open(os.path.join(root, ".git", "bmad", "synthesis.diff"), encoding="utf-8") as f:
            diff = f.read()
        self.assertIn("one-resolved", diff)
        self.assertIn("fix(merge): repair", diff)
        self.assertNotIn("u2.txt", diff)  # the unit's own commit was reviewed by its worker
        status = subprocess.run(["git", "-C", root, "status", "--porcelain"], capture_output=True, text=True).stdout
        self.assertEqual(status, "")

    def test_a_merge_of_the_base_adds_nothing(self):
        # db-pool-error-handler: merging origin/<base> counted the base's own
        # commits as synthesis commits, with 0 resolved merges.
        root, git = git_repo({"a.txt": "one\n"})

        def commit(path, body, msg):
            with open(os.path.join(root, path), "w", newline="\n") as f:
                f.write(body)
            subprocess.run(git + ["add", path], check=True)
            subprocess.run(git + ["commit", "-q", "-m", msg], check=True)
        subprocess.run(git + ["checkout", "-q", "-b", "u1", "main"], check=True)
        commit("u1.txt", "unit file\n", "feat: u1")
        # The base moves on meanwhile, with a commit and a merge of its own.
        subprocess.run(git + ["checkout", "-q", "-b", "up", "main"], check=True)
        commit("base.txt", "base work\n", "feat: base work")
        subprocess.run(git + ["checkout", "-q", "-b", "side", "up"], check=True)
        commit("side.txt", "side work\n", "feat: side work")
        subprocess.run(git + ["checkout", "-q", "up"], check=True)
        subprocess.run(git + ["merge", "-q", "--no-ff", "side", "-m", "Merge PR side"], check=True)
        subprocess.run(git + ["update-ref", "refs/remotes/origin/main", "up"], check=True)
        subprocess.run(git + ["checkout", "-q", "main"], check=True)
        start = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

        def run():
            return subprocess.run([bash_path(), os.path.join(SCRIPTS, "synthesis-diff.sh"), root, start, "u1"],
                                  capture_output=True, text=True).stdout.strip()
        subprocess.run(git + ["merge", "-q", "--no-ff", "u1", "-m", "merge: u1"], check=True)
        subprocess.run(git + ["merge", "-q", "--no-ff", "origin/main", "-m", "merge: origin/main"], check=True)
        self.assertEqual(run(), "SYNTH-DIFF none")
        commit("c.txt", "repair\n", "fix(merge): repair")
        self.assertIn("1 commits, 0 resolved merges", run())
        with open(os.path.join(root, ".git", "bmad", "synthesis.diff"), encoding="utf-8") as f:
            diff = f.read()
        self.assertIn("fix(merge): repair", diff)
        self.assertNotIn("base work", diff)
        self.assertNotIn("side work", diff)


class ReviewFindings(unittest.TestCase):
    def test_only_fixed_findings_are_listed(self):
        _, _, spec = unit_repo()
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "review-findings.py"), spec],
                           capture_output=True, text=True)
        lines = r.stdout.strip().splitlines()
        self.assertEqual(len(lines), 2, r.stdout)
        self.assertEqual(lines[0].split("\t")[:3], ["spec-u1", "medium", "blind"])
        self.assertIn("Null from the API", lines[1])

    def test_bracketed_action_is_read(self):
        # dast-zap-gate: 4 of 5 specs wrote `[patch]`, so only 1 spec was listed.
        d = tempfile.mkdtemp()
        spec = os.path.join(d, "spec-u2.md")
        with open(spec, "w", encoding="utf-8") as f:
            f.write("# s\n\n## Review Triage Log\n\n### 2026-11-04 - Review pass\n- findings:\n"
                    "  - `[medium]` `[patch]` (intent) Enqueue untested - tests added.\n"
                    "  - `[low]` `[reject]` Cosmetic.\n"
                    "  - `[medium]` `[defer]` Out of scope.\n")
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "review-findings.py"), spec],
                           capture_output=True, text=True)
        lines = r.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1, r.stdout)
        self.assertEqual(lines[0].split("\t")[:3], ["spec-u2", "medium", "intent"])


class PinnedChecks(unittest.TestCase):
    """The bug and app rules reach the worker through the pinned facts."""

    def test_bug_rule_always_and_app_rule_only_with_an_app(self):
        _, toml = PrepareWorktree.pinned(self, with_api=False)
        PrepareWorktree.tomllib_ok(self, toml)
        self.assertIn("When the intent starts with `Kind: bug`", toml)
        self.assertNotIn("running app", toml)
        root, git = git_repo({"package.json": "{}", ".gitignore": ".env\n.claude/worktrees/\n",
                              ".claude/bmad-batch-project.json": json.dumps(
                                  {"base": "main", "app": {"dir": ".", "start": "npm run dev -- --port {port}"}}),
                              "_bmad/custom/.keep": "", ".claude/skills/.keep": ""})
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "prepare-worktree.sh"), root, "u1", "b1",
                            "--no-install", "--base", "HEAD"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        wt = r.stdout.strip().splitlines()[-1]
        with open(os.path.join(wt, "_bmad", "custom", "bmad-build-auto.toml"), encoding="utf-8") as f:
            toml = f.read()
        PrepareWorktree.tomllib_ok(self, toml)
        self.assertIn("Check the unit in the running app", toml)
        with open(os.path.join(wt, ".env")) as f:
            self.assertRegex(f.read(), r"APP_PORT=\d+")


class InstallWithPlugin(unittest.TestCase):
    """With the plugin installed, a ship copied the skill back into every
    project in installs.json, where the copy loaded beside the plugin."""

    def run_install(self, plugins):
        home, store, proj = (tempfile.mkdtemp() for _ in range(3))
        os.makedirs(os.path.join(home, ".claude", "plugins"))
        with open(os.path.join(home, ".claude", "plugins", "installed_plugins.json"), "w") as f:
            json.dump({"version": 2, "plugins": plugins}, f)
        os.makedirs(os.path.join(store, "install"))
        with open(os.path.join(store, "install", "installs.json"), "w") as f:
            json.dump({"targets": [{"root": proj.replace("\\", "/")}]}, f)
        os.makedirs(os.path.join(proj, ".claude", "skills", "bmad-batch-build"))  # an old copy
        env = dict(os.environ, HOME=home, USERPROFILE=home, BMAD_RUNS_DIR=store)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "install-skill.py"), "--dry-run"],
                           capture_output=True, text=True, env=env)
        return r.returncode, r.stdout

    def test_the_plugin_is_updated_and_nothing_is_copied(self):
        rc, out = self.run_install({"bmad-batch-build@sip-of-cafe": [{"scope": "user"}]})
        self.assertEqual(rc, 0, out)
        self.assertIn("would run claude plugin marketplace update sip-of-cafe", out)
        self.assertIn("would run claude plugin update bmad-batch-build@sip-of-cafe --scope user", out)
        self.assertIn("WARNING, an old copy", out)
        self.assertNotIn("would install", out)

    def test_without_the_plugin_it_copies_as_before(self):
        rc, out = self.run_install({"figma@x": [{"scope": "user"}]})
        self.assertIn("would install into", out)
        self.assertNotIn("plugin:", out)


class Guard(unittest.TestCase):
    """The run's agents had only instructions between them and a force push,
    a PR merge, a deploy or an edit of the main checkout."""

    @classmethod
    def setUpClass(cls):
        cls.root, git = git_repo({"a.txt": "a\n"})
        cls.wt = os.path.join(cls.root, ".claude", "worktrees", "run-1").replace("\\", "/")
        subprocess.run(git + ["worktree", "add", "-q", "-b", "feat/run-1", cls.wt], check=True)
        os.makedirs(os.path.join(cls.wt, "_bmad", "custom"))
        open(os.path.join(cls.wt, "_bmad", "custom", "bmad-build-auto.toml"), "w").close()

    # A home outside the temp folders, as on a real machine: the guard allows
    # rm -r below those, and the tests' isolated HOME is one of them.
    HOME = os.path.join(os.sep, "home", "dev")

    def hook(self, tool, inp, agent="bmad-batch-build:bmad-batch-worker", cwd=None, agent_id="a1"):
        event = {"tool_name": tool, "tool_input": inp, "cwd": cwd or self.root, "agent_type": agent, "agent_id": agent_id}
        if agent is None:
            event.pop("agent_type")
        if agent_id is None:
            event.pop("agent_id")
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "guard.py")], input=json.dumps(event),
                           capture_output=True, text=True, env=dict(os.environ, HOME=Guard.HOME, USERPROFILE=Guard.HOME))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if r.stdout.strip() else None

    def bash(self, cmd, **kw):
        return self.hook("Bash", {"command": cmd}, **kw)

    def test_destructive_commands_are_denied(self):
        for cmd in [
            f"git -C {self.root} checkout -b x",
            f"cd {self.root} && git reset --hard HEAD~1",
            "git commit -am wip",                       # cwd is the main checkout
            f"cd {self.wt} && git push --force origin HEAD",
            f"cd {self.wt} && git push origin HEAD:main",
            f"cd {self.wt} && git push origin +feat/run-1",
            f"cd {self.wt} && git push origin :feat/old",
            f"cd {self.wt} && git commit --no-verify -m x",
            f"git -C {self.wt} -c core.hooksPath=/dev/null push origin HEAD",
            f"cd {self.wt} && git config --worktree --unset core.hooksPath",
            "git config extensions.worktreeConfig false",
            "gh pr merge 12 --squash",
            "az repos pr update --id 5 --status completed",
            "az repos pr update --id 5 --auto-complete true",
            "az pipelines run --name 'BE Deployment' --branch main",
            "gh workflow run deploy.yml",
            "az devops invoke --area pipelines --resource approvals --http-method PATCH --in-file a.json",
            "gh api -X POST repos/o/r/actions/runs/1/pending_deployments",
            "terraform apply -auto-approve",
            "pulumi up --yes --stack qa",
            "kubectl delete pod x",
            "az group delete -n rg --yes",
            "psql -c 'DROP DATABASE hive_pb'",
            "rm -rf /",
            "rm -rf ~/projects",
            f"rm -rf {self.root}/src",
        ]:
            self.assertIsNotNone(self.bash(cmd), cmd)

    def test_scripts_of_another_copy_of_the_skill_are_denied(self):
        # sonar-zero-5: implementers ran heavy.sh from the 0.12.12 plugin cache
        # and from a .claude/backups copy on a 0.15.1 run.
        own = open(os.path.join(os.path.dirname(SCRIPTS), "VERSION")).read().split()[0]
        old = tempfile.mkdtemp().replace("\\", "/") + "/bmad-batch-build/0.12.12/skills/bmad-batch-build"
        same = tempfile.mkdtemp().replace("\\", "/") + "/bmad-batch-build/" + own + "/skills/bmad-batch-build"
        for d, v in ((old, "0.12.12"), (same, own)):
            os.makedirs(d + "/scripts")
            with open(d + "/VERSION", "w") as fh:
                fh.write(v + "\n")
        why = self.bash(f"cd {self.wt} && bash {old}/scripts/heavy.sh 'npm test'")
        self.assertIsNotNone(why)
        self.assertIn("0.12.12", why)
        self.assertIn(SCRIPTS.replace("\\", "/") + "/heavy.sh", why)
        # ti-port: after a compaction the refused agent did not know where the
        # current paths were; the refusal names the file that keeps them.
        self.assertIn("rev-parse --absolute-git-dir)/bmad/scripts.env", why)
        self.assertIsNotNone(self.bash(f"bash /x/.claude/backups/bmad-batch-build-20261025-v070/skill/scripts/bg.sh wait . v"))
        self.assertIsNone(self.bash(f"bash {same}/scripts/heavy.sh 'npm test'"))
        self.assertIsNone(self.bash(f"bash '{SCRIPTS}/heavy.sh' 'npm test'"))
        # The 0.22.6 smoke run: a worker set its own bg.sh in a variable and
        # was refused it as "another copy, version unknown".
        self.assertIsNone(self.bash(f"B={SCRIPTS}/bg.sh; bash \"$B\" wait . v"))
        self.assertIsNotNone(self.bash(f"B={old}/scripts/bg.sh; bash \"$B\" wait . v"))
        # The enhancer self-tests its draft, whose VERSION may differ from the
        # loaded plugin's, and the source worktrees live under the store's src/.
        self.assertIsNone(self.bash(f"bash {old}/scripts/self-test.sh", agent="bmad-batch-build:bmad-batch-enhancer"))
        from unittest import mock
        store = tempfile.mkdtemp().replace("\\", "/")
        src = store + "/src/wt-2026-11-08-x/plugins/bmad-batch-build/skills/bmad-batch-build"
        os.makedirs(src + "/scripts")
        with open(src + "/VERSION", "w") as fh:
            fh.write("0.0.1\n")
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            self.assertIsNone(self.bash(f"bash {src}/scripts/self-test.sh"))

    def test_redirects_outside_the_worktree_are_denied(self):
        # sonar-zero-5: an implementer's log landed two levels above its worktree.
        # This test's repository sits in the temp folder, which is allowed, so
        # the guard is given another one.
        from unittest import mock
        other = tempfile.mkdtemp(dir=os.path.dirname(SCRIPTS))
        self.addCleanup(shutil.rmtree, other, True)
        # Not under /tmp either: the guard allows /tmp/ (Git Bash's temp folder),
        # which on Linux is where this test's repository itself sits. Nor next
        # to the skill's scripts: run from a worktree (.claude/worktrees/<x>/)
        # or from the enhancer's store worktree, that is an allowed place. The
        # guard reads only the path, so it need not exist.
        drive = os.path.splitdrive(SCRIPTS)[0]
        outside = f"{drive}/bmad-guard-outside-{os.getpid()}"
        # Its own run store too, so the user's store never decides the answer.
        patch = mock.patch.dict(os.environ, {"TEMP": other, "TMP": other, "TMPDIR": other,
                                             "BMAD_RUNS_DIR": os.path.join(other, "store")})
        patch.start()
        self.addCleanup(patch.stop)
        api = f"{self.wt}/api"
        self.assertIsNotNone(self.bash("npx vitest run > ../../scratchpad-s5-a.log 2>&1", cwd=api))
        self.assertIsNotNone(self.bash(f"echo x | tee {outside}/out.log", cwd=api))
        for cmd in ["npx vitest run > ../_bmad-output/run.log 2>&1", "echo x > /tmp/a.log",
                    "npm test 2>/dev/null", "echo x | tee coverage.txt", "awk '{if ($3>0) print}' f"]:
            self.assertIsNone(self.bash(cmd, cwd=api), cmd)

    def test_relative_rm_is_allowed_only_while_it_stays_in_the_worktree(self):
        # sonar-zero-5: `cd api && rm -rf ../_bmad-output/cov-u3c` was denied,
        # although the folder is inside the worktree.
        api = f"{self.wt}/api"
        self.assertIsNone(self.bash(f"cd {api} && rm -rf ../_bmad-output/cov-u3c", cwd=self.wt))
        self.assertIsNone(self.bash("rm -rf ../_bmad-output/cov", cwd=api))
        for cmd, cwd in [
            ("rm -rf ../../worktrees", api),       # leaves the worktree
            ("rm -rf ../..", api),
            ("rm -rf ..", api),                    # the worktree itself
            ("rm -rf ../*", api),
            ("rm -rf ../src", self.wt),            # from the worktree's top into .claude/worktrees
            ("rm -rf ../a.txt", f"{self.root}/sub"),  # the main checkout, not a worktree
        ]:
            self.assertIsNotNone(self.bash(cmd, cwd=cwd), (cmd, cwd))

    def test_the_work_of_a_unit_is_allowed(self):
        for cmd in [
            f"cd {self.wt} && git add -A && git commit -m 'feat: x'",
            f"git -C {self.wt} merge --no-ff feat/run-1-2 -m 'merge: two'",
            f"cd {self.wt} && git push -u origin HEAD",
            f"git -C {self.root} fetch origin main --quiet",
            f"git -C {self.root} status --porcelain",
            "az repos pr create --title x --source-branch feat/run-1",
            "az repos pr policy queue --id 5 --evaluation-id abc",
            "az repos pr policy list --id 5",
            "az pipelines runs list --branch refs/heads/main",
            "az devops invoke --area build --resource timeline --route-parameters buildId=1 --http-method GET",
            "gh run rerun 123 --failed",
            "gh pr checks 12 --json name,state",
            f"cd {self.wt} && rm -rf node_modules dist",
            "psql -c 'DROP DATABASE IF EXISTS hive_pb_run_1_test'",
        ]:
            self.assertIsNone(self.bash(cmd), cmd)

    def test_files_only_in_the_worktree(self):
        self.assertIsNotNone(self.hook("Write", {"file_path": os.path.join(self.root, "src", "x.ts")}))
        self.assertIsNotNone(self.hook("Edit", {"file_path": os.path.join(self.root, "AGENTS.md")}))
        self.assertIsNone(self.hook("Write", {"file_path": os.path.join(self.wt, "src", "x.ts")}))
        self.assertIsNone(self.hook("Write", {"file_path": os.path.join(tempfile.gettempdir(), "state.md")}))

    def test_other_sessions_are_left_alone(self):
        self.assertIsNone(self.bash("git push --force origin HEAD:main", agent=None, agent_id=None))
        self.assertIsNone(self.bash("gh pr merge 12", agent="Explore"))
        # A worker's reviewer (general-purpose) working inside a batch worktree is guarded.
        self.assertIsNotNone(self.bash("gh pr merge 12", agent="general-purpose", cwd=self.wt))

    def test_a_subagent_for_a_batch_worktree_names_its_model(self):
        # Build directly built every unit on the session's Opus: its subagents were
        # general-purpose with no model, so they inherited it (2026-11-26).
        main = {"agent": None, "agent_id": None}
        prompt = f"Implement unit 1 in {self.wt}. Spec: {self.wt}/_bmad-output/spec.md"
        for tool in ("Agent", "Task"):
            why = self.hook(tool, {"subagent_type": "general-purpose", "prompt": prompt}, **main)
            self.assertIn("names neither a run agent type nor a model", why)
            self.assertIn(self.wt, why)
        self.assertIsNotNone(self.hook("Agent", {"prompt": prompt}, **main))  # no type is general-purpose
        self.assertIsNotNone(self.hook("Agent", {"subagent_type": "Explore", "prompt": prompt}, **main))
        windows = prompt.replace("/", "\\")
        self.assertIsNotNone(self.hook("Agent", {"subagent_type": "general-purpose", "prompt": windows}, **main))
        # A subagent's own Agent call is checked the same way.
        self.assertIsNotNone(self.hook("Agent", {"subagent_type": "general-purpose", "prompt": prompt}))

    def test_build_directly_runs_the_units_on_the_run_agents(self):
        hooks = json.load(open(os.path.join(SKILL_DIR, "..", "..", "hooks", "hooks.json"), encoding="utf-8"))
        matcher = hooks["hooks"]["PreToolUse"][0]["matcher"].split("|")
        self.assertIn("Agent", matcher)
        self.assertIn("Task", matcher)
        skill = skill_file("references", "approval.md")
        direct = skill[skill.index("Building directly means:"):skill.index("Approving it still approves")]
        self.assertIn("`<agents>bmad-batch-worker` per unit, one at a time", direct)
        self.assertIn("Never build or review a unit in this session", direct)
        self.assertNotIn("in this session, in dependency order, with `bmad-build`", direct)

    def test_run_agents_and_named_models_may_work_on_a_batch_worktree(self):
        main = {"agent": None, "agent_id": None}
        prompt = f"Worktree: {self.wt}"
        for agent in ("bmad-batch-build:bmad-batch-worker", "bmad-batch-worker", "bmad-batch-build:haiku-implementer",
                      "bmad-batch-build:bmad-batch-planner", "bmad-batch-build:bmad-batch-synthesis"):
            self.assertIsNone(self.hook("Agent", {"subagent_type": agent, "prompt": prompt}, **main), agent)
        self.assertIsNone(self.hook("Agent", {"subagent_type": "general-purpose", "model": "sonnet",
                                              "prompt": prompt}, **main))
        # Not a prepared batch worktree, or no worktree at all: the call is not ours to check.
        other = os.path.join(self.root, ".claude", "worktrees", "not-a-batch").replace("\\", "/")
        self.assertIsNone(self.hook("Agent", {"subagent_type": "general-purpose", "prompt": f"Fix {other}"}, **main))
        self.assertIsNone(self.hook("Agent", {"subagent_type": "general-purpose", "prompt": "Explain foo"}, **main))
        self.assertIsNone(self.hook("Agent", {"subagent_type": "general-purpose"}, **main))

    def test_powershell_calls_are_read_like_bash(self):
        cmd = "bash -c 'cd " + self.wt + " && git push --force origin HEAD'"
        self.assertIsNotNone(self.hook("PowerShell", {"command": cmd}))
        self.assertIsNone(self.hook("PowerShell", {"command": "bash -c 'cd " + self.wt + " && git status'"}))

    def test_a_here_string_for_ps_bash_is_read_line_by_line(self):
        # SKILL.md's PowerShell form pipes the command to ps-bash.sh; the
        # wrapper must not hide it from the guard.
        def here(body):
            return "@'\r\n" + body + "\r\n'@ | bash \"C:/skill dir/scripts/ps-bash.sh\""
        for body in ("cd " + self.wt + " && git push --force origin HEAD", "gh pr merge 12 --squash",
                     "cd " + self.wt + "\r\ngit push origin HEAD:main"):
            self.assertIsNotNone(self.hook("PowerShell", {"command": here(body)}), body)
        self.assertIsNone(self.hook("PowerShell", {"command": here("cd " + self.wt + " && echo \"it's\" && git status")}))

    def test_the_planner_is_guarded_like_a_worker(self):
        planner = "bmad-batch-build:bmad-batch-planner"
        self.assertIsNotNone(self.bash(f"cd {self.wt} && git push --force origin HEAD", agent=planner))
        self.assertIsNotNone(self.bash(f"git -C {self.root} checkout -b x", agent=planner))

    def test_the_enhancer_never_pushes(self):
        self.assertIsNotNone(self.bash("git push origin enhance/x", agent="bmad-batch-build:bmad-batch-enhancer"))
        self.assertIsNone(self.bash("git push origin enhance/x", agent="bmad-batch-build:bmad-batch-synthesis"))


class CiStatus(unittest.TestCase):
    """After the PR opened, nothing watched its validation or the deploys:
    a red pipeline waited for the user to notice."""

    def setUp(self):
        self.ci = load("ci_status", "ci-status.py")
        self.root, git = git_repo({"a.txt": "a\n"})
        self.merge = subprocess.run(["git", "-C", self.root, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        subprocess.run(git + ["remote", "add", "origin", "https://org@dev.azure.com/org/Proj/_git/Repo"], check=True)

    def fake(self, replies):
        def cli(*args, root):
            for key, out in replies.items():
                if " ".join(args).startswith(key):
                    return json.dumps(out) if not isinstance(out, str) else out
            raise AssertionError("unexpected call: " + " ".join(args))
        self.ci.cli = cli

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.ci.main([*args, "--root", self.root])
        return rc, out.getvalue()

    def timeline(self, stage, result="failed"):
        return {"records": [
            {"id": "s", "type": "Stage", "name": stage, "result": result},
            {"id": "t", "parentId": "s", "type": "Task", "name": "Run tests", "result": result, "log": {"id": 7},
             "issues": [{"message": "Bash exited with code '1'."}]}]}

    def policy(self, status, build=11):
        return [{"status": status, "evaluationId": "e1", "configuration": {"type": {"displayName": "Build"},
                 "settings": {"displayName": "PR Validation"}}, "context": {"buildId": build}},
                {"status": "approved", "configuration": {"type": {"displayName": "Minimum number of reviewers"}}}]

    def test_a_red_pr_check_comes_with_its_log(self):
        self.fake({"az repos pr policy list": self.policy("rejected"),
                   "az devops invoke --org https://dev.azure.com/org --area build --resource timeline": self.timeline("Unit tests"),
                   "az devops invoke --org https://dev.azure.com/org --area build --resource logs":
                       {"value": ["step 1", "##[error]expected 2, got 3", "done"]}})
        rc, out = self.run_main("pr", "5")
        self.assertEqual(rc, 1, out)
        self.assertIn("CI red PR 5: 1 fail", out)
        log = out.split("LOG PR Validation: ")[1].strip()
        with open(log, encoding="utf-8") as f:
            self.assertIn("##[error]expected 2, got 3", f.read())
        self.assertTrue(log.replace("\\", "/").startswith(self.root + "/.git"), log)

    def test_a_red_check_names_the_failed_tests(self):
        # sonar-zero-5: the step log ended in vitest's junit tail, which names
        # no failing test; synthesis fetched the results with az devops invoke.
        tl = self.timeline("Unit tests")
        tl["records"].append({"id": "p", "parentId": "s", "type": "Task", "name": "Publish API test results",
                              "result": "succeeded", "log": {"id": 9}})
        logs = {"7": {"value": ["junit tail"]}, "9": {"value": ["Publishing test results to test run '77'.",
                                                                "TestResults To Publish 10, Test run id:77"]}}
        self.fake({"az repos pr policy list": self.policy("rejected", build=1564),
                   "az devops invoke --org https://dev.azure.com/org --area build --resource timeline": tl,
                   "az devops invoke --org https://dev.azure.com/org --area build --resource logs --route-parameters project=Proj buildId=1564 logId=7": logs["7"],
                   "az devops invoke --org https://dev.azure.com/org --area build --resource logs --route-parameters project=Proj buildId=1564 logId=9": logs["9"],
                   "az devops invoke --org https://dev.azure.com/org --area test --resource results --route-parameters project=Proj runId=77": {"value": [
                       {"automatedTestName": "kills the step after its timeout", "automatedTestStorage": "test/verifier-runner.spec.ts",
                        "errorMessage": "expected 3 to be 2", "stackTrace": "at verifier-runner.spec.ts:88"}]}})
        rc, out = self.run_main("pr", "5")
        self.assertEqual(rc, 1, out)
        with open(out.split("LOG PR Validation: ")[1].strip(), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("FAILED test/verifier-runner.spec.ts: kills the step after its timeout", text)
        self.assertIn("expected 3 to be 2", text)
        self.assertLess(text.index("failed tests"), text.index("junit tail"))

    def test_a_failure_under_an_ignored_stage_passes(self):
        self.fake({"az repos pr policy list": self.policy("rejected"),
                   "az devops invoke --org https://dev.azure.com/org --area build --resource timeline": self.timeline("Acceptance")})
        rc, out = self.run_main("pr", "5", "--ignore", "Acceptance")
        self.assertEqual(rc, 0, out)
        self.assertIn("CI green", out)

    def test_pending_and_approval(self):
        self.fake({"az repos pr policy list": self.policy("running")})
        self.assertEqual(self.run_main("pr", "5")[0], 2)
        self.fake({"az repos pr show": {"status": "completed", "lastMergeCommit": {"commitId": self.merge},
                                        "targetRefName": "refs/heads/main"},
                   "az pipelines runs list": [
                       {"id": 3, "definition": {"name": "BE Deployment"}, "status": "inProgress", "reason": "manual",
                        "sourceVersion": self.merge},
                       {"id": 2, "definition": {"name": "PR Validation"}, "status": "completed", "result": "failed",
                        "reason": "pullRequest", "sourceVersion": self.merge}],
                   "az devops invoke --org https://dev.azure.com/org --area build --resource timeline":
                       {"records": [{"id": "c", "type": "Checkpoint.Approval", "state": "inProgress"}]}})
        rc, out = self.run_main("deploy", "5")
        self.assertEqual(rc, 4, out)
        self.assertIn("CHECK approval BE Deployment", out)
        self.assertNotIn("PR Validation", out)  # PR runs are not deploys

    def test_deploys_wait_for_the_merge(self):
        self.fake({"az repos pr show": {"status": "active"}})
        rc, out = self.run_main("deploy", "5")
        self.assertEqual(rc, 0)
        self.assertIn("CI none", out)
        self.assertIn("not merged yet", out)

    def test_github_checks(self):
        subprocess.run(["git", "-C", self.root, "remote", "set-url", "origin", "https://github.com/o/r.git"], check=True)
        self.fake({"gh pr checks": [{"name": "test", "workflow": "CI", "state": "FAILURE", "bucket": "fail",
                                     "link": "https://github.com/o/r/actions/runs/42/job/7"},
                                    {"name": "lint", "workflow": "CI", "state": "SUCCESS", "bucket": "pass", "link": ""}],
                   "gh run view 42 --log-failed": "test\tError: expected true\n"})
        rc, out = self.run_main("pr", "9")
        self.assertEqual(rc, 1, out)
        self.assertIn("CHECK fail CI / test", out)
        self.assertIn("LOG CI / test:", out)


class SplitPrs(unittest.TestCase):
    """bmad-batch-build-split: the verified integration branch is cut into
    one PR branch per unit, stacked by dependency, losing nothing."""

    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                                "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        self.env.start()
        self.split = load("split_prs", "split-prs.py")

    def tearDown(self):
        self.env.stop()

    def run_lane(self, unit2_touches_a=False):
        root, git = git_repo({"a.txt": "a\n"})

        def sha():
            return subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

        def commit(files, msg):
            for path, text in files.items():
                with open(os.path.join(root, path), "w", newline="\n") as f:
                    f.write(text)
            subprocess.run(git + ["add", "-A"], check=True)
            subprocess.run(git + ["commit", "-q", "-m", msg], check=True)

        subprocess.run(git + ["checkout", "-q", "-b", "feat/x"], check=True)
        r = {0: sha()}
        commit({"u1.txt": "v1\n", "a.txt": "a1\n"}, "unit 1")
        r[1] = sha()
        commit({"u2.txt": "two\n", **({"a.txt": "a2\n"} if unit2_touches_a else {})}, "unit 2")
        r[2] = sha()
        commit({"u1.txt": "v2\n", "u3.txt": "three\n"}, "unit 3")
        r[3] = sha()
        commit({"u2.txt": "two fixed\n", "gen.txt": "generated\n"}, "fix(merge): repair")
        units = [{"id": 1, "title": "one", "from": r[0], "to": r[1], "depends_on": []},
                 {"id": 2, "title": "two", "from": r[1], "to": r[2], "depends_on": []},
                 {"id": 3, "title": "three", "from": r[2], "to": r[3], "depends_on": [1]}]
        path = os.path.join(root, ".git", "split.json")
        with open(path, "w") as f:
            json.dump({"worktree": root, "ibranch": "feat/x", "base": r[0], "base_branch": "main",
                       "units": units}, f)
        return root, git, path

    def cut(self, path, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = self.split.main(["cut", path, *args])
        return rc, out.getvalue()

    def show(self, git, rev, path):
        r = subprocess.run(git + ["show", f"{rev}:{path}"], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def test_independent_and_stacked_units(self):
        root, git, path = self.run_lane()
        rc, out = self.cut(path)
        self.assertEqual(rc, 2, out)
        self.assertIn("UNOWNED gen.txt", out)
        rc, out = self.cut(path, "--assign", "gen.txt=2", "--footer", "Co-Authored-By: t <t@t>")
        self.assertEqual(rc, 0, out)
        self.assertIn("PR 1 feat/x-pr1 -> main", out)
        self.assertIn("PR 3 feat/x-pr3 -> feat/x-pr1", out)
        self.assertIn("PR 2 feat/x-pr2 -> main", out)
        self.assertIn("STACKS: 1 -> 3 | 2", out)
        self.assertIn("CHECK ok", out)
        self.assertEqual(self.show(git, "feat/x-pr1", "u1.txt"), "v1\n")  # unit 1's own version
        self.assertIsNone(self.show(git, "feat/x-pr1", "u2.txt"))
        self.assertEqual(self.show(git, "feat/x-pr3", "u1.txt"), "v2\n")
        self.assertEqual(self.show(git, "feat/x-pr2", "u2.txt"), "two fixed\n")  # the repair goes with its unit
        self.assertEqual(self.show(git, "feat/x-pr2", "gen.txt"), "generated\n")
        self.assertEqual(self.show(git, "feat/x-pr2", "a.txt"), "a\n")
        head = subprocess.run(git + ["rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True).stdout
        self.assertEqual(head.strip(), "feat/x")
        msg = subprocess.run(git + ["log", "-1", "--format=%B", "feat/x-pr3"], capture_output=True, text=True).stdout
        self.assertTrue(msg.startswith("feat: three"), msg)
        self.assertIn("Co-Authored-By: t <t@t>", msg)
        with open(path) as f:
            saved = json.load(f)
        self.assertEqual({u["id"]: u["target"] for u in saved["units"]}, {1: "main", 2: "main", 3: "feat/x-pr1"})
        rc, out = self.cut(path, "--assign", "gen.txt=2")
        self.assertEqual(rc, 3, out)  # never rebuilt silently
        rc, out = self.cut(path, "--assign", "gen.txt=2", "--replace")
        self.assertEqual(rc, 0, out)

    def test_a_shared_file_joins_the_stacks(self):
        root, git, path = self.run_lane(unit2_touches_a=True)
        rc, out = self.cut(path, "--assign", "gen.txt=2")
        self.assertEqual(rc, 0, out)
        self.assertIn("STACKS: 1 -> 2 -> 3", out)
        self.assertIn("PR 2 feat/x-pr2 -> feat/x-pr1", out)
        self.assertEqual(self.show(git, "feat/x-pr1", "a.txt"), "a1\n")
        self.assertEqual(self.show(git, "feat/x-pr2", "a.txt"), "a2\n")

    def test_a_dependent_of_a_left_out_unit_is_refused(self):
        root, git, path = self.run_lane()
        with open(path) as f:
            data = json.load(f)
        data["left_out"] = [1]
        with open(path, "w") as f:
            json.dump(data, f)
        rc, _ = self.cut(path, "--assign", "gen.txt=2")
        self.assertEqual(rc, 2)

    def describe(self, path, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = self.split.main(["describe", path, *args])
        return rc, out.getvalue()

    def test_describe_writes_the_ac_split_stack_size_and_review(self):
        # review-workspace-pr-size: most first-round findings on its 23 PRs were
        # an AC claimed as met where only part of it was, the stack and the size.
        root, git, path = self.run_lane()
        self.assertEqual(self.cut(path, "--assign", "gen.txt=2")[0], 0)
        self.assertEqual({u["id"]: u["files"] for u in json.load(open(path))["units"]},
                         {1: ["a.txt", "u1.txt"], 2: ["gen.txt", "u2.txt"], 3: ["u1.txt", "u3.txt"]})
        d = tempfile.mkdtemp()
        intake = os.path.join(d, "x-intake.md")
        with open(intake, "w", encoding="utf-8") as f:
            f.write("# Intake: x\n\n## Goal\ng\n\n## Acceptance criteria\n- AC-1: Given a When b Then c\n"
                    "- AC-2: Given two\n- AC-3: Given three\n\n## Units\n"
                    "- U1 one | size S | risk low | depends on: - | touches: u1.txt | ACs: AC-1\n"
                    "- U2 two | size S | risk low | depends on: - | touches: u2.txt | ACs: AC-2\n"
                    "- U3 three | size S | risk low | depends on: U1 | touches: u3.txt | ACs: AC-1, AC-3\n")
        review = os.path.join(d, "x-review.txt")
        with open(review, "w", encoding="utf-8") as f:
            f.write("# round 1\nF1 open major gen.txt:1 | gen is wrong | regenerate\n"
                    "F2 fixed minor u3.txt:1 | off by one | +1\nF3 open suggestion pr:1 | vague title | name it\n"
                    "F4 rejected major u2.txt:1 | not a bug | -\n")
        owners = os.path.join(d, "owners.json")
        with open(owners, "w") as f:
            json.dump({"u2.txt": 2}, f)  # gen.txt has no owner before the cut; the cut's files give it unit 2
        out = os.path.join(d, "desc")
        rc, printed = self.describe(path, "--intake", intake, "--out", out, "--budget", "2", "--review", review,
                                    "--owners", owners, "--reviewed-at", "abcdef1234")
        self.assertEqual(rc, 0, printed)
        self.assertIn(f"DESCRIBE U3 {os.path.join(out, 'pr3.md')}", printed)
        pr1, pr2, pr3 = (open(os.path.join(out, f"pr{i}.md"), encoding="utf-8").read() for i in (1, 2, 3))
        self.assertIn("- AC-1 (part here; rest in U3 (`feat/x-pr3`)): Given a When b Then c", pr1)
        self.assertIn("- AC-3 (here): Given three", pr3)
        self.assertIn("Part 2 of 2: merge after U1 (`feat/x-pr1`). Merge order: U1 (`feat/x-pr1`) -> "
                      "U3 (`feat/x-pr3`).", pr3)
        self.assertIn("1 of 1: into `main`, nothing stacked on it.", pr2)
        self.assertIn("3 changed lines in 2 files", pr3)  # against the PR below it, not the base
        self.assertIn("Over the 2-line budget", pr3)
        self.assertNotIn("Over the", pr2)  # 2 lines is not over 2
        self.assertIn("score 88/100 (open: 1 major; fixed 0)", pr2)
        self.assertIn("| F1 | major | `gen.txt:1` | gen is wrong | regenerate | open |", pr2)
        self.assertNotIn("F4", pr2)  # a rejected finding is not shown
        self.assertIn("score 100/100 (open: none; fixed 1)", pr3)
        self.assertIn("score 99/100", pr1)
        self.assertIn("at `abcdef12`", pr1)
        rc, _ = self.describe(path, "--intake", intake, "--out", out, "--pr-ids", "1=930,U3=!934")
        self.assertEqual(rc, 0)
        pr3 = open(os.path.join(out, "pr3.md"), encoding="utf-8").read()
        self.assertIn("Merge order: U1 (!930) -> U3 (!934).", pr3)
        self.assertNotIn("## Review", pr3)
        self.assertEqual(self.describe(path, "--intake", intake, "--out", out, "--pr-ids", "x=1")[0], 2)
        self.assertEqual(self.describe(path, "--intake", intake, "--out", out, "--review", review)[0], 2)

    def test_describe_refuses_a_split_that_was_not_cut(self):
        root, git, path = self.run_lane()
        intake = os.path.join(tempfile.mkdtemp(), "i.md")
        with open(intake, "w") as f:
            f.write("## Units\n")
        self.assertEqual(self.describe(path, "--intake", intake, "--out", tempfile.mkdtemp())[0], 2)

    def test_stacks_from_the_plan(self):
        plan = os.path.join(tempfile.mkdtemp(), "plan.json")
        with open(plan, "w") as f:
            json.dump({"units": [unit(1), unit(2), unit(3, deps=[1, 2]), unit(4)]}, f)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.split.main(["stacks", plan])
        self.assertIn("PR 3 -> on 2", out.getvalue())
        self.assertIn("PRS: 4 PRs in 2 stacks: 1 -> 2 -> 3 | 4", out.getvalue())


class TicketsUnitPr(unittest.TestCase):
    """One PR per unit closes only its own task, and never the story."""

    PLAN = {"stories": [{"key": "s1", "id": 10}],
            "tasks": [{"unit": 1, "story": "s1", "id": 11}, {"unit": 2, "story": "s1", "id": 12}]}

    def test_ado(self):
        ado = load("ado_tickets", "ado_tickets.py")
        self.assertEqual(ado.link_targets(self.PLAN, {"1"}, unit_pr=True), ([], [11], True))
        self.assertEqual(ado.link_targets(self.PLAN, {"1"}), ([10], [11], False))
        self.assertEqual(ado.link_targets(self.PLAN, {"1", "2"}), ([10], [11, 12], True))

    def test_ado_story_with_other_open_tasks_is_not_closed(self):
        """A reused story with open tasks outside the run stays unlinked when
        close-on-complete is on (db-pool-error-handler, qa-postgres-b2s)."""
        ado = load("ado_tickets", "ado_tickets.py")
        skipped = []
        self.assertEqual(ado.link_targets(self.PLAN, {"1", "2"}, children=lambda s: {11, 12, 15},
                                          skipped=skipped), ([], [11, 12], True))
        self.assertEqual(skipped, [(10, [15])])
        self.assertEqual(ado.link_targets(self.PLAN, {"1", "2"}, children=lambda s: {11, 12}),
                         ([10], [11, 12], True))
        self.assertEqual(ado.link_targets(self.PLAN, {"1"}, children=lambda s: {11, 12, 15}),
                         ([10], [11], False))

        def fails(_):
            raise RuntimeError("az boards query failed")
        skipped = []
        self.assertEqual(ado.link_targets(self.PLAN, {"1", "2"}, children=fails, skipped=skipped)[0], [])
        self.assertEqual(skipped[0][0], 10)

    def test_link_pr_outside_a_checkout_uses_the_plan_org(self):
        ado = load("ado_tickets", "ado_tickets.py")
        ado.ORG, ado.PROJECT = "https://dev.azure.com/contoso", "P"
        plan = dict(self.PLAN)
        ado.plan_org(plan)
        self.assertEqual(plan["organization"], "https://dev.azure.com/contoso")
        ado.ORG = ado.PROJECT = None
        ado.plan_org(plan)
        self.assertEqual(ado.ORG, "https://dev.azure.com/contoso")

    def test_github(self):
        gh = load("gh_tickets", "gh_tickets.py")
        self.assertEqual(gh.work_items_line(self.PLAN, {"2"}, unit_pr=True),
                         ("Work items: Closes #12, Refs #10", ["12"], True))
        self.assertEqual(gh.work_items_line(self.PLAN, {"2"})[0], "Work items: Refs #10, Refs #12")
        self.assertEqual(gh.work_items_line(self.PLAN, {"1", "2"})[0],
                         "Work items: Closes #10, Closes #11, Closes #12")

affected = load("affected", "affected.py")


class Affected(unittest.TestCase):
    """What a change affects (affected.py): the selection verify.sh and the
    worker's test run share, with its one force-full list."""

    def test_force_full_inert_and_code_paths(self):
        for p in ("api/db/migrations/001.sql", "api/vitest.config.ts",
                  "tsconfig.base.json", "apps/tsconfig.json", "apps/bun.lock", "package-lock.json",
                  "api/test/global-cleanup.ts", "api/test/setup.ts", ".claude/bmad-batch-project.json",
                  "api/package.json"):
            self.assertEqual(affected.kind_of(p), "force", p)
        for p in ("README.md", "docs/a.png", "pipeline/pr.yml", ".github/workflows/ci.yaml", "scripts/x.sh"):
            self.assertEqual(affected.kind_of(p), "inert", p)
        for p in ("api/src/x.ts", "apps/src/page.tsx", "api/test/user.test.ts"):
            self.assertEqual(affected.kind_of(p), "code", p)
        # A shared package forces the full run through the project's hotspots,
        # never through a name in the script's own list.
        self.assertEqual(affected.kind_of("packages/shared/src/x.ts"), "code")
        self.assertEqual(affected.kind_of("packages/shared/src/x.ts", ["packages/shared/**"]), "force")

    ROWS = [("build-typecheck", ".", "check"), ("test", ".", "test"), ("apps", "apps", "check"),
            ("apps-test", "apps", "test"), ("ratchet-x", ".", "ratchet")]

    def picked(self, files, **kw):
        mode, out = affected.select(self.ROWS, files, separate=["apps", "infra"], **kw)
        return mode[0], [name for what, name, _, _ in out if what == "select"]

    def test_selection_follows_the_diff(self):
        self.assertEqual(self.picked(["README.md", "scripts/a.sh"]), ("diff", []))
        self.assertEqual(self.picked(["pipeline/pr.yml"]), ("diff", ["ratchet-x"]))
        self.assertEqual(self.picked(["api/src/a.ts"]), ("diff", ["build-typecheck", "test", "ratchet-x"]))
        self.assertEqual(self.picked(["apps/src/b.ts"]), ("diff", ["apps", "apps-test"]))
        self.assertEqual(self.picked(["apps/src/b.ts"], notest=True), ("diff", ["apps"]))
        self.assertEqual(self.picked(["apps/src/b.ts"], only=["test"]), ("diff", ["test"]))

    def test_force_full_and_no_diff(self):
        everything = [r[0] for r in self.ROWS]
        self.assertEqual(self.picked(["README.md", "packages/shared/a.ts"], force=["packages/shared/**"]),
                         ("full", everything))
        self.assertEqual(self.picked(["README.md"], full=True), ("full", everything))
        # No diff to read: everything (no folder is special).
        self.assertEqual(self.picked(None), ("nodiff", everything))

    def workspaces(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        files = {"package.json": '{"scripts": {"test": "npm -w api test"}}', "package-lock.json": "{}",
                 "api/package.json": '{"devDependencies": {"vitest": "2"}}',
                 "api/src/a.ts": "", "apps/package.json": '{"devDependencies": {"vitest": "2"}}', "apps/bun.lock": "", "apps/src/b.ts": "",
                 "apps/src/b.test.ts": "", "apps/src/__tests__/b.spec.tsx": "", "apps/src/c.ts": "",
                 "lib/package.json": "{}", "lib/x.ts": ""}
        for rel, text in files.items():
            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
            with open(os.path.join(root, rel), "w") as fh:
                fh.write(text)
        return root

    def test_a_unit_runs_only_its_affected_tests(self):
        root = self.workspaces()
        out = affected.tests(root, "abc123", ["api/src/a.ts", "apps/src/b.ts", "README.md"])
        cmds = [(d, c) for _, d, c, _ in out]
        self.assertEqual(cmds, [("api", "npx vitest run --changed abc123 --passWithNoTests --reporter=dot"),
                                ("apps", "bunx vitest run ./src/b.test.ts ./src/__tests__/b.spec.tsx")])
        # A source with no test beside it, and docs only: nothing to run.
        self.assertEqual(affected.tests(root, "abc123", ["apps/src/c.ts"])[0][0], "NONE")
        self.assertEqual(affected.tests(root, "abc123", ["docs/x.md"])[0][0], "NONE")

    def test_a_force_full_path_or_an_unknown_runner_runs_the_full_suite(self):
        root = self.workspaces()
        # The suite detect drafts, and apps/'s own (a bun package the root never reaches).
        full = [("RUN", ".", "npm run test"), ("RUN", "apps", "bun run test")]
        out = affected.tests(root, "abc123", ["api/src/a.ts", "packages/shared/index.ts"], force=["packages/shared/**"])
        self.assertEqual([o[:3] for o in out], full)
        self.assertIn("packages/shared/index.ts", out[0][3])
        self.assertEqual([o[:3] for o in affected.tests(root, "abc123", ["lib/x.ts"])], full)

    def test_db_probe(self):
        import socket
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        self.assertTrue(affected.db(root)[0])  # no database at all
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        with open(os.path.join(root, ".env"), "w") as fh:
            fh.write(f"DATABASE_URL=postgres://u:p@localhost:{port}/db\n")
        try:
            self.assertEqual(affected.db(root), (True, f"database: ok 127.0.0.1:{port}"))
        finally:
            srv.close()
        ok, msg = affected.db(root)
        self.assertFalse(ok)
        self.assertIn("DOWN", msg)



def lane_run(ratio, est=100, wait=0, workers=1, mode="lane"):
    """A recorded run whose active minutes are `ratio` times its estimate."""
    return {"project": "p", "mode": f"Mode: {mode} (≈{est} min; x)", "min_wall": round(ratio * est) + max(wait, 0),
            "min_user_wait": wait, "workers": workers}


class Scheduling(unittest.TestCase):
    """The RAM cap, the lane's synthesis term and the p80 from recorded runs."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", None)

    def test_the_cap_also_fits_the_ram(self):
        self.assertEqual(waves.cap_for(0, 99999, 3000), 4)          # RAM allows more than the CPU cap
        self.assertEqual(waves.cap_for(0, 9000, 3000), 2)           # (9000 - 2048) / 3000
        self.assertEqual(waves.cap_for(0, 1000, 3000), 1)           # never 0
        self.assertEqual(waves.cap_for(2, 99999, 3000), 2)          # other runs still count
        with mock.patch.dict(os.environ, {"BMAD_MEM_AVAILABLE_MB": "9000", "BMAD_UNIT_PEAK_MB": "3000"}):
            cap, why = waves.parallel_cap(0)
        self.assertEqual(cap, 2)
        self.assertIn("capped by RAM", why)
        self.assertIn("9000 MB", why)

    def test_the_cap_fits_the_subagent_limit(self):
        # A worker holds 5 slots at once (itself and four reviewers): the
        # default 20 allows 4 workers, and a lower limit allows fewer.
        self.assertEqual(waves.MAX_PARALLEL, 4)
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": "10", "BMAD_MEM_AVAILABLE_MB": "99999"}):
            self.assertEqual(waves.cap_for(0), 2)
            self.assertEqual(waves.cap_for(0, 99999, 3000), 2)
            self.assertEqual(waves.cap_for(1), 2)
            cap, why = waves.parallel_cap(0)
            self.assertEqual(cap, 2)
            self.assertIn("2 worker(s) within the subagent limit", why)
        for value in ("3", "x", "100"):  # never 0; unreadable is the default; more never lifts the CPU cap
            with mock.patch.dict(os.environ, {"CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS": value}):
                self.assertEqual(waves.cap_for(0), {"3": 1, "x": 4, "100": 4}[value], value)

    def test_the_unit_peak_is_a_default_until_suites_were_measured(self):
        d = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"BMAD_HEAVY_DIR": d}):
            os.environ.pop("BMAD_UNIT_PEAK_MB", None)
            self.assertEqual(waves.unit_peak_mb(), (waves.UNIT_PEAK_MB, "default"))
            with open(os.path.join(d, "peaks.test"), "w") as f:
                f.write("4000\n5000\n6000\n")
            self.assertEqual(waves.unit_peak_mb()[0], 6000)

    def test_the_plan_line_says_why_the_cap_is_what_it_is(self):
        d = tempfile.mkdtemp()
        path = os.path.join(d, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"units": [unit(i) for i in range(1, 5)]}, f)
        # HOME/USERPROFILE point at the empty temp dir so other_active_runs() sees no
        # session logs: otherwise live batch-build sessions on this machine change the
        # cap reason to "other active run(s)" and the test fails on machine state.
        env = dict(os.environ, BMAD_RUNS_DIR=d, BMAD_MEM_AVAILABLE_MB="8200", BMAD_UNIT_PEAK_MB="3000",
                   HOME=d, USERPROFILE=d)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), path, "--root", d],
                           capture_output=True, text=True, encoding="utf-8", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("parallel cap: 2 workers per wave (capped by RAM", r.stdout)

    def test_a_lane_total_includes_synthesis(self):
        units = [unit(1, "S"), unit(2, "S")]
        with_synth, without = waves.plan(units), waves.plan(units, synth=0)
        self.assertEqual(with_synth["lane"] - without["lane"], waves.SYNTH)
        self.assertEqual(with_synth["mode"], "lane")
        self.assertEqual(with_synth["estimate"], with_synth["lane"])
        # A parallel wave's MERGE already covers it: the parallel estimate is unchanged.
        three = [unit(1), unit(2), unit(3)]
        self.assertEqual(waves.plan(three)["parallel"], waves.plan(three, synth=0)["parallel"])

    def test_synthesis_minutes_come_from_recorded_runs(self):
        self.assertEqual(waves.synthesis_minutes([]), waves.SYNTH)
        rows = [{"workers": 2, "min_synthesis": m} for m in (20, 40, 90)] + [{"workers": 0, "min_synthesis": 900}]
        self.assertEqual(waves.synthesis_minutes(rows), 40)

    def test_the_p80_is_the_order_statistic(self):
        self.assertEqual(waves.order_stat(list(range(1, 11))), 9)    # ceil(11 x 0.8) = 9th of 10
        self.assertEqual(waves.order_stat([1, 2, 3, 4, 5]), 5)       # small n: the largest
        self.assertEqual(waves.order_stat(list(range(1, 21))), 17)   # ceil(21 x 0.8) = 17th

    def test_a_mode_needs_five_runs_before_its_own_p80(self):
        four = [lane_run(r) for r in (1.0, 1.5, 2.0, 4.0)]
        self.assertEqual(waves.mode_spread("lane", four, 1.6)[0], 1.6)
        five = four + [lane_run(1.2)]
        self.assertEqual(waves.mode_spread("lane", five, 1.6)[0], 4.0)
        self.assertEqual(waves.mode_spread("waves", five, 1.6)[0], 1.6)  # per mode
        self.assertEqual(waves.mode_spread("lane", five + [lane_run(9.0)] * 3, 1.6)[0], waves.SPREAD_CAP)

    def test_run_ratios_use_active_minutes_of_runs_with_workers(self):
        rows = [lane_run(2.0, wait=300), lane_run(9.0, workers=0), lane_run(1.0, wait=-36)]
        self.assertEqual(waves.run_ratios(rows), {"lane": [2.0, 1.0]})

    def test_accuracy_reports_whole_runs_per_mode(self):
        rows = [{"project": "p", "unit_minutes": [{"id": 1, "size": "M", "min": 100}]}] + \
               [lane_run(r) for r in (1, 2, 3, 4, 5)] + [lane_run(0.5, mode="waves"), lane_run(7, workers=0)]
        text = "\n".join(waves.accuracy(rows=rows))
        self.assertIn("whole runs: 6 with workers", text)
        self.assertIn("lane: n=5, median 3.00x, p80 5.00x", text)
        self.assertIn("waves: n=1, median 0.50x, p80 needs 5 runs", text)

    def test_the_plan_uses_the_mode_p80_and_budgets_cover_it(self):
        d = tempfile.mkdtemp()
        measured = {"project": "p", "unit_minutes": [{"id": i, "size": "M", "min": 100} for i in (1, 2, 3)]}
        write_jsonl(os.path.join(d, "runs.jsonl"), [measured] + [lane_run(r) for r in (1.0, 1.2, 1.5, 2.0, 3.0)])
        path = os.path.join(d, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"units": [unit(1), unit(2, deps=[1])]}, f)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), path, "--root", d,
                            "--project", "p"],
                           capture_output=True, text=True, encoding="utf-8", env=dict(os.environ, BMAD_RUNS_DIR=d))
        self.assertEqual(r.returncode, 0, r.stderr)
        saved = json.load(open(path, encoding="utf-8"))
        self.assertEqual(saved["mode"], "lane")
        self.assertEqual(saved["estimate_p80"], round(saved["estimate"] * 3.0))
        self.assertIn("order statistic of 5 lane run(s)", r.stdout)
        for e in saved["unit_estimates"].values():
            self.assertEqual(e["p80"], round(e["p50"] * 3.0))
            self.assertGreaterEqual(e["budget"], e["p80"] + 30)

    def test_a_budget_stays_past_the_p80(self):
        self.assertEqual(waves.budget(100), 200)
        self.assertEqual(waves.budget(100, 300), 330)
        self.assertEqual(waves.budget(100, 120), 200)

    def test_straggler_takes_a_budget_under_the_p80_as_the_p80(self):
        old = {"unit_estimates": {"1": {"p50": 100, "p80": 300, "budget": 200}}}
        self.assertEqual(straggler.check(old, {1: 250}), [])   # past the old budget, not past the p80
        self.assertEqual([lvl for lvl, _ in straggler.check(old, {1: 310})], ["straggler"])

    def test_cost_report_finds_the_plan_under_another_project(self):
        # --collect passed the session's folder (the home folder), not the
        # checkout the run was planned in, so the unit estimates were lost.
        cost = load("cost_report_any", "cost-report.py")
        run_dir = load("run_dir_any", "run_dir.py")
        store = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            folder = run_dir.run_dir(os.path.join(tempfile.mkdtemp(), "hive"), "s2", create=True)
            with open(os.path.join(folder, "s2-plan.json"), "w", encoding="utf-8") as f:
                json.dump({"units": [unit(1)], "unit_estimates": {"1": {"p50": 104, "p80": 176, "budget": 208}}}, f)
            got = cost.unit_minutes({"worker_spans": [{"unit": 1, "start": "a", "min": 45}]}, "s2",
                                    os.path.join(tempfile.mkdtemp(), "Quy"))
        self.assertEqual(got, [{"id": 1, "size": "M", "min": 45, "est": 104}])


class ReviewPack(unittest.TestCase):
    """The scored branch review: diffs cut per file and grouped for reviewers,
    and the score per PR (review-workspace-pr-size: reviewers ran `cat` on
    30 KB patches, and 23 PRs were reviewed again in four rounds)."""

    def setUp(self):
        self.pack = load("review_pack", "review-pack.py")

    def run_pack(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = self.pack.main(list(args))
        return rc, out.getvalue()

    def commit(self, root, git, files, msg):
        for path, text in files.items():
            full = os.path.join(root, path)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "wb" if isinstance(text, bytes) else "w", **({} if isinstance(text, bytes) else
                                                                           {"encoding": "utf-8", "newline": "\n"})) as f:
                f.write(text)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", msg], check=True)
        return subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def test_pack_groups_per_folder_and_leaves_out_noise(self):
        root, git = git_repo({"api/a.ts": "a\n", "web/b.tsx": "b\n"})
        base = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.commit(root, git, {"api/a.ts": "a\n1\n2\n", "api/c.ts": "c\n", "web/b.tsx": "b2\n",
                                "docs/é note.md": "x\n", "package-lock.json": "{}\n", "web/bun.lock": "l\n",
                                "_bmad-output/spec.md": "s\n", "web/logo.png": b"\x89PNG\x00\x01"}, "work")
        out = tempfile.mkdtemp()
        rc, printed = self.run_pack("pack", root, base, "--out", out, "--max-lines", "3")
        self.assertEqual(rc, 0, printed)
        self.assertIn("PACK 4 files, 6 lines, 2 groups, 4 excluded", printed)
        self.assertIn("GROUP 1 api: 2 files, 3 lines", printed)
        self.assertIn("GROUP 2 docs web: 2 files, 3 lines", printed)  # small folders share a group
        index = open(os.path.join(out, "index.md"), encoding="utf-8").read()
        for p in ("package-lock.json", "web/bun.lock", "_bmad-output/spec.md", "web/logo.png"):
            self.assertIn(f"- `{p}`", index)
        group = open(os.path.join(out, "group-2.md"), encoding="utf-8").read()
        self.assertIn("`docs/é note.md` (1 changed, docs)", group)  # not quoted as \303\251
        diff = re.search(r"`docs/é note.md`.*: (\S+\.diff)", group).group(1)
        self.assertIn("+x", open(diff, encoding="utf-8").read())
        self.assertEqual(json.load(open(os.path.join(out, "owners.json"), encoding="utf-8"))["api/a.ts"], None)
        self.assertEqual(self.run_pack("pack", root, base, "--out", out, "--max-lines", "0")[0], 2)
        rc, printed = self.run_pack("pack", root, base, "--out", out, "--max-lines", "100")
        self.assertIn("1 groups", printed)
        self.assertFalse(os.path.exists(os.path.join(out, "group-2.md")))  # the earlier pack's group is gone
        self.assertEqual(self.run_pack("pack", root, "no-such-rev", "--out", out)[0], 2)

    def test_pack_refuses_a_third_review_round(self):
        root, git = git_repo({"a.ts": "a\n"})
        base = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        self.commit(root, git, {"a.ts": "b\n"}, "work")
        parent = tempfile.mkdtemp()
        self.assertEqual(self.run_pack("pack", root, base, "--out", os.path.join(parent, "review-2"))[0], 0)
        for name in ("review-3", "review-3/", "review-12"):
            out = os.path.join(parent, name)
            self.assertEqual(self.run_pack("pack", root, base, "--out", out)[0], 2, name)
            self.assertFalse(os.path.exists(out), name)  # refused before anything is written

    def test_groups_keep_owners_whole_and_cut_a_big_one_by_file(self):
        g = self.pack.groups_of([("a", 5, 1), ("b", 5, 1), ("c", 1, 2), ("d", 2, 3), ("e", 2, 4)], 6)
        self.assertEqual([[f[0] for f in x] for x in g], [["a"], ["b"], ["c", "d", "e"]])
        g = self.pack.groups_of([("a", 2, 1), ("b", 2, 2), ("c", 2, 3)], 4)
        self.assertEqual([[f[0] for f in x] for x in g], [["a", "b"], ["c"]])

    def test_with_a_split_each_file_goes_to_the_last_unit_that_touched_it(self):
        root, git = git_repo({"x.txt": "x\n"})
        r0 = subprocess.run(git + ["rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        r1 = self.commit(root, git, {"x.txt": "x1\n", "one.txt": "1\n"}, "unit 1")
        r2 = self.commit(root, git, {"x.txt": "x2\n"}, "unit 2")
        self.commit(root, git, {"repair.txt": "r\n"}, "fix(merge): repair")
        split = os.path.join(root, ".git", "split.json")
        with open(split, "w") as f:
            json.dump({"units": [{"id": 2, "from": r1, "to": r2, "depends_on": [1]},
                                 {"id": 1, "from": r0, "to": r1, "depends_on": []}]}, f)
        out = tempfile.mkdtemp()
        rc, printed = self.run_pack("pack", root, r0, "--out", out, "--split", split)
        self.assertEqual(rc, 0, printed)
        self.assertEqual(json.load(open(os.path.join(out, "owners.json"))),
                         {"one.txt": 1, "x.txt": 2, "repair.txt": None})
        self.assertIn("GROUP 1 U1 U2 synthesis: 3 files", printed)

    def test_score_uses_the_review_pr_scale_per_unit(self):
        d = tempfile.mkdtemp()
        f = os.path.join(d, "r.txt")
        lines = ["# r1", "F1 open critical api/a.ts:3 | lost error | rethrow", "F2 open major api/a.ts:9-12 | x | y",
                 "F3 fixed major web/b.tsx:1 | x | y", "F4 rejected critical web/b.tsx:2 | no | -",
                 "F5 open minor pr:2 | AC claim | mark part", "F6 open minor run | story | close it",
                 "F7 open major other.ts:1 | unowned | fix"]
        lines += [f"S{i} open suggestion web/b.tsx:{i} | s | s" for i in range(7)]
        lines += ["F8 fixed minor docs/é note.md:2 | a path with a space | keep it whole"]
        open(f, "w").write("\n".join(lines) + "\n")
        owners = os.path.join(d, "o.json")
        json.dump({"api/a.ts": 1, "web/b.tsx": 2, "other.ts": None, "docs/é note.md": 2}, open(owners, "w"))
        rc, printed = self.run_pack("score", f, "--owners", owners, "--units", "1,U2,5")
        self.assertEqual(rc, 0, printed)
        self.assertIn("SCORE all 33 (open: 1 critical, 2 major, 2 minor, 7 suggestion; fixed 2)", printed)
        self.assertIn("SCORE U1 58 (open: 1 critical, 1 major; fixed 0)", printed)
        self.assertIn("SCORE U2 91 (open: 1 minor, 7 suggestion; fixed 2)", printed)  # suggestions capped at -5
        self.assertIn("SCORE U5 100 (open: none; fixed 0)", printed)
        rc, printed = self.run_pack("table", f, "--owners", owners, "--unit", "U5")
        self.assertEqual(printed.strip(), "none")
        rc, printed = self.run_pack("table", f, "--owners", owners, "--unit", "2")
        self.assertIn("| F8 | minor | `docs/é note.md:2` | a path with a space | keep it whole | fixed |", printed)
        self.assertNotIn("F4", printed)  # rejected
        open(f, "a").write("F9 maybe major a.ts:1 | x | y\n")
        self.assertEqual(self.run_pack("score", f, "--owners", owners)[0], 2)

    def test_rules_finds_the_newest_method_and_the_project_rules(self):
        cases = {"https://org@dev.azure.com/Contoso/My%20Proj/_git/web": "dev.azure.com__contoso__my%20proj__web",
                 "git@ssh.dev.azure.com:v3/contoso/proj/web": "dev.azure.com__contoso__proj__web",
                 "https://contoso.visualstudio.com/proj/_git/web": "dev.azure.com__contoso__proj__web",
                 "git@github.com:Contoso/web-app.git": "github.com__contoso__web-app",
                 "https://github.com/contoso/web-app": "github.com__contoso__web-app"}
        for url, want in cases.items():
            self.assertEqual(self.pack.repo_id(url), want, url)
        home = tempfile.mkdtemp()
        for v in ("0.9.1", "0.10.0"):
            p = os.path.join(home, ".claude", "plugins", "cache", "xt", "xt-dev-tools", v, "skills", "review-pr",
                             "references")
            os.makedirs(p)
            open(os.path.join(p, "review-method.md"), "w").write(v)
        rules = os.path.join(home, ".xt-skills", "review-pr", "projects")
        os.makedirs(rules)
        open(os.path.join(rules, "github.com__contoso__web-app.md"), "w").write("r")
        root, git = git_repo({"a": "a\n"})
        with mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}):
            _, printed = self.run_pack("rules", root)
            self.assertIn("RULES none", printed)  # no origin remote
            subprocess.run(git + ["remote", "add", "origin", "git@github.com:contoso/web-app.git"], check=True)
            _, printed = self.run_pack("rules", root)
        self.assertIn(os.path.join("0.10.0", "skills", "review-pr", "references", "review-method.md"), printed)
        self.assertIn("RULES " + os.path.join(rules, "github.com__contoso__web-app.md"), printed)


class PlanReview(unittest.TestCase):
    """The approval plan as an HTML page with C4 diagrams and comment boxes,
    and the local server that brings the user's comments and decision back."""

    def setUp(self):
        self.pr = load("plan_review", "plan-review.py")
        self.dir = tempfile.mkdtemp()
        self.intake = os.path.join(self.dir, "demo-intake.md")
        with open(self.intake, "w", encoding="utf-8") as f:
            f.write(INTAKE_MD.replace("- U1 Invoice total |", '- U1 Invoice total & "sum" <img src=x onerror=1 |')
                    .replace("touches: api/src/invoice.ts |", "touches: api/src/invoice.ts, api/src/dto.ts, web/x.tsx |"))

    def run_pr(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            rc = self.pr.main(list(args))
        return rc, out.getvalue()

    def test_render_draws_the_c4_blocks_and_the_units_and_has_comment_boxes(self):
        page = os.path.join(self.dir, "plan.html")
        rc, out = self.run_pr("render", self.intake, "--out", page)
        self.assertEqual(rc, 0, out)
        self.assertIn("(1 units, 1 ACs, 2 diagrams)", out)
        html_ = open(page, encoding="utf-8").read()
        self.assertIn("<figcaption>Invoices (C4Container)</figcaption>", html_)
        self.assertIn("n_api[&quot;&lt;b&gt;api&lt;/b&gt;&lt;br/&gt;&lt;small&gt;[Container: Node]", html_)
        self.assertIn('subgraph b0[&quot;api/&quot;]', html_)  # 2 of 3 files are in api/
        self.assertIn("3 files in api/, web/", html_)
        self.assertIn('<summary>C4 source</summary><pre>C4Container', html_)
        self.assertNotIn("<img src=x", html_)  # intake text is escaped, in the table and in the diagram
        self.assertIn("Invoice total &amp; &quot;sum&quot; &lt;img src=x onerror=1", html_)
        for target in ("U1", "AC-1", "section:Goal", "section:Architecture (C4)", "general"):
            self.assertIn(f'data-target="{target}"', html_)
        self.assertIn('KEY = "plan-review:demo"', html_)  # a JS string, not HTML-escaped
        self.assertEqual(self.pr.js_string("a</script>&"), '"a\\u003c/script\\u003e\\u0026"')
        self.assertNotIn('name="gate"', html_)
        self.assertNotIn('value="build-directly"', html_)
        note = os.path.join(self.dir, "note.txt")
        open(note, "w").write("U1 now owns `dto.ts`\n\n")
        plan = os.path.join(self.dir, "plan.json")
        json.dump({"advice": ["build directly"], "waves": [{"units": [1], "run": "lane"}],
                   "unit_estimates": {"1": {"p50": 42}}}, open(plan, "w"))
        self.assertEqual(self.run_pr("render", self.intake, "--out", page, "--gate", "--note", note, "--plan", plan)[0], 0)
        html_ = open(page, encoding="utf-8").read()
        self.assertIn('name="gate" value="Fix it, then leave it out" checked', html_)
        self.assertIn('value="build-directly" checked', html_)  # the advice puts it first
        self.assertIn("What changed since your comments", html_)
        self.assertIn("<code>dto.ts</code>", html_)
        self.assertIn('<span class="pill">≈42 min, wave 1 (lane)</span>', html_)

    def test_component_view_quotes_and_dependencies(self):
        units = [{"id": "U1", "title": 'say "hi"', "size": "S", "risk": "low", "deps": [], "touches": ["a/x"]},
                 {"id": "U2", "title": "t", "size": "M", "risk": "", "deps": [{"id": "U1", "reason": "r"}],
                  "touches": ["b/y", "b/z", "a/w"]}]
        v = self.pr.component_view("s", units)
        self.assertIn('n_u1["<b>U1 say #quot;hi#quot;</b><br/><small>[Component: S · low]</small><br/>1 file in a/"]'
                      ':::component', v)
        self.assertIn('<b>U2 t</b><br/><small>[Component: M]</small><br/>3 files in b/, a/', v)
        self.assertIn('n_u2 -->|"depends on"| n_u1', v)
        self.assertIn("class b0 boundary", v)
        self.assertTrue(v.startswith("flowchart TB"))
        many = [{"id": f"U{i}", "title": "t", "size": "S", "risk": "low", "touches": ["a/x"],
                 "deps": [{"id": "U1", "reason": ""}] if i > 1 else []} for i in range(1, 10)]
        v = self.pr.component_view("s", many)
        self.assertTrue(v.startswith("---\nconfig:\n  flowchart:\n    useMaxWidth: false\n---\nflowchart TB"))
        self.assertIn("n_u9 --> n_u1", v)  # no label clutter on a big view

    def test_c4_blocks_become_flowcharts_with_c4_shapes(self):
        # dast-gate-fixes: mermaid's C4 renderer drew edge labels over the boxes.
        src = """C4Container
  title Shop, "v2"
  %% a comment
  Person(u, "Buyer", "Buys, sometimes")
  System_Boundary(s, "Shop") {
    Container(web, "web", "React", "Shows <cart> | totals")
    ContainerDb(db, "Postgres", "SQL", "Orders", $tags="x")
  }
  System_Ext(pay, "Payments")
  Rel(u, web, "Uses", "HTTPS")
  Rel_Back(db, web, "Reads")
  BiRel(web, pay, "Charges")
  UpdateLayoutConfig($c4ShapeInRow="3")
"""
        flow, title = self.pr.c4_to_flowchart(src)
        self.assertEqual(title, 'Shop, "v2"')
        self.assertTrue(flow.startswith("flowchart TB\n"))
        self.assertIn('n_u(["<b>Buyer</b><br/><small>[Person]</small><br/>Buys, sometimes"]):::person', flow)
        self.assertIn('subgraph n_s["Shop"]', flow)
        self.assertIn('Shows #lt;cart#gt; #124; totals"]:::container', flow)
        self.assertIn('n_db[("<b>Postgres</b><br/><small>[Container: SQL]</small><br/>Orders")]:::container', flow)
        self.assertIn('n_pay["<b>Payments</b><br/><small>[External]</small>"]:::ext', flow)
        self.assertIn('n_u -->|"Uses #91;HTTPS#93;"| n_web', flow)
        self.assertIn('n_web -->|"Reads"| n_db', flow)  # Rel_Back points the other way
        self.assertIn('n_web <-->|"Charges"| n_pay', flow)
        self.assertIn("class n_s boundary", flow)
        self.assertEqual(flow.count("subgraph"), len(re.findall(r"^\s+end$", flow, re.M)))
        self.assertIsNone(self.pr.c4_to_flowchart("C4Context\ntitle empty\n"))
        self.assertIsNone(self.pr.c4_to_flowchart("flowchart LR\na-->b"))

    def test_unit_fields_become_labeled_rows(self):
        block = ("- U1 t | size S\n  kind bug\n  --apps\n  Now: it breaks\n    on two lines\n"
                 "  Unchanged behaviour:\n  - a stays\n  - b stays\n  Source: \"quote\"\n  branch x/y\n  ticket new Task")
        chips, fields = self.pr.unit_fields(block)
        self.assertEqual(chips, [("kind", "bug"), ("flag", "--apps"), ("branch", "x/y"), ("ticket", "new Task")])
        self.assertEqual(fields, [("Now", ["it breaks on two lines"]), ("Unchanged behaviour", ["a stays", "b stays"]),
                                  ("Source", ['"quote"'])])
        self.assertIn("<li>x</li><li>y</li><li>z</li>", self.pr.field_html("Unchanged behaviour", ["x; y; z"]))
        self.assertTrue(self.pr.field_html("Source", ["q"]).startswith('<details class="f">'))

    def serve(self, page, run=None, timeout="1"):
        result = os.path.join(self.dir, "review.json")
        box = {}

        def go():
            box["rc"], box["out"] = self.run_pr("serve", page, "--result", result, "--timeout-min", timeout,
                                                *(["--run", run] if run else []))

        t = threading.Thread(target=go)
        t.start()
        for _ in range(200):
            if os.path.exists(page + ".url"):
                break
            t.join(0.05)
        return t, box, result, open(page + ".url").read().strip()

    def post(self, url, data, token):
        import urllib.request, urllib.error
        base = url.split("/?", 1)[0]
        req = urllib.request.Request(base + "/submit", data=json.dumps(data).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **({"X-Plan-Token": token} if token else {})})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code

    def test_serve_takes_one_valid_review_with_the_token_and_exits(self):
        import urllib.request
        page = os.path.join(self.dir, "plan.html")
        self.run_pr("render", self.intake, "--out", page, "--gate")
        run = os.path.join(self.dir, "demo.md")
        t, box, result, url = self.serve(page, run)
        token = url.split("?t=", 1)[1]
        got = urllib.request.urlopen(url, timeout=5).read().decode()
        self.assertIn(f'var TOKEN = "{token}"', got)
        self.assertNotIn(self.pr.TOKEN, got)
        with open(page, "a", encoding="utf-8") as f:
            f.write("<!-- rendered again -->")
        self.assertIn("rendered again", urllib.request.urlopen(url, timeout=5).read().decode())  # no restart
        self.assertEqual(self.post(url, {"decision": "approve"}, None), 403)
        self.assertEqual(self.post(url, {"decision": "approve"}, "wrong"), 403)
        self.assertEqual(self.post(url, {"decision": "ship it"}, token), 400)
        self.assertEqual(self.post(url, {"decision": "adjust", "gate": "whatever"}, token), 400)
        self.assertFalse(os.path.exists(result))
        review = {"decision": "adjust", "gate": "Ask me",
                  "comments": [{"target": "U1", "text": "split it\nin two"}, {"target": "general", "text": "  "}]}
        self.assertEqual(self.post(url, review, token), 200)
        t.join(10)
        self.assertEqual(box["rc"], 0, box.get("out"))
        self.assertIn("DECISION adjust\nGATE Ask me\nCOMMENT U1: split it / in two", box["out"])
        saved = json.load(open(result, encoding="utf-8"))
        self.assertEqual(saved["comments"], [{"target": "U1", "text": "split it\nin two"}])  # blank ones dropped
        self.assertRegex(open(run).read(), r"PLAN-REVIEW \S+Z adjust 1 comments")
        rc, out = self.run_pr("show", result)
        self.assertEqual(out.splitlines()[0], "DECISION adjust")

    def test_serve_times_out_without_an_answer(self):
        page = os.path.join(self.dir, "plan.html")
        self.run_pr("render", self.intake, "--out", page)
        t, box, result, url = self.serve(page, timeout="0.002")
        t.join(10)
        self.assertEqual((box["rc"], box["out"].strip().splitlines()[-1]), (4, "TIMEOUT"))
        self.assertFalse(os.path.exists(result))


FILLED_INTAKE = {
    "Goal": "Show live counts on the dashboard.",
    "Non-goals": "- No new charts.",
    "Acceptance criteria": "- AC-1: Given a visit When the page loads Then the count shows\n"
                           "- AC-2: Given no visits When the page loads Then it shows 0",
    "Shared interfaces": "- GET /api/counts: none -> {total: number} | owner U1",
    "Units": "- U1 Counts endpoint | size M | risk med | depends on: - | touches: api/src/counts.ts, api/src/routes.ts"
             " | ACs: AC-1 | items: 3\n"
             "  kind change\n"
             "- U2 Counts widget | size S | risk low | depends on: U1 (imports the counts type) | touches: "
             "web/src/Counts.tsx | ACs: AC-1, AC-2 | items: 2",
    "Coupling map": "U2 needs U1's type, so it runs after it.",
    "Architecture (C4)": "```mermaid\nC4Container\ntitle Counts\nPerson(user, \"Visitor\")\n"
                         "Container(api, \"api\", \"Node\", \"gets GET /api/counts\")\n"
                         "Rel(user, api, \"reads counts\")\n```",
    "Verification scenarios": "- SC-1: Given HOLDOUT-SECRET-SCENARIO When it runs Then it passes",
}


class Intake(unittest.TestCase):
    def setUp(self):
        self.runs = tempfile.mkdtemp()
        self.addCleanup(self.cleanup)
        self.intake_mod = load("intake_mod", "intake.py")

    def cleanup(self):
        for dirpath, _, files in os.walk(self.runs):
            for f in files:
                os.chmod(os.path.join(dirpath, f), 0o666)
        shutil.rmtree(self.runs, ignore_errors=True)

    def run_intake(self, *args):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "intake.py"), *args],
                              capture_output=True, encoding="utf-8")

    def new(self, slug="demo", prompt="Add live counts.\n## Goal\nSOURCE-PROMPT-MARKER\n"):
        pf = os.path.join(self.runs, "prompt.txt")
        with open(pf, "w", encoding="utf-8") as f:
            f.write(prompt)
        r = self.run_intake("new", self.runs, slug, "--prompt-file", pf)
        self.assertEqual(r.returncode, 0, r.stderr)
        return os.path.join(self.runs, f"{slug}-intake.md")

    def fill(self, path, **over):
        """Fills the sections as the orchestrator would; the scenarios come
        from the writer's holdout file through scenarios-set."""
        text = open(path, encoding="utf-8").read()
        values = {**FILLED_INTAKE, **over}
        holdout = values.pop("Verification scenarios")
        for name, value in values.items():
            text = self.intake_mod.replace_body(text, name, value)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        with open(self.intake_mod.holdout_file(path), "w", encoding="utf-8") as f:
            f.write(holdout + "\n")
        r = self.run_intake("scenarios-set", path)
        self.assertEqual(r.returncode, 0, r.stderr)

    def ready(self):
        path = self.new()
        self.fill(path)
        self.assertEqual(self.run_intake("check", path).stdout.strip(), "READY")
        return path

    def test_new_keeps_the_prompt_verbatim_marks_the_run_and_refuses_to_overwrite(self):
        path = self.new()
        self.assertIn("Add live counts.\n## Goal\nSOURCE-PROMPT-MARKER\n", open(path, encoding="utf-8").read())
        self.assertRegex(open(os.path.join(self.runs, "demo.md"), encoding="utf-8").read(),
                         r"INTAKE start \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ")
        pf = os.path.join(self.runs, "prompt.txt")
        self.assertEqual(self.run_intake("new", self.runs, "demo", "--prompt-file", pf).returncode, 1)

    def test_the_architecture_needs_a_c4_diagram(self):
        # The approval page draws it; a plain mermaid flowchart or prose is not enough.
        path = self.new()
        self.fill(path, **{"Architecture (C4)": "```mermaid\nflowchart LR\na-->b\n```"})
        r = self.run_intake("check", path)
        self.assertEqual(r.returncode, 2)
        self.assertIn("MISSING: Architecture (C4) has no C4 diagram", r.stdout)
        self.fill(path, **{"Architecture (C4)": "```mermaid\n%% comment\nC4Context\nPerson(a, \"A\")\n```"})
        self.assertEqual(self.run_intake("check", path).stdout.strip(), "READY")

    def test_angle_brackets_inside_code_spans_are_not_placeholders(self):
        # qa-scan-gate-errors: an AC quoting `http://127.0.0.1:<port>/` was dropped as a placeholder,
        # so check said "U2 names AC-6, which is not under Acceptance criteria".
        path = self.new()
        self.fill(path, **{"Acceptance criteria": FILLED_INTAKE["Acceptance criteria"]
                           + "\n- AC-3: Given DAST When boot-ready is not `http://127.0.0.1:<port>/` Then a reason shows"},
                  Units=FILLED_INTAKE["Units"].replace("ACs: AC-1, AC-2", "ACs: AC-1, AC-2, AC-3"))
        r = self.run_intake("check", path)
        self.assertEqual(r.stdout.strip(), "READY", r.stdout)
        # A bare placeholder outside backticks still counts as unfilled.
        self.fill(path, **{"Acceptance criteria": "- AC-1: <testable, one behaviour>"})
        self.assertEqual(self.run_intake("check", path).returncode, 2)

    def test_readiness_stops_a_vague_intake_with_missing_lines(self):
        path = self.new()
        r = self.run_intake("check", path)
        self.assertEqual(r.returncode, 2)
        lines = r.stdout.splitlines()
        self.assertEqual(lines[0], "NOT READY")
        self.assertTrue(any("Goal" in ln for ln in lines[1:]))
        self.assertTrue(any("no unit" in ln for ln in lines[1:]))
        self.assertTrue(all(ln.startswith("MISSING: ") for ln in lines[1:]))
        # A half-filled one names each gap.
        self.fill(path, Units="- U1 Endpoint | size M | risk <low/med/high> | depends on: U7 | touches: a.ts | ACs: AC-9",
                  **{"Shared interfaces": "- GET /x: a -> b"})
        out = self.run_intake("check", path).stdout
        for want in ("U1 has no risk", "U1 names AC-9", "U1 depends on U7", "GET /x has no owner unit"):
            self.assertIn(want, out)
        self.assertEqual(self.run_intake("freeze", path).returncode, 2)
        self.assertEqual(self.run_intake("to-plan", path, os.path.join(self.runs, "demo-plan.json")).returncode, 2)

    def test_a_question_timeout_applies_the_default_into_assumptions(self):
        path = self.ready()
        r = self.run_intake("asked", path, "--count", "3")
        self.assertEqual(r.returncode, 0)
        r = self.run_intake("defaults", path, "--question", "Migration", "--took", "Edit in place")
        self.assertEqual(r.returncode, 0, r.stderr)
        text = open(path, encoding="utf-8").read()
        assumptions = self.intake_mod.body(text, "Assumptions and defaults applied")
        self.assertEqual(assumptions, "- TIMEOUT: Migration: took Edit in place")
        run = open(os.path.join(self.runs, "demo.md"), encoding="utf-8").read()
        self.assertRegex(run, r"INTAKE questions 3 \d{4}-")
        self.assertIn("TIMEOUT: Migration: took Edit in place", run)
        self.assertEqual(self.run_intake("check", path).returncode, 0)

    def test_freeze_verify_amend_and_a_second_freeze(self):
        path = self.ready()
        self.assertEqual(self.run_intake("verify", path).stdout.strip(), "NOT FROZEN")
        self.assertEqual(self.run_intake("verify", path).returncode, 3)
        self.assertEqual(self.run_intake("amend", path, "--reason", "r", "--text", "t").returncode, 1)
        r = self.run_intake("freeze", path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("INTAKE approved", open(os.path.join(self.runs, "demo.md"), encoding="utf-8").read())
        self.assertFalse(os.access(path, os.W_OK))
        self.assertEqual(self.run_intake("verify", path).stdout.strip(), "FROZEN ok")
        # amend lands under Changes after approval and keeps the hash.
        r = self.run_intake("amend", path, "--reason", "user asked", "--text", "U2 also shows a spinner")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.access(path, os.W_OK))
        text = open(path, encoding="utf-8").read()
        changes = self.intake_mod.body(text, "Changes after approval")
        self.assertRegex(changes, r"^- \d{4}-\S+ U2 also shows a spinner \(reason: user asked\)$")
        self.assertEqual(self.run_intake("verify", path).stdout.strip(), "FROZEN ok")
        # Before freeze only.
        self.assertEqual(self.run_intake("defaults", path, "--question", "q", "--took", "o").returncode, 1)
        self.assertEqual(self.run_intake("set-mode", path, "Mode: lane", "--reason", "r").returncode, 1)
        self.assertEqual(self.run_intake("freeze", path).returncode, 1)
        # A direct edit of the frozen part is caught.
        os.chmod(path, 0o666)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text.replace("Show live counts", "Show live and past counts"))
        r = self.run_intake("verify", path)
        self.assertEqual((r.returncode, r.stdout.strip()), (1, "FROZEN changed"))

    def test_iface_add_and_show_with_concurrent_appends(self):
        f = os.path.join(self.runs, "demo-interface-changes.md")
        r = self.run_intake("iface", "show", f)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "none"))
        r = self.run_intake("iface", "add", f, "--unit", "1", "--iface", "GET /api/counts",
                            "--change", "{total} -> {total, today}", "--reason", "the widget needs today")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout.strip(), r"^- \S+Z U1 GET /api/counts: \{total\} -> \{total, today\} "
                                           r"\(reason: the widget needs today\)$")
        loop = ("import subprocess, sys\n"
                "for i in range(15):\n"
                "    subprocess.run([sys.executable, sys.argv[1], 'iface', 'add', sys.argv[2], '--unit', sys.argv[3],"
                " '--iface', 'sym%d' % i, '--change', 'a -> b', '--reason', 'r'], check=True)\n")
        procs = [subprocess.Popen([sys.executable, "-c", loop, os.path.join(SCRIPTS, "intake.py"), f, u],
                                  stdout=subprocess.DEVNULL)
                 for u in ("U2", "3")]
        self.assertEqual([p.wait(timeout=240) for p in procs], [0, 0])
        lines = self.run_intake("iface", "show", f).stdout.splitlines()
        self.assertEqual(len(lines), 31)
        self.assertTrue(all(re.fullmatch(r"- \S+Z U\d .+: .+ \(reason: .+\)", ln) for ln in lines), lines)
        self.assertEqual(sum(" U2 " in ln for ln in lines), 15)
        self.assertEqual(sum(" U3 " in ln for ln in lines), 15)
        self.assertFalse(os.path.exists(f + ".lock"))

    def test_to_plan_carries_a_units_kind_line(self):
        path = self.new()
        self.fill(path, Units=FILLED_INTAKE["Units"].replace("  kind change\n", "  kind finding\n"))
        plan = os.path.join(self.runs, "demo-plan.json")
        with open(plan, "w", encoding="utf-8") as f:   # an earlier kind of a unit whose line is gone
            json.dump({"units": [{"id": "2", "kind": "bug"}]}, f)
        self.assertEqual(self.run_intake("to-plan", path, plan).returncode, 0)
        u1, u2 = json.load(open(plan, encoding="utf-8"))["units"]
        self.assertEqual(u1["kind"], "finding")
        self.assertNotIn("kind", u2)
        # "kind change" (or none) is not an estimator kind: plan-waves.py defaults it.
        self.fill(path)
        self.run_intake("to-plan", path, plan)
        self.assertNotIn("kind", json.load(open(plan, encoding="utf-8"))["units"][0])

    def test_to_plan_feeds_plan_waves_and_prints_set_mode(self):
        path = self.ready()
        plan = os.path.join(self.runs, "demo-plan.json")
        with open(plan, "w", encoding="utf-8") as f:
            json.dump({"units": [{"id": 1, "title": "old", "size": "S", "branch": "feat/demo-1"}], "keep": 1}, f)
        r = self.run_intake("to-plan", path, plan)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.load(open(plan, encoding="utf-8"))
        self.assertEqual(data["keep"], 1)
        u1, u2 = data["units"]
        self.assertEqual((u1["id"], u1["size"], u1["risk"], u1["branch"], u1["items"]), ("1", "M", "med", "feat/demo-1", 3))
        self.assertEqual(u1["files"], ["api/src/counts.ts", "api/src/routes.ts"])
        self.assertEqual(u2["depends_on"], [{"id": "1", "reason": "imports the counts type"}])
        self.assertEqual(u2["acs"], ["AC-1", "AC-2"])
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan-waves.py"), plan, "--max-parallel", "4"],
                           capture_output=True, encoding="utf-8",
                           env={**os.environ, "BMAD_RUNS_DIR": self.runs})
        self.assertEqual(r.returncode, 0, r.stderr)
        mode = [ln for ln in r.stdout.splitlines() if ln.startswith("Mode: ")]
        self.assertEqual(len(mode), 1)
        self.assertIn("2←1 (imports the counts type)", mode[0])
        cmd = [ln for ln in r.stdout.splitlines() if ln.startswith("Set mode: ")]
        self.assertEqual(len(cmd), 1)
        self.assertIn("intake.py set-mode ", cmd[0])
        self.assertIn(path.replace("\\", "/"), cmd[0])
        self.assertIn("'" + mode[0] + "' --reason 'plan-waves.py chose ", cmd[0])
        data = json.load(open(plan, encoding="utf-8"))
        self.assertEqual([u["id"] for u in data["units"]], [1, 2])
        self.assertEqual(data["units"][1]["depends_on"], [1])
        self.assertEqual(data["units"][1]["risk"], "low")
        self.assertEqual(data["units"][1]["acs"], ["AC-1", "AC-2"])
        self.assertIn("1", data["unit_estimates"])
        # The pasted command fills Mode decision.
        r = self.run_intake("set-mode", path, mode[0], "--reason", "chosen by plan-waves")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.intake_mod.body(open(path, encoding="utf-8").read(), "Mode decision"),
                         mode[0] + "\nReason: chosen by plan-waves")

    def test_plan_waves_takes_an_xl_unit_and_keeps_old_plans(self):
        units = waves.normalize([{"id": "U1", "title": "a", "size": "xl", "depends_on": []},
                                 {"id": 2, "title": "b", "size": "S", "depends_on": [1], "reason": "old"}])
        self.assertEqual([(u["id"], u["size"], u["depends_on"]) for u in units], [(1, "XL", []), (2, "S", [1])])
        self.assertEqual(units[1]["reason"], "old")
        self.assertEqual(est.unit_minutes(units[0], est.calibration(rows=[])), 160)
        self.assertTrue(any("XL" in s for s in waves.too_big(units)))

    def test_scenarios_come_only_from_the_scenario_writer(self):
        path = self.new()
        self.assertEqual(self.run_intake("scenarios", path).stdout.strip(), "none")  # the template has none
        self.fill(path)
        self.assertRegex(open(os.path.join(self.runs, "demo.md"), encoding="utf-8").read(), r"INTAKE scenarios 1 \d{4}-")
        self.assertIn("HOLDOUT-SECRET-SCENARIO", self.run_intake("scenarios", path).stdout)
        holdout = self.intake_mod.holdout_file(path)
        self.assertEqual(holdout, os.path.join(os.path.abspath(self.runs), "demo-holdout.md"))
        # A scenario the orchestrator writes or edits by hand is caught.
        text = open(path, encoding="utf-8").read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(self.intake_mod.replace_body(text, "Verification scenarios", "- SC-1: Given my reading Then it passes"))
        r = self.run_intake("check", path)
        self.assertEqual(r.returncode, 2)
        self.assertIn("MISSING: Verification scenarios differ from the scenario writer's demo-holdout.md", r.stdout)
        self.assertEqual(self.run_intake("freeze", path).returncode, 2)
        # No writer output at all, or output with no scenario.
        os.remove(holdout)
        self.assertIn("no holdout scenarios from the scenario writer (demo-holdout.md)", self.run_intake("check", path).stdout)
        self.assertEqual(self.run_intake("scenarios-set", path).returncode, 1)
        with open(holdout, "w", encoding="utf-8") as f:
            f.write("I could not find any behaviour.\n")
        self.assertIn("demo-holdout.md has no SC-<n> line", self.run_intake("check", path).stdout)
        self.assertEqual(self.run_intake("scenarios-set", path).returncode, 1)
        # The writer's file again: READY, frozen, and closed to scenarios-set.
        with open(holdout, "w", encoding="utf-8") as f:
            f.write("- SC-1: Given a visit When the page loads Then the count shows\n  ambiguous: per day\n")
        self.assertEqual(self.run_intake("scenarios-set", path).stdout.strip(), "SCENARIOS 1")
        self.assertEqual(self.run_intake("check", path).stdout.strip(), "READY")
        self.assertEqual(self.run_intake("freeze", path).returncode, 0)
        self.assertEqual(self.run_intake("scenarios-set", path).returncode, 1)
        self.assertEqual(self.run_intake("verify", path).stdout.strip(), "FROZEN ok")

    def test_unit_prints_the_worker_view_without_scenarios_or_prompt(self):
        path = self.ready()
        r = self.run_intake("unit", path, "U2")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        for want in ("Show live counts", "No new charts", "GET /api/counts", "U2 Counts widget",
                     "AC-1: Given a visit", "AC-2: Given no visits"):
            self.assertIn(want, out)
        for never in ("HOLDOUT-SECRET-SCENARIO", "SC-1", "SOURCE-PROMPT-MARKER", "Add live counts"):
            self.assertNotIn(never, out)
        self.assertNotIn("AC-2", self.run_intake("unit", path, "1").stdout)
        self.assertEqual(self.run_intake("unit", path, "U9").returncode, 1)
        self.assertIn("HOLDOUT-SECRET-SCENARIO", self.run_intake("scenarios", path).stdout)


INTAKE_SPEC = """# spec

## Review Triage Log

### 2026-10-26 — Review pass
- findings: high 1, medium 2
  - `[medium]` `patch` `[intent-alignment]` AC-2 not covered — fixed: test added.
  - `[low]` `reject` [intent-alignment] Not in the ACs.
  - `[low]` `[dismissed]` `[intent-alignment]` Already covered by AC-1.
  - `[medium]` `defer` [intent-alignment] Later story.
  - `[high]` `patch` `[edge-case]` Null from the API — fixed.
  - `[low]` `reject` (blind) Older row without a tag.

## Spec Change Log
- `[low]` `reject` [intent-alignment] Outside the triage log, not counted.
"""


class IntakeMetrics(unittest.TestCase):
    """The intake stage's fields on a run row (references/metrics.md): the
    question round and the approval split the user's questions and wait at
    the gate, the intent auditor's reject rate comes from tagged triage rows,
    and the holdout scenarios from <slug>-scenarios.json."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.store = os.path.join(self.dir, "store")
        self.root = os.path.join(self.dir, "repo")
        self.env = mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": self.store})
        self.env.start()
        self.session = os.path.join(self.dir, "s1.jsonl")
        subs = os.path.join(self.dir, "s1", "subagents")
        os.makedirs(subs)
        self.spec = os.path.join(self.dir, "spec-u1.md")
        with open(self.spec, "w", encoding="utf-8") as fh:
            fh.write(INTAKE_SPEC)
        self.cost = load("cost_report_intake", "cost-report.py")
        self.runs = self.cost.run_dir.run_dir(self.root, "gamma", create=True)
        write_jsonl(self.session, [
            {"type": "user", "timestamp": "2026-10-26T10:00:00Z",
             "message": {"content": "<command-name>/bmad-batch-build</command-name>"}},
            call(1, "Bash", {"command": 'python "D:/s/scripts/run_dir.py" gamma --root D:/repo'}, "2026-10-26T10:01:00Z"),
            call(2, "Write", {"file_path": f"{self.runs}/gamma.md", "content": "x"}, "2026-10-26T10:02:00Z"),
            # The question round (2 questions, 5 min), then the approval (1, 3 min).
            call(3, "AskUserQuestion", {"questions": [{"question": "a"}, {"question": "b"}]}, "2026-10-26T10:03:00Z"),
            result(3, "answered", "2026-10-26T10:08:00Z", error=False),
            call(4, "AskUserQuestion", {"questions": [{"question": "approve?"}]}, "2026-10-26T10:09:00Z"),
            result(4, "approved", "2026-10-26T10:12:00Z", error=False),
            call(5, "Bash", {"command": 'python "D:/s/scripts/intake.py" freeze D:/store/gamma-intake.md'},
                 "2026-10-26T10:13:00Z"),
            result(5, "frozen", "2026-10-26T10:13:00Z", error=False),
            call(6, "Agent", {"description": "Unit 1 worker", "prompt": "Project root: D:/repo/.claude/worktrees/gamma-1"},
                 "2026-10-26T10:14:00Z"),
            result(6, "Async agent launched", "2026-10-26T10:14:00Z", error=False),
            # After the gate: a nudge (6 min typed) and a blocker question (4 min).
            {"type": "user", "timestamp": "2026-10-26T10:20:00Z", "message": {"content": "go on"}},
            call(7, "AskUserQuestion", {"questions": [{"question": "blocked"}]}, "2026-10-26T10:30:00Z"),
            result(7, "skip it", "2026-10-26T10:34:00Z", error=False),
            call(8, "Agent", {"description": "gamma synthesis", "prompt": "merge"}, "2026-10-26T10:40:00Z"),
            result(8, "RESULT: pr", "2026-10-26T11:00:00Z", error=False),
        ])
        worker = os.path.join(subs, "agent-w1")
        write_jsonl(worker + ".jsonl", [
            {"type": "user", "timestamp": "2026-10-26T10:14:00Z",
             "message": {"content": "You are a Build Auto worker for one unit.\nUnit: 1"}},
            {"type": "assistant", "timestamp": "2026-10-26T10:38:00Z", "message": {"id": "w9", "content": [
                {"type": "text", "text": f"SPEC: {self.spec}\nSTATUS: done\n"}]}},
        ])
        json.dump({"agentType": "bmad-batch-worker", "toolUseId": "t6"}, open(worker + ".meta.json", "w"))
        self.run_file("INTAKE start 2026-10-26T10:02:30Z\nINTAKE questions 2 2026-10-26T10:03:00Z\n"
                      "INTAKE approved 2026-10-26T10:12:30Z\n")
        with open(os.path.join(self.runs, "gamma-intake.md"), "w", encoding="utf-8") as fh:
            fh.write("# Intake: gamma\n")
        with open(os.path.join(self.runs, "gamma-scenarios.json"), "w", encoding="utf-8") as fh:
            json.dump({"scenarios": [{"id": "SC-1", "result": "pass"}, {"id": "SC-2", "result": "fail"}],
                       "pass_rate": 0.5, "assert_edits": 1, "escapes": [{"unit": "U1", "what": "x"}]}, fh)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.dir, ignore_errors=True)

    def run_file(self, text):
        with open(os.path.join(self.runs, "gamma.md"), "w", encoding="utf-8") as fh:
            fh.write("# gamma\nMode: lane\n" + text)

    def row(self):
        with contextlib.redirect_stdout(io.StringIO()):
            row = self.cost.report([self.session], "gamma")[0]
        return self.cost.intake_facts(row, self.session, "gamma", self.root)

    def test_questions_and_wait_split_at_the_approval(self):
        r = self.row()
        self.assertTrue(r["intake"])
        self.assertEqual(r["intake_min"], 10)
        self.assertEqual((r["questions"], r["min_ask"], r["min_typed"]), (4, 12, 6))
        # The approval call, answered just before INTAKE approved, counts at the gate.
        self.assertEqual((r["questions_at_gate"], r["questions_after_gate"]), (3, 1))
        self.assertEqual((r["wait_min_gate"], r["wait_min_after_gate"]), (8, 10))
        self.assertEqual(r["wait_min_gate"] + r["wait_min_after_gate"], r["min_ask"] + r["min_typed"])

    def test_a_clock_that_is_off_falls_back_to_the_freeze_line(self):
        # The approval a day early (outside the run's span): by time, nothing
        # would be at the gate; by the order of the log, the first two calls are.
        for approved in ("2026-10-25T00:00:00Z", "2026-10-26T10:00:00"):
            self.run_file(f"INTAKE start 2026-10-26T10:02:30Z\n- INTAKE approved {approved}\n")
            r = self.row()
            self.assertEqual((r["questions_at_gate"], r["questions_after_gate"]), (3, 1), approved)
            self.assertEqual((r["wait_min_gate"], r["wait_min_after_gate"]), (8, 10), approved)
            self.assertIsNone(r["intake_min"])  # an approval before the start is no duration

    def test_scenarios_file(self):
        r = self.row()
        self.assertEqual((r["scenario_pass_rate"], r["assert_edits"], r["escape_count"]), (0.5, 1, 1))
        os.remove(os.path.join(self.runs, "gamma-scenarios.json"))
        r = self.row()
        self.assertEqual((r["scenario_pass_rate"], r["assert_edits"], r["escape_count"]), (None, None, None))

    def test_reject_rate_from_tagged_triage_rows(self):
        r = self.row()
        # 4 intent-alignment rows in the triage log: reject and dismissed are
        # rejected, patch and defer are not; the untagged (blind) row and the
        # row outside the log are not counted.
        self.assertEqual(r["layer_findings"], {"intent-alignment": {"total": 4, "rejected": 2},
                                               "edge-case": {"total": 1, "rejected": 0}})
        self.assertEqual(r["intent_auditor_reject_rate"], 0.5)
        self.assertEqual(r["fix_merge_commits"], 0)

    def test_a_run_without_intake_has_nulls(self):
        os.remove(os.path.join(self.runs, "gamma-intake.md"))
        os.remove(os.path.join(self.runs, "gamma-scenarios.json"))
        r = self.row()
        self.assertFalse(r["intake"])
        for k in ("intake_min", "questions_at_gate", "questions_after_gate", "wait_min_gate",
                  "wait_min_after_gate", "scenario_pass_rate", "assert_edits", "escape_count"):
            self.assertIsNone(r[k], k)
        # A spec without tagged rows has no rate.
        with open(self.spec, "w", encoding="utf-8") as fh:
            fh.write(SPEC.format(extra="", baseline="abc"))
        r = self.row()
        self.assertIsNone(r["intent_auditor_reject_rate"])
        self.assertIsNone(r["layer_findings"])

    def test_exported_and_summarised(self):
        r = self.row()
        r.update({"session": "s1", "slug": "gamma", "skill_version": "0.17.0", "turn_budget_hit": [],
                  "mtok_w1h_subagents": 1, "project": "repo"})
        old = dict(r, slug="old", intake=False, questions=2, min_user_wait=9,
                   **{k: None for k in self.cost.INTAKE_FIELDS})
        with open(os.path.join(self.store, "runs.jsonl"), "w", encoding="utf-8") as fh:
            fh.write(json.dumps(old) + "\n" + json.dumps(r) + "\n")
        m = load("metrics_intake", "metrics.py")
        run = [x for x in m.bundle()["runs"] if x["intake"]][0]
        self.assertEqual((run["questions_after_gate"], run["wait_min_gate"], run["intent_auditor_reject_rate"],
                          run["scenario_pass_rate"], run["escape_count"]), (1, 8, 0.5, 0.5, 1))
        summary = load("runs_summary_intake", "runs-summary.py")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            summary.main([])
        text = out.getvalue()
        self.assertIn("Intake, medians per run", text)
        with_line = next(line for line in text.splitlines() if line.startswith("with intake"))
        self.assertEqual(with_line.split()[2:9], ["1", "10m", "3", "1", "8m", "10m", "50%"])
        without = next(line for line in text.splitlines() if line.startswith("without"))
        self.assertIn("2*", without)
        self.assertIn("9m*", without)


# A minimal intake in the contract's format (references: intake-contract,
# 0.17.0). Parsers key on the ## headings.
INTAKE_MD = """# Intake: demo

## Source prompt
Add a total to the invoice API.

## Goal
Invoices return their total.

## Non-goals
- Currency conversion.

## Acceptance criteria
- AC-1: Given an invoice with two lines, When it is fetched, Then total is their sum.

## Shared interfaces
- InvoiceDto: {id, lines} -> {id, lines, total} | owner U1

## Units
- U1 Invoice total | size M | risk med | depends on: - | touches: api/src/invoice.ts | ACs: AC-1 | items: 2

## Coupling map
U1 alone.

## Architecture (C4)
```mermaid
C4Container
title Invoices
Container(api, "api", "Node", "adds total to InvoiceDto")
```

## Mode decision
parallel: one unit

## Verification scenarios
- SC-1: Given an invoice with lines 2 and 3, When GET /invoices/1, Then total is 5.

## Assumptions and defaults applied
- none

## Open risks
- none

## Changes after approval
"""
INTAKE_PY = os.path.join(SCRIPTS, "intake.py")


def write_intake(d=None):
    """INTAKE_MD with the scenario writer's holdout file beside it."""
    d = d or tempfile.mkdtemp().replace("\\", "/")
    path = d + "/demo-intake.md"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(INTAKE_MD)
    with open(d + "/demo-holdout.md", "w", encoding="utf-8", newline="\n") as f:
        f.write(load("intake_fixture", "intake.py").body(INTAKE_MD, "Verification scenarios") + "\n")
    return path


class IntakeReview(unittest.TestCase):
    """0.17.0: review layers go by the intake's Risk:, the intent auditor reads
    the intake instead of the raw prompt, and triage rows carry layer tags."""
    pinned = PrepareWorktree.pinned
    tomllib_ok = PrepareWorktree.tomllib_ok

    def layers(self, toml):
        import tomllib
        doc = tomllib.loads(toml)["workflow"]
        return doc, {l["id"]: l for l in doc["review_layers"]}

    def test_when_lines_go_by_risk_and_keep_the_size_rules_without_one(self):
        _, toml = self.pinned(with_api=False)
        self.tomllib_ok(toml)
        doc, layers = self.layers(toml)
        bh, ia = layers["blind-hunter"]["when"], layers["intent-alignment"]["when"]
        # low: edge-case and verification-gap only (they keep their defaults).
        self.assertNotIn("edge-case-hunter", layers)
        self.assertIn("`Risk: low`, skip this layer", bh)
        self.assertIn("`Risk: med` or `Risk: high`", bh)
        self.assertIn("`Risk: high`", ia)
        self.assertIn("interface", ia.split("`Risk: high`")[0])  # an interface change, at any risk
        # No Risk line: the 0.16.0 size rules, word for word.
        self.assertIn("With no Risk line", bh)
        self.assertIn("Size: S", bh)
        self.assertIn("With no Size line, run it", bh)
        self.assertIn("with no Risk line, the 0.16.0 rule", ia)
        self.assertIn("Size: L", ia)
        facts = " ".join(doc["persistent_facts"])
        self.assertIn("reads the `Risk:` line of your worker prompt", facts)

    def test_every_triage_row_carries_its_layer_tag(self):
        _, toml = self.pinned(with_api=False)
        doc, _ = self.layers(toml)
        facts = " ".join(doc["persistent_facts"])
        for tag in ("[blind-hunter]", "[edge-case]", "[verification-gap]", "[intent-alignment]"):
            self.assertIn(tag, facts)
        self.assertIn("`[medium]` `patch` [edge-case]", facts)

    def test_review_findings_reads_a_bracketed_layer_tag(self):
        d = tempfile.mkdtemp()
        spec = os.path.join(d, "spec-u3.md")
        with open(spec, "w", encoding="utf-8") as f:
            f.write("# s\n\n## Review Triage Log\n\n### 2026-11-15 - Review pass\n"
                    "- `[high]` `patch` [edge-case] Empty list crashes - fixed.\n")
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "review-findings.py"), spec],
                           capture_output=True, text=True)
        self.assertEqual(r.stdout.strip().split("\t")[:3], ["spec-u3", "high", "edge-case"], r.stdout)

    def test_without_intake_nothing_intake_related_is_written(self):
        wt, toml = self.pinned(with_api=False)
        self.assertNotIn("intake.py", toml)
        self.assertNotIn("blocked-interface", toml)
        _, layers = self.layers(toml)
        self.assertIn("{verbatim_intent}", layers["intent-alignment"]["instruction"])
        gd = subprocess.run(["git", "-C", wt, "rev-parse", "--absolute-git-dir"],
                            capture_output=True, text=True).stdout.strip()
        env = open(os.path.join(gd, "bmad", "scripts.env"), encoding="utf-8").read()
        self.assertNotIn("INTAKE=", env)
        self.assertNotIn("IFACE=", env)

    def test_an_intake_feeds_the_auditor_and_the_interface_broadcast(self):
        d = tempfile.mkdtemp().replace("\\", "/") + "/runs dir"  # a space, as in real paths
        os.makedirs(d)
        intake = write_intake(d)
        wt, toml = self.pinned(with_api=False, extra=("--intake", intake, "--unit", "U1"))
        self.tomllib_ok(toml)
        doc, layers = self.layers(toml)
        facts = " ".join(doc["persistent_facts"])
        mine = SCRIPTS.replace(chr(92), "/")
        self.assertIn(f'python "{mine}/intake.py" unit "{intake}" 1', facts)
        self.assertIn("replaces step-04's definition of {verbatim_intent}", facts)
        iface = d + "/demo-interface-changes.md"
        self.assertIn(f'iface show "{iface}"', facts)
        self.assertIn("Before you start the affected tests or a full-suite run", facts)
        self.assertIn("blocked-interface", facts)
        gd = subprocess.run(["git", "-C", wt, "rev-parse", "--absolute-git-dir"],
                            capture_output=True, text=True).stdout.strip()
        env = open(os.path.join(gd, "bmad", "scripts.env"), encoding="utf-8").read()
        self.assertIn(f"INTAKE='{intake}'", env)
        self.assertIn(f"IFACE='{iface}'", env)
        self.assertIn("UNIT='1'", env)

    def test_the_worker_dispatch_carries_the_intake_lines(self):
        worker = open(os.path.join(SKILL_DIR, "references", "worker.md"), encoding="utf-8").read()
        for line in ("Intake: <intake>", "Risk: <risk>", "Interface changes: <iface>", "Size: <size>",
                     "Planner: <planner>", "When your `Planner:` line\n   says `sonnet`, also pass `model: sonnet`",
                     "STATUS: blocked-interface", 'intake.py" unit "<intake>" <n>',
                     'intake.py" iface add "<iface>"', 'intake.py" iface show "<iface>"',
                     '--intake "<intake>" --unit <n> --iface "<iface>"', "--reply-interfaces",
                     'check-unit.sh" [--bug] [--intake "<intake>" --unit <n>] "<wt>"'):
            self.assertIn(line, worker)
        synth = open(os.path.join(SKILL_DIR, "references", "synthesis.md"), encoding="utf-8").read()
        for line in ('intake.py" scenarios "<intake>"', "<runs>/scenarios/", "<runs>/<slug>-scenarios.json",
                     "assert-guard.py", "## Changed assertions", "SCENARIOS:", "ESCAPES:", '"assert_edits"'):
            self.assertIn(line, synth)


class InterfaceGate(unittest.TestCase):
    """A unit may change a pinned interface only with an approved entry in the
    interface-changes file."""

    def setUp(self):
        self.root, _, self.spec = unit_repo()
        self.intake = write_intake()
        self.iface = os.path.join(os.path.dirname(self.intake), "demo-interface-changes.md")

    def check(self, reply, unit="1"):
        return gate("--intake", self.intake, "--unit", unit, "--iface-file", self.iface,
                    "--reply-interfaces", reply, self.root, "u1", self.spec, "main")

    def test_a_changed_pinned_interface_without_an_entry_fails(self):
        rc, out = self.check("GET /invoices/:id -> InvoiceDto {id, lines, total, tax} CHANGED; util.sum(a, b)")
        self.assertEqual(rc, 1, out)
        self.assertIn("pinned interface 'InvoiceDto' marked CHANGED with no approved entry for U1", out)

    def test_an_approved_entry_passes(self):
        with open(self.iface, "w", encoding="utf-8") as f:
            f.write("- 2026-11-15T10:00:00Z U1 InvoiceDto: {id, lines} -> {id, lines, total, tax} (reason: tax shown)\n")
        rc, out = self.check("InvoiceDto {id, lines, total, tax} CHANGED")
        self.assertEqual(rc, 0, out)
        # Another unit's entry does not cover this one (U12 is not U1).
        with open(self.iface, "w", encoding="utf-8") as f:
            f.write("- 2026-11-15T10:00:00Z U12 InvoiceDto: a -> b (reason: r)\n")
        rc, out = self.check("InvoiceDto CHANGED", unit="U1")
        self.assertEqual(rc, 1, out)

    def test_unchanged_or_unpinned_interfaces_pass(self):
        self.assertEqual(self.check("InvoiceDto {id, lines, total}")[0], 0)
        self.assertEqual(self.check("util.sum(a, b, c) CHANGED")[0], 0)
        self.assertEqual(gate(self.root, "u1", self.spec, "main")[0], 0)  # no --intake: as before


class AssertGuard(unittest.TestCase):
    BASE = ("import { sum } from '../src/sum'\n"
            "it('adds', () => {\n"
            "  expect(sum(1, 2)).toBe(3)\n"
            "  expect(sum(0, 0)).toBe(0)\n"
            "  expect(sum(-1, 1)).toBe(0)\n"
            "})\n")

    def run_guard(self, new_test, other=None):
        root, git = git_repo({"tests/sum.test.ts": self.BASE, "src/sum.ts": "assert(x)\n"})
        subprocess.run(git + ["checkout", "-q", "-b", "u1"], check=True)
        with open(os.path.join(root, "tests", "sum.test.ts"), "w", encoding="utf-8", newline="\n") as f:
            f.write(new_test)
        if other:
            for p, t in other.items():
                os.makedirs(os.path.dirname(os.path.join(root, p)), exist_ok=True)
                with open(os.path.join(root, p), "w", encoding="utf-8", newline="\n") as f:
                    f.write(t)
        subprocess.run(git + ["add", "-A"], check=True)
        subprocess.run(git + ["commit", "-q", "-m", "change"], check=True)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "assert-guard.py"), root, "main"],
                           capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_a_removed_and_an_edited_assertion_are_caught(self):
        new = self.BASE.replace("  expect(sum(0, 0)).toBe(0)\n", "") \
                       .replace("expect(sum(-1, 1)).toBe(0)", "expect(sum(-1, 1)).toBeDefined()")
        rc, out = self.run_guard(new, other={"src/sum.ts": "x\n"})  # a non-test assert line is ignored
        self.assertEqual(rc, 1, out)
        self.assertIn("ASSERT-EDIT tests/sum.test.ts:4 expect(sum(0, 0)).toBe(0)", out)
        self.assertIn("ASSERT-EDIT tests/sum.test.ts:5 expect(sum(-1, 1)).toBe(0)", out)
        self.assertIn("assert-guard: 2 edits", out)
        self.assertNotIn("src/sum.ts", out)

    def test_moved_lines_and_new_assertions_do_not_count(self):
        lines = self.BASE.splitlines(keepends=True)
        moved = lines[:2] + [lines[4], lines[2], "  expect(sum(2, 2)).toBe(4)\n"] + lines[5:]
        # One assertion moves to another test file, re-indented.
        rc, out = self.run_guard("".join(moved), other={"src/other.spec.ts": "    expect(sum(0, 0)).toBe(0)\n"})
        self.assertEqual(rc, 0, out)
        self.assertIn("assert-guard: 0 edits", out)


class IntakeFixture(unittest.TestCase):
    """The fixture above is a valid intake, and the
    id form the worker passes (the plan's numeric id) is accepted."""

    def test_the_fixture_is_ready_and_unit_prints_the_worker_view(self):
        intake = write_intake()
        r = subprocess.run([sys.executable, INTAKE_PY, "check", intake], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = subprocess.run([sys.executable, INTAKE_PY, "unit", intake, "1"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("AC-1", r.stdout)
        self.assertIn("InvoiceDto", r.stdout)
        self.assertNotIn("SC-1", r.stdout)

    def test_iface_add_writes_what_the_gate_reads(self):
        root, _, spec = unit_repo()
        intake = write_intake()
        iface = os.path.join(os.path.dirname(intake), "demo-interface-changes.md")
        r = subprocess.run([sys.executable, INTAKE_PY, "iface", "add", iface, "--unit", "1", "--iface", "InvoiceDto",
                            "--change", "{id, lines} -> {id, lines, total, tax}", "--reason", "tax"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        rc, out = gate("--intake", intake, "--unit", "1", "--iface-file", iface,
                       "--reply-interfaces", "InvoiceDto CHANGED", root, "u1", spec, "main")
        self.assertEqual(rc, 0, out)
        # The U1 form is the same unit, for intake.py and the gate alike.
        r = subprocess.run([sys.executable, INTAKE_PY, "unit", intake, "U1"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        rc, out = gate("--intake", intake, "--unit", "U1", "--iface-file", iface,
                       "--reply-interfaces", "InvoiceDto CHANGED", root, "u1", spec, "main")
        self.assertEqual(rc, 0, out)


class IntakeEndToEnd(unittest.TestCase):
    """new -> fill -> check -> to-plan -> plan-waves -> set-mode -> freeze ->
    unit -> iface add -> gate -> verify, on one fixture."""

    def run_py(self, script, *args, env=None):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, script), *args], capture_output=True,
                           encoding="utf-8", env=env)
        return r.returncode, r.stdout

    def test_the_whole_intake_flow(self):
        import shlex
        mod = load("intake_e2e", "intake.py")
        runs = tempfile.mkdtemp().replace("\\", "/")
        self.addCleanup(lambda: [os.chmod(os.path.join(runs, f), 0o666) for f in os.listdir(runs)])
        prompt = os.path.join(runs, "demo-prompt.txt")
        with open(prompt, "w", encoding="utf-8") as f:
            f.write(mod.body(INTAKE_MD, "Source prompt") + "\n")
        rc, out = self.run_py("intake.py", "new", runs, "demo", "--prompt-file", prompt)
        self.assertEqual(rc, 0, out)
        intake = runs + "/demo-intake.md"
        self.assertEqual(self.run_py("intake.py", "check", intake)[0], 2)
        text = open(intake, encoding="utf-8").read()
        for name in mod.HEADINGS[1:-1]:
            if name not in ("Mode decision", "Verification scenarios"):
                text = mod.replace_body(text, name, mod.body(INTAKE_MD, name))
        with open(intake, "w", encoding="utf-8") as f:
            f.write(text)
        self.assertEqual(self.run_py("intake.py", "check", intake)[0], 2)  # no holdout scenarios yet
        with open(runs + "/demo-holdout.md", "w", encoding="utf-8") as f:  # what the scenario writer writes
            f.write(mod.body(INTAKE_MD, "Verification scenarios") + "\n")
        self.assertEqual(self.run_py("intake.py", "scenarios-set", intake), (0, "SCENARIOS 1\n"))
        self.assertEqual(self.run_py("intake.py", "check", intake), (0, "READY\n"))
        plan = runs + "/demo-plan.json"
        self.assertEqual(self.run_py("intake.py", "to-plan", intake, plan)[0], 0)
        rc, out = self.run_py("plan-waves.py", plan, "--max-parallel", "4", env={**os.environ, "BMAD_RUNS_DIR": runs})
        self.assertEqual(rc, 0, out)
        cmd = shlex.split(next(ln for ln in out.splitlines() if ln.startswith("Set mode: "))[len("Set mode: "):])
        r = subprocess.run([sys.executable, *cmd[1:]], capture_output=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(mod.body(open(intake, encoding="utf-8").read(), "Mode decision").startswith("Mode: lane"))
        self.assertEqual(self.run_py("intake.py", "freeze", intake)[0], 0)
        rc, view = self.run_py("intake.py", "unit", intake, "1")
        self.assertEqual(rc, 0)
        self.assertIn("AC-1: Given an invoice with two lines", view)
        self.assertNotIn("SC-1", view)
        iface = runs + "/demo-interface-changes.md"
        self.assertEqual(self.run_py("intake.py", "iface", "add", iface, "--unit", "1", "--iface", "InvoiceDto",
                                     "--change", "{id, lines} -> {id, lines, total, tax}", "--reason", "tax")[0], 0)
        root, _, spec = unit_repo()
        rc, out = gate("--intake", intake, "--unit", "1", "--iface-file", iface,
                       "--reply-interfaces", "InvoiceDto {id, lines, total, tax} CHANGED", root, "u1", spec, "main")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.run_py("intake.py", "verify", intake), (0, "FROZEN ok\n"))
        run = open(runs + "/demo.md", encoding="utf-8").read()
        self.assertRegex(run, r"INTAKE start \S+Z[\s\S]*INTAKE approved \S+Z")



class GuardFallback(unittest.TestCase):
    """#13: fallback mode's agents are general-purpose and start in the
    session's cwd, so the guard (which sees only agent_type, agent_id and cwd)
    recognised them only inside a prepared worktree: from the main checkout
    they could push anything and open PRs unguarded."""

    setUpClass = Guard.__dict__["setUpClass"]
    hook, bash = Guard.hook, Guard.bash

    def mark(self, verb="mark-fallback"):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "guard.py"), verb, self.root],
                              capture_output=True, text=True, check=True).stdout

    def marker(self):
        return os.path.join(self.root, ".claude", "worktrees", ".bmad-fallback")

    def gp(self, cmd, **kw):
        return self.bash(cmd, agent="general-purpose", agent_id="g1", **kw)

    def tearDown(self):
        if os.path.exists(self.marker()):
            os.remove(self.marker())

    def test_without_the_marker_general_purpose_agents_are_left_alone(self):
        self.assertIsNone(self.gp("git push -u origin HEAD"))
        self.assertIsNone(self.gp("gh pr create --title x --body y"))

    def test_fallback_agents_push_and_open_prs_only_from_a_worktree(self):
        self.assertIn("FALLBACK marked", self.mark())
        for cmd in ("git push -u origin HEAD", "gh pr create --title x --body y",
                    "az repos pr create --source-branch feat/run-1", f"git -C {self.root} push origin feat/x"):
            self.assertIn("in fallback mode", self.gp(cmd) or "", cmd)
        for cmd in (f"cd {self.wt} && git push -u origin HEAD", f"git -C {self.wt} push origin feat/run-1",
                    f"cd {self.wt} && gh pr create --title x --body y"):
            self.assertIsNone(self.gp(cmd), cmd)
        # The run's other rules apply to them too, in the worktree as well.
        self.assertIn("force pushes", self.gp(f"cd {self.wt} && git push --force origin HEAD"))
        self.assertIn("merging the PR", self.gp("gh pr merge 12"))
        self.assertIsNotNone(self.hook("Write", {"file_path": os.path.join(self.root, "a.txt")},
                                       agent="general-purpose", agent_id="g1"))
        # Recognised by the worktree its command names, from a cwd outside the repository.
        self.assertIn("force pushes", self.gp(f"git -C {self.wt} push --force origin HEAD", cwd=tempfile.gettempdir()))
        # The user's own session and other agent types are still left alone.
        self.assertIsNone(self.bash("git push -u origin HEAD", agent=None, agent_id=None))
        self.assertIsNone(self.bash("git push -u origin HEAD", agent="Explore", agent_id="e1"))

    def test_a_stale_marker_is_ignored(self):
        self.mark()
        old = os.path.getmtime(self.marker()) - 49 * 3600
        os.utime(self.marker(), (old, old))
        self.assertIsNone(self.gp("git push -u origin HEAD"))

    def test_the_marker_goes_with_the_last_worktree(self):
        self.mark()
        self.assertEqual(self.mark("unmark-fallback"), "")  # run-1 is still there
        self.assertTrue(os.path.exists(self.marker()))
        toml = os.path.join(self.wt, "_bmad", "custom", "bmad-build-auto.toml")
        os.rename(toml, toml + ".off")
        try:
            self.assertIn("FALLBACK cleared", self.mark("unmark-fallback"))
        finally:
            os.rename(toml + ".off", toml)
        self.assertFalse(os.path.exists(self.marker()))

    @unittest.skipIf(os.name == "nt", "symlinked stubs")
    def test_without_python_a_fallback_agent_is_denied(self):
        self.mark()
        d = tempfile.mkdtemp()
        for tool in ("cat", "dirname", "git"):
            os.symlink(shutil.which(tool), os.path.join(d, tool))
        event = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": self.root,
                 "agent_type": "general-purpose", "agent_id": "g1"}
        run = lambda e: subprocess.run([bash_path(), os.path.join(SCRIPTS, "guard.sh")], input=json.dumps(e),
                                       capture_output=True, text=True, env=dict(os.environ, PATH=d)).stdout
        self.assertIn("no Python 3", run(event))
        self.assertEqual(run(dict(event, agent_type="Explore")), "")


class GuardLauncher(unittest.TestCase):
    """The hook ran `python` directly: on a machine with only python3 that was
    "command not found", a non-blocking hook error, so every guard rule was
    silently off. A guard bug let the call through the same way."""

    @classmethod
    def setUpClass(cls):
        cls.root, git = git_repo({"a.txt": "a\n"})
        cls.wt = os.path.join(cls.root, ".claude", "worktrees", "run-1").replace("\\", "/")
        subprocess.run(git + ["worktree", "add", "-q", "-b", "feat/run-1", cls.wt], check=True)
        os.makedirs(os.path.join(cls.wt, "_bmad", "custom"))
        open(os.path.join(cls.wt, "_bmad", "custom", "bmad-build-auto.toml"), "w").close()

    def path_with(self, **stubs):
        """A PATH with cat and dirname, plus these commands (name -> script
        text, or None for this test's own Python)."""
        d = tempfile.mkdtemp()
        for tool in ("cat", "dirname", "git"):
            os.symlink(shutil.which(tool), os.path.join(d, tool))
        for name, text in stubs.items():
            target = os.path.join(d, name)
            if text is None:
                os.symlink(sys.executable, target)
            else:
                with open(target, "w", newline="\n") as fh:
                    fh.write(text)
                os.chmod(target, 0o755)
        return d

    def launch(self, path, cmd="git push --force origin HEAD", cwd=None, **who):
        event = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": cwd or self.root, **who}
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "guard.sh")], input=json.dumps(event),
                           capture_output=True, text=True, env=dict(os.environ, PATH=path))
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecisionReason"] if r.stdout.strip() else None

    @unittest.skipIf(os.name == "nt", "symlinked stubs")
    def test_without_python_the_run_agents_are_denied_and_others_are_not(self):
        path = self.path_with()
        worker = {"agent_type": "bmad-batch-build:bmad-batch-worker", "agent_id": "a1"}
        self.assertIn("no Python 3", self.launch(path, "ls", **worker))
        self.assertIn("no Python 3", self.launch(path, "ls", agent_type="haiku-implementer", agent_id="a2"))
        # A reviewer inside a prepared batch worktree is in scope too.
        self.assertIn("no Python 3", self.launch(path, "ls", cwd=self.wt + "/api", agent_id="r1"))
        # The user's own session, and a subagent elsewhere, are left alone.
        self.assertIsNone(self.launch(path, "ls"))
        self.assertIsNone(self.launch(path, "ls", agent_type="Explore", agent_id="e1"))

    @unittest.skipIf(os.name == "nt", "symlinked stubs")
    def test_a_python_that_cannot_run_the_guard_is_skipped(self):
        # python3 is Python 2 (or the Windows Store stub): the next one runs it.
        path = self.path_with(python3="#!/bin/sh\ncat >/dev/null\nexit 1\n", python=None)
        why = self.launch(path, agent_type="bmad-batch-worker", agent_id="a1")
        self.assertIn("force pushes", why)
        # Only python3, as on macOS.
        self.assertIn("force pushes", self.launch(self.path_with(python3=None), agent_type="bmad-batch-worker",
                                                  agent_id="a1"))

    @unittest.skipIf(os.name == "nt", "symlinked stubs")
    def test_without_python_the_fallback_reads_windows_paths_and_agent_calls(self):
        path = self.path_with()
        # The cwd as Claude Code sends it on Windows: JSON-escaped backslashes.
        win = self.wt.replace("/", "\\") + "\\api"
        self.assertIn("no Python 3", self.launch(path, "ls", cwd=win, agent_id="r1"))
        # A folder under .claude/worktrees/ that is not a prepared batch worktree.
        plain = os.path.join(self.root, ".claude", "worktrees", "other").replace("\\", "/")
        os.makedirs(plain, exist_ok=True)
        self.assertIsNone(self.launch(path, "ls", cwd=plain, agent_id="r1"))

        def agent(inp):
            event = {"tool_name": "Agent", "tool_input": inp, "cwd": self.root}
            r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "guard.sh")], input=json.dumps(event),
                               capture_output=True, text=True, env=dict(os.environ, PATH=path))
            return r.stdout
        prompt = f"Worktree: {self.wt}"
        self.assertIn("no Python 3", agent({"subagent_type": "general-purpose", "prompt": prompt}))
        self.assertIn("no Python 3", agent({"subagent_type": "general-purpose", "prompt": prompt.replace("/", "\\")}))
        self.assertEqual(agent({"subagent_type": "bmad-batch-build:bmad-batch-worker", "prompt": prompt}), "")
        self.assertEqual(agent({"subagent_type": "general-purpose", "model": "sonnet", "prompt": prompt}), "")
        self.assertEqual(agent({"subagent_type": "general-purpose", "prompt": "no worktree here"}), "")

    def test_non_ascii_input_is_read_as_utf8(self):
        # Windows Python read the pipe as cp1252: "Ő" (0x90 in UTF-8) failed to
        # decode and the force push went through unchecked.
        event = {"tool_name": "Bash", "tool_input": {"command": "git push --force origin HEAD # Ő"},
                 "cwd": self.root, "agent_type": "bmad-batch-worker", "agent_id": "a1"}
        env = dict(os.environ, PYTHONIOENCODING="cp1252")
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "guard.py")],
                           input=json.dumps(event, ensure_ascii=False).encode("utf-8"), capture_output=True, env=env)
        self.assertIn(b"force pushes", r.stdout, r.stderr)
        # Bytes that are no UTF-8 at all: denied to a run agent, passed for anyone else.
        bad = b'{"tool_name": "Bash", "agent_type": "bmad-batch-worker", "tool_input": {"command": "ls \xff"}}'
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "guard.py")], input=bad, capture_output=True)
        self.assertIn(b"could not read this call", r.stdout)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "guard.py")], input=bad.replace(b"bmad-batch-worker", b"x"),
                           capture_output=True)
        self.assertEqual((r.returncode, r.stdout), (0, b""))

    def test_hooks_json_runs_the_launcher(self):
        plugin = os.path.dirname(os.path.dirname(SKILL_DIR))
        hooks = os.path.join(plugin, "hooks", "hooks.json")
        if not os.path.exists(hooks):
            self.skipTest("a copied install has no hooks")
        with open(hooks, encoding="utf-8") as fh:
            hook = json.load(fh)["hooks"]["PreToolUse"][0]["hooks"][0]
        self.assertNotIn("args", hook)  # shell form: the shell finds bash, bash finds a Python
        self.assertIn("guard.sh", hook["command"])
        event = {"tool_name": "Bash", "tool_input": {"command": "git push --force origin HEAD"}, "cwd": self.root,
                 "agent_type": "bmad-batch-worker", "agent_id": "a1"}
        r = subprocess.run([bash_path(), "-c", hook["command"]], input=json.dumps(event), capture_output=True,
                           text=True, env=dict(os.environ, CLAUDE_PLUGIN_ROOT=plugin))
        self.assertIn("force pushes", r.stdout, r.stderr)

    def test_a_guard_bug_denies_a_run_agent_and_spares_other_sessions(self):
        def run(**who):
            event = {"tool_name": "Bash", "tool_input": ["not", "an", "object"], "cwd": self.root, **who}
            r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "guard.py")], input=json.dumps(event),
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout
        self.assertIn("the guard failed on this call (AttributeError", run(agent_type="bmad-batch-worker",
                                                                          agent_id="a1"))
        self.assertIn("the guard failed", run(cwd=self.wt, agent_id="r1"))
        self.assertEqual(run(), "")


class HeavyHook(unittest.TestCase):
    """heavy_hook.py, the optional hook that queues a heavy command typed
    without heavy.sh, had no test. Unlike the guard it is a convenience: on
    bad input it must say nothing and let the call through."""

    def hook(self, event):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "heavy_hook.py")],
                           input=event if isinstance(event, str) else json.dumps(event),
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"] if r.stdout.strip() else None

    def bash(self, cmd):
        return self.hook({"tool_name": "Bash", "tool_input": {"command": cmd, "timeout": 600000}})

    def test_a_heavy_command_in_a_worktree_is_queued(self):
        cmd = "cd /r/.claude/worktrees/run-1 && CI=1 npm run test:unit 2>&1 | tail -n 40"
        out = self.bash(cmd)
        self.assertEqual(out["permissionDecision"], "allow")
        self.assertEqual(out["updatedInput"]["timeout"], 600000)
        new = out["updatedInput"]["command"]
        self.assertRegex(new, r"^bash \"[^\"]*/heavy\.sh\" '")
        self.assertIn(cmd, new)

    def test_other_commands_are_left_alone(self):
        for cmd in ["cd /r/.claude/worktrees/run-1 && npm test && rm -rf dist",   # chained
                    "cd /r/.claude/worktrees/run-1 && npx vitest run src/a.test.ts",  # targeted
                    "cd /r/app && npm test",                                         # not a worktree
                    "cd /r/.claude/worktrees/../x && npm test",
                    "bash /s/heavy.sh 'npm test'"]:
            self.assertIsNone(self.bash(cmd), cmd)

    def test_bad_input_lets_the_call_through(self):
        for event in ["not json", "[]", json.dumps({"tool_name": "Write", "tool_input": {}}),
                      json.dumps({"tool_name": "Bash", "tool_input": None})]:
            self.assertIsNone(self.hook(event), event)


class CheckMap(unittest.TestCase):
    """check-map.py, which tells the split whether the system map still
    points at real folders, had no test."""

    def check(self, root, *args):
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "check-map.py"), root, *args],
                           capture_output=True, text=True)
        return r.returncode, r.stdout

    def repo(self, map_text):
        root = tempfile.mkdtemp()
        for d in ("api/src/billing", "apps/web/a", "apps/web/b"):
            os.makedirs(os.path.join(root, d))
        os.makedirs(os.path.join(root, "docs", "architecture"))
        with open(os.path.join(root, "docs", "architecture", "system-map.md"), "w", encoding="utf-8") as fh:
            fh.write(map_text)
        return root

    def test_no_map(self):
        self.assertEqual(self.check(tempfile.mkdtemp()), (0, "MAP none\n"))

    def test_paths_that_exist(self):
        root = self.repo("Billing: `api/src/billing/`, web: `apps/web/*`, route `/mcp`, "
                         "`https://x.io/a/b`, `name` and `api/src/billing` again.")
        self.assertEqual(self.check(root), (0, "MAP ok 2 paths\n"))

    def test_a_moved_path_is_reported_and_fails_only_when_strict(self):
        root = self.repo("`api/src/billing` and `api/src/invoices` and `libs/*`")
        rc, out = self.check(root)
        self.assertEqual(rc, 0)
        self.assertIn("MAP stale: 2 of 3 paths", out)
        self.assertEqual(re.findall(r"^  (\S+)$", out, re.M), ["api/src/invoices", "libs/*"])
        self.assertEqual(self.check(root, "--strict")[0], 1)


class CacheWarning(unittest.TestCase):
    """cost-report.py printed "1h-TTL writes 0 Mtok" in the middle of a long
    line: a renamed or dropped experimental.cacheTtl would go unnoticed."""

    def test_no_1h_writes_with_workers_is_a_warning(self):
        cost = load("cost_report_cache", "cost-report.py")
        self.assertIn("WARNING: the run's agents wrote no 1-hour cache",
                      cost.cache_warning({"workers": 3, "mtok_w1h_subagents": 0}))
        self.assertIsNone(cost.cache_warning({"workers": 3, "mtok_w1h_subagents": 1.2}))
        self.assertIsNone(cost.cache_warning({"workers": 0, "mtok_w1h_subagents": 0}))
        record = open(os.path.join(SCRIPTS, "cost-report.py"), encoding="utf-8").read().split("def record(")[1]
        self.assertIn("warning = cache_warning(row)", record.split("\ndef ")[0])


class OrchestratorCache(unittest.TestCase):
    """#6: the main session has no 1-hour cache, and its re-writes after a
    wave or the approval were mixed into the run's idle total."""

    def test_main_session_writes_and_idle_rewrites_are_reported_apart(self):
        cost = load("cost_report_main", "cost-report.py")
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        session = os.path.join(d, "s1.jsonl")

        def turn(i, t, cw):
            return {"type": "assistant", "timestamp": t, "message": {
                "id": f"m{i}", "model": "claude-opus-4-1", "content": [{"type": "text", "text": "x"}],
                "usage": {"input_tokens": 10, "cache_creation_input_tokens": cw, "output_tokens": 5}}}
        write_jsonl(session, [
            {"type": "user", "timestamp": "2026-11-20T10:00:00Z",
             "message": {"content": "<command-name>/bmad-batch-build</command-name>"}},
            turn(1, "2026-11-20T10:00:05Z", 40000),
            turn(2, "2026-11-20T10:02:00Z", 3000),   # warm: not a re-write
            turn(3, "2026-11-20T10:50:00Z", 50000),  # after a 48-minute wave
            turn(4, "2026-11-20T12:00:00Z", 60000),  # after the approval
        ])
        with contextlib.redirect_stdout(io.StringIO()):
            row = cost.report([session])[0]
        pin = cost.price("claude-opus-4-1")[0]
        self.assertEqual(row["main_idle_writes"], 2)
        self.assertAlmostEqual(row["usd_main_idle_max"], round(110000 * 1.25 * pin / 1e6, 2))
        self.assertAlmostEqual(row["usd_main_write"], round(153000 * 1.25 * pin / 1e6, 2))
        line = cost.orchestrator_cache(row)
        self.assertRegex(line, r"^orchestrator cache writes \$[\d.]+ \(idle re-writes ≤\$[\d.]+ after 2 gap\(s\)\)$")
        self.assertEqual(cost.orchestrator_cache({"usd": 1}), "orchestrator cache writes unknown")
        with open(os.path.join(SCRIPTS, "cost-report.py"), encoding="utf-8") as fh:
            record = fh.read().split("def record(")[1]
        self.assertIn("{orchestrator_cache(row)}", record.split("\ndef ")[0])


class Preflight(unittest.TestCase):
    """The preflight was a node one-liner in SKILL.md, hard-wired to
    127.0.0.1:55432, with the rule for when to run it in prose."""

    def run_it(self, env_text=None, profile=None, docker_ok=True, stubs=None):
        root = tempfile.mkdtemp().replace("\\", "/")
        if env_text is not None:
            with open(os.path.join(root, ".env"), "w") as fh:
                fh.write(env_text)
        if profile is not None:
            os.makedirs(os.path.join(root, ".claude"))
            with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w") as fh:
                json.dump(profile, fh)
        stub = tempfile.mkdtemp()
        with open(os.path.join(stub, "docker"), "w", newline="\n") as fh:
            fh.write(f"#!/bin/sh\nexit {0 if docker_ok else 1}\n")
        os.chmod(os.path.join(stub, "docker"), 0o755)
        for name, text in (stubs or {}).items():
            with open(os.path.join(stub, name), "w", newline="\n") as fh:
                fh.write(text)
            os.chmod(os.path.join(stub, name), 0o755)
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "preflight.sh"), root], capture_output=True,
                           text=True, env=dict(os.environ, PATH=stub + os.pathsep + os.environ["PATH"]))
        return r.returncode, r.stdout.splitlines()

    def listening(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        self.addCleanup(sock.close)
        return sock.getsockname()[1]

    def free_port(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        return port

    PROFILE = {"base": "main", "database": {"env": "DATABASE_URL", "per_worktree": True}}

    def test_a_profiled_database_is_checked_where_its_url_points(self):
        port = self.listening()
        rc, out = self.run_it(f"DATABASE_URL=postgres://u:p/w@127.0.0.1:{port}/app?ssl=false\n", self.PROFILE)
        self.assertEqual(out[:3], ["docker ok", f"postgres ok 127.0.0.1:{port}", "vitest none"])
        self.assertEqual(rc, 0)

    def test_a_server_or_docker_that_is_down_fails(self):
        port = self.free_port()
        rc, out = self.run_it(f"DATABASE_URL=postgresql://u@127.0.0.1:{port}/app\n", self.PROFILE, docker_ok=False)
        self.assertEqual(out[:2], ["docker DOWN", f"postgres DOWN 127.0.0.1:{port}"])
        self.assertEqual(rc, 1)

    def test_no_per_worktree_database_skips_both_and_says_why(self):
        rc, out = self.run_it(None)
        self.assertEqual(out[:2], ["docker skip", "postgres skip (no per-worktree test database)"])
        self.assertEqual(rc, 0)
        off = dict(self.PROFILE, database={"env": "DATABASE_URL", "per_worktree": False})
        rc, out = self.run_it("DATABASE_URL=postgres://u@db:5432/app\n", off, docker_ok=False)
        self.assertEqual(out[0], "docker skip")
        self.assertIn("the test suite may need the database running", out[1])
        self.assertEqual(rc, 0)

    def test_url_shapes(self):
        port = self.listening()
        # An @ in the query string is not the user part.
        rc, out = self.run_it(f"DATABASE_URL=postgres://u@127.0.0.1:{port}/app?application_name=a@b\n", self.PROFILE)
        self.assertEqual(out[1], f"postgres ok 127.0.0.1:{port}")
        rc, out = self.run_it("DATABASE_URL=postgres://u@[::1]:1/app\n", self.PROFILE)
        self.assertEqual(out[1], "postgres DOWN ::1:1")
        rc, out = self.run_it("DATABASE_URL=postgres:///app\n", self.PROFILE)
        self.assertIn("postgres skip (DATABASE_URL names no host", out[1])

    def test_the_profile_host_and_port_win_over_the_url(self):
        port, down = self.listening(), self.free_port()
        url = f"DATABASE_URL=postgres://u@127.0.0.1:{down}/app\n"
        prof = dict(self.PROFILE, database={"per_worktree": True, "host": "127.0.0.1", "port": port})
        self.assertEqual(self.run_it(url, prof)[1][1], f"postgres ok 127.0.0.1:{port}")
        # A port alone keeps the URL's host.
        prof = dict(self.PROFILE, database={"per_worktree": True, "port": port})
        self.assertEqual(self.run_it(url, prof)[1][1], f"postgres ok 127.0.0.1:{port}")

    def test_a_host_that_cannot_go_into_a_url_is_broken(self):
        prof = dict(self.PROFILE, database={"per_worktree": True, "host": "db#x"})
        rc, out = self.run_it("DATABASE_URL=postgres://u@127.0.0.1:1/app\n", prof)
        self.assertEqual(out[1], 'postgres BROKEN (database.host "db#x" is not a host name or address (IPv6 without brackets))')
        self.assertEqual(rc, 1)

    def test_hive_checks_its_fixed_port(self):
        # No profile and a postgres DATABASE_URL: hive-factory's container port.
        rc, out = self.run_it("DATABASE_URL=postgres://u@db.example:5432/app\n")
        self.assertEqual(out[0], "docker ok")
        self.assertRegex(out[1], r"^postgres (ok|DOWN) 127\.0\.0\.1:55432$")

    @unittest.skipIf(os.name == "nt", "a stub python3 ahead of the real one")
    def test_a_python3_that_cannot_run_still_reads_the_profile(self):
        # A python3 stub (the Windows Store's) ahead of a working python made
        # profile_get fail, so the profiled project was checked as hive.
        port = self.listening()
        real = shutil.which("python3") or sys.executable
        broken, works = "#!/bin/sh\nexit 9\n", f'#!/bin/sh\nexec "{real}" "$@"\n'
        for stubs in ({"python3": broken, "python": works}, {"python": broken, "python3": works}):
            rc, out = self.run_it(f"DATABASE_URL=postgres://u@127.0.0.1:{port}/app\n", self.PROFILE, stubs=stubs)
            self.assertEqual(out[1], f"postgres ok 127.0.0.1:{port}", stubs)

    def test_skill_md_runs_the_script(self):
        self.assertIn('bash "<skill>/scripts/preflight.sh" "<root>"', skill_file("references", "launch.md"))
        self.assertNotIn("require('net').connect(55432", skill_instructions())


class ProjectValues(unittest.TestCase):
    """One project's values (its port, database names, container, roles and
    branch prefix) were written into SKILL.md, the references and five
    scripts. They are now profile keys whose defaults live in lib-db.sh."""

    VALUES = re.compile(r"55432|hive_pb|hive-postgres|hive_owner|hive_app")

    def test_the_defaults_live_only_in_lib_db_and_the_profile_docs(self):
        plugin = os.path.dirname(os.path.dirname(SKILL_DIR))
        hits = []
        for dirpath, dirnames, files in os.walk(plugin):
            dirnames[:] = [d for d in dirnames if d not in ("tests", "__pycache__")]
            for f in files:
                path = os.path.join(dirpath, f)
                if f in ("lib-db.sh", "profile.py"):
                    continue
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    hits += [f"{os.path.relpath(path, plugin)}:{i}" for i, line in enumerate(fh, 1)
                             if self.VALUES.search(line)]
        self.assertEqual(hits, [])

    def branch(self, profile, *args):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        if profile is not None:
            os.makedirs(os.path.join(root, ".claude"))
            with open(os.path.join(root, ".claude", "bmad-batch-project.json"), "w") as fh:
                json.dump(profile, fh)
        r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "profile.py"), "branch", root, *args],
                           capture_output=True, text=True)
        return r.returncode, r.stdout.strip()

    def test_branch_fills_the_pattern(self):
        self.assertEqual(self.branch({"base": "main", "branch_pattern": "contoso/{type}-{slug}"}, "feat", "my-run"),
                         (0, "contoso/feat-my-run"))

    def test_no_pattern_or_no_profile_leaves_it_to_the_repository(self):
        self.assertEqual(self.branch({"base": "main"}, "feat", "my-run"), (1, ""))
        self.assertEqual(self.branch(None, "feat", "my-run"), (1, ""))

    def test_an_unusable_pattern_or_slug_is_refused(self):
        for prof, slug in (({"branch_pattern": "contoso/{type}"}, "x"), ({"branch_pattern": "{type}/{slug}"}, "a b"),
                           ({"branch_pattern": "a..{slug}"}, "x"), ({"branch_pattern": "{type}/{slug}"}, "")):
            rc, out = self.branch(dict(prof, base="main"), "feat", slug)
            self.assertEqual(rc, 2, (prof, slug))
            self.assertTrue(out.startswith("BRANCH invalid: "), out)


class NoIncidentsInPrompts(unittest.TestCase):
    """Dated incidents and run names in the prompts cost tokens on every run
    and read as rules; they live in RATIONALE.md, the prompts keep the rule."""

    STORY = re.compile(r"sonar-zero|review-workspace-pr-size|fix-flaky-login-token|ti-port|\b20\d\d-\d\d-\d\d\b")

    def test_prompts_carry_rules_not_incident_history(self):
        plugin = os.path.dirname(os.path.dirname(SKILL_DIR))
        prompts = glob.glob(os.path.join(plugin, "skills", "*", "SKILL.md")) + \
            glob.glob(os.path.join(SKILL_DIR, "references", "*.md")) + \
            glob.glob(os.path.join(plugin, "agents", "*.md")) + glob.glob(os.path.join(SKILL_DIR, "agents", "*.md"))
        with open(os.path.join(SCRIPTS, "prepare-worktree.sh"), encoding="utf-8") as fh:
            facts = fh.read().split('_bmad/custom/bmad-build-auto.toml" <<EOF', 1)[1].split("\nEOF\n", 1)[0]
        hits = []
        for path in prompts:
            with open(path, encoding="utf-8") as fh:
                hits += [f"{os.path.relpath(path, plugin)}:{i}" for i, line in enumerate(fh, 1) if self.STORY.search(line)]
        hits += [f"prepare-worktree.sh facts: {m.group(0)}" for m in self.STORY.finditer(facts)]
        self.assertEqual(hits, [])
        with open(os.path.join(SKILL_DIR, "RATIONALE.md"), encoding="utf-8") as fh:
            self.assertIn("sonar-zero-5", fh.read())


class AfterTheRun(unittest.TestCase):
    """SKILL.md was loaded whole, 1258 lines, though its reviews-after-the-PR,
    deploys, enhance and clean-up parts are read only after the summary or
    days later. They live in references/after-the-run.md, and SKILL.md says
    when to read each one."""

    def test_every_pointer_names_a_section_that_exists(self):
        skill = skill_instructions()
        split = split_skill()
        ref = skill_file("references", "after-the-run.md")
        headings = set(re.findall(r"^## (.+)$", ref, re.M))
        self.assertEqual(headings, {"Tickets not linked", "Reviews after the PR opens", "Deploys", "Enhance the skill",
                                    "Clean-up"})
        for text in (skill, split):
            named = re.findall(r'"([^"]+)"\s+in\s+`<(?:skill|core)>/references/after-the-run\.md`', text)
            named += re.findall(r'"([^"]+)"\s+in\s+that file', text)
            self.assertTrue(named)
            for name in named:
                self.assertIn(name, headings, name)
        # Moved, not copied.
        for moved in ("review-pack.py pack \"<iwt>\"", "ci-status.py\" deploy", "ship-enhancement.sh", "remove-worktree.sh\" \"<root>\" \"<name>\""):
            self.assertIn(moved, ref, moved)
            self.assertNotIn(moved, skill, moved)
        self.assertNotIn("Folded into section 1", skill)


class SectionNumbers(unittest.TestCase):
    """SKILL.md's sections once went 0, 1, 4, 5 ... 9 after two were folded
    into section 1, and the prose kept pointing at the old numbers. The
    headings run 0..N with no gap, and every "section N" that means a SKILL.md
    section names one that exists. `references/synthesis.md` has its own
    numbering (3b, 3d, 5b): refs into it are written "synthesis section 3d",
    "section 4 of `synthesis.md`" or carry a letter, and are left out here."""

    REF = re.compile(r"(?<![\w-])(synthesis(?:\.md`?)? )?(?:[Ss]ections?|§) ?"
                     r"(\d+[a-z]?(?:(?:,| and| or)\s+\d+[a-z]?)*)(\s+of\s+`?synthesis\.md)?")

    def headings(self):
        return [(int(n), name) for n, name in re.findall(r"(?m)^## (\d+)\. (.+?)\s*$", skill_file("SKILL.md"))]

    def sources(self):
        files = ["SKILL.md", "RATIONALE.md"]
        files += [os.path.join("references", f) for f in sorted(os.listdir(os.path.join(SKILL_DIR, "references")))
                  if f.endswith(".md") and f != "synthesis.md"]
        files += [os.path.join("agents", f) for f in sorted(os.listdir(os.path.join(SKILL_DIR, "agents")))]
        files += [os.path.join("scripts", f) for f in sorted(os.listdir(SCRIPTS))
                  if os.path.isfile(os.path.join(SCRIPTS, f))]
        out = [(f, skill_file(f)) for f in files]
        out.append(("bmad-batch-build-split/SKILL.md", split_skill()))
        plugin_agents = os.path.join(os.path.dirname(os.path.dirname(SKILL_DIR)), "agents")
        for f in sorted(os.listdir(plugin_agents)):
            with open(os.path.join(plugin_agents, f), encoding="utf-8") as fh:
                out.append((os.path.join("plugin agents", f), fh.read()))
        for root, _, names in os.walk(DASHBOARD_DIR):
            for f in names:
                if f.endswith((".md", ".py", ".sh", ".js", ".html")):
                    with open(os.path.join(root, f), encoding="utf-8") as fh:
                        out.append((os.path.join(root, f), fh.read()))
        return out

    def skill_refs(self, text):
        """(number, start, end) of every ref that means a SKILL.md section."""
        for m in self.REF.finditer(text):
            nums = re.findall(r"\d+[a-z]?", m.group(2))
            if m.group(1) or m.group(3) or any(not n.isdigit() for n in nums):
                continue
            for n in nums:
                yield int(n), m.start(), m.end()

    def test_headings_run_in_order_with_no_gap(self):
        numbers = [n for n, _ in self.headings()]
        self.assertEqual(numbers, list(range(len(numbers))))
        self.assertNotIn("Sections 2 and 3", skill_file("SKILL.md"))

    def test_every_section_ref_names_a_section_that_exists(self):
        numbers = {n for n, _ in self.headings()}
        seen = 0
        for name, text in self.sources():
            for n, at, _ in self.skill_refs(text):
                seen += 1
                self.assertIn(n, numbers, f"{name}: {text[at:at + 60]!r}")
        self.assertGreater(seen, 20)

    def test_a_ref_next_to_a_reference_lands_on_the_section_that_reads_it(self):
        # "section 4 (`references/gate.md`)": section 4 is the one whose spine
        # body sends the reader to gate.md, so a wrong number fails here even
        # when it names a section that exists.
        spine = skill_file("SKILL.md")
        parts = re.split(r"(?m)^## (\d+)\. .*$", spine)
        reads = {int(n): set(re.findall(r"references/([\w-]+\.md)", body)) for n, body in zip(parts[1::2], parts[2::2])}
        checked = 0
        for name, text in self.sources():
            for n, at, end in self.skill_refs(text):
                near = re.match(r"[^.;]{0,12}?[(,]\s*`(?:<skill>/|<core>/)?references/([\w-]+\.md)`", text[end:])
                if near:
                    checked += 1
                    self.assertIn(near.group(1), reads.get(n, set()), f"{name}: {text[at:at + 60]!r}")
        self.assertGreaterEqual(checked, 4)

    def test_each_phase_reference_carries_its_section_number_and_heading(self):
        # setup.md, launch.md, gate.md ... repeat the spine heading they hold and
        # say "(SKILL.md section N)" in their first lines.
        headings = {n: name for n, name in self.headings()}
        checked = 0
        for ref in sorted(os.listdir(os.path.join(SKILL_DIR, "references"))):
            text = skill_file("references", ref)
            for n, name in re.findall(r"(?m)^## (\d+)\. (.+?)\s*$", text):
                if ref == "synthesis.md":
                    continue
                checked += 1
                self.assertEqual(headings.get(int(n)), name, f"{ref}: ## {n}. {name}")
                lead = "\n".join(text.splitlines()[:5])
                self.assertRegex(lead, rf"SKILL\.md sections? (?:\d+ and )?{n}\b", ref)
        self.assertGreaterEqual(checked, 6)

    def test_the_split_skill_mirrors_core_numbers_and_names(self):
        headings = {n: name for n, name in self.headings()}
        split = re.findall(r"(?m)^### Section (\d+): (.+?)\s*$", split_skill())
        self.assertGreaterEqual(len(split), 5)
        for n, name in split:
            self.assertIn(int(n), headings, name)
            # The split names the phase in its own words: "the final synthesis"
            # for "Synthesis", "deploys" for "After the merge: the deploys".
            key = headings[int(n)].split()[-1].lower()
            self.assertIn(key, name.lower(), f"Section {n}: {name} vs {headings[int(n)]}")


class SkillSpine(unittest.TestCase):
    """SKILL.md was 1230 lines, loaded whole at the start and carried through
    runs of hours, though each phase's steps are needed only at that phase.
    It is now a spine: each phase's heading says what the phase does and which
    reference to read when the run gets there."""

    # The spine is in the orchestrator's context for the whole run, and every
    # line of it is re-written at each cache miss. Steps needed at one phase go
    # into a reference instead of pushing the spine past this budget.
    SPINE_MAX_LINES = 400

    def targets(self, text, prefix):
        return set(re.findall(r"`<" + prefix + r">/references/([\w-]+\.md)`", text))

    def anchors(self, text):
        """Headings and bold paragraph leads (`**Pasted work items.**`): what a
        quoted pointer may name."""
        heads = set(re.findall(r"^#+ (.+?)\s*$", text, re.M))
        return heads | set(re.findall(r"^\s*(?:- )?\*\*([^*]+?)\.?\*\*", text, re.M))

    def test_the_spine_stays_short(self):
        self.assertLessEqual(skill_file("SKILL.md").count("\n"), self.SPINE_MAX_LINES)

    def test_every_phase_reference_is_read_once_from_the_spine(self):
        skill = skill_file("SKILL.md")
        for name in PHASE_REFS:
            self.assertEqual(len(re.findall(r"Read\s+`<skill>/references/" + re.escape(name) + "`", skill)), 1, name)
            first = skill_file("references", name).split("\n\n", 2)
            self.assertTrue(first[0].startswith("# "), name)
            self.assertTrue(first[1].startswith("Read ") and "mean what SKILL.md says" in " ".join(first[1].split()),
                            name)

    def test_every_named_reference_exists(self):
        split = split_skill()
        named = self.targets(skill_instructions(), "skill") | self.targets(split, "core")
        named |= set(re.findall(r"`references/([\w-]+\.md)`", skill_instructions()))
        self.assertTrue(set(PHASE_REFS) <= named)
        for name in named:
            self.assertTrue(os.path.isfile(os.path.join(SKILL_DIR, "references", name)), name)

    def test_every_quoted_pointer_names_a_heading_that_exists(self):
        split = split_skill()
        spine = skill_file("SKILL.md")
        texts = [(skill_file("SKILL.md"), "skill")] + [(skill_file("references", f), "skill") for f in PHASE_REFS]
        checked = 0
        for text, prefix in texts + [(split, "core")]:
            for name, ref in re.findall(r'"([^"]+)"\s+in\s+`<' + prefix + r'>/references/([\w-]+\.md)`', text):
                self.assertIn(name, self.anchors(skill_file("references", ref)), f"{name} in {ref}")
                checked += 1
            for name in re.findall(r'"([^"]+)"\s+in\s+SKILL\.md', text):
                self.assertIn(name, self.anchors(spine), name)
                checked += 1
        self.assertGreater(checked, 5)
        # The split skill's "section N" pointers land on a spine heading.
        sections = re.findall(r"`<core>/SKILL\.md`\s+section\s+(\d)", split)
        self.assertTrue(sections)
        for n in sections:
            self.assertRegex(spine, rf"(?m)^## {n}\. ", n)

    def test_each_phase_heading_of_the_spine_is_in_its_reference(self):
        # The spine keeps every section and step heading, so "section 4" or
        # "Step 4" still resolves; the steps under it are in the file it names.
        spine = skill_file("SKILL.md")
        parts = re.split(r"(?m)^(#{2,3} .+)$", spine)
        pointed = 0
        for head, body in zip(parts[1::2], parts[2::2]):
            refs = [r for r in re.findall(r"`(?:<skill>/)?references/([\w-]+\.md)`", body) if r in PHASE_REFS]
            if refs:
                title = head.lstrip("#").strip()
                self.assertIn(title, self.anchors(skill_file("references", refs[0])), title)
                pointed += 1
        self.assertEqual(pointed, 13)
        for heading in ("## 0. Set up", "## 1. Intake", "### Step 1. Draft", "### Step 5. Freeze", "## 7. After"):
            self.assertIn("\n" + heading, spine)


class VersionSource(unittest.TestCase):
    """VERSION stayed at 0.17.3 while plugin.json went to 0.21.5: runs.jsonl
    tagged every run 0.17.3, the guard took every cached plugin copy for this
    one, and ship-enhancement.sh's exact-match sed left plugin.json behind."""

    def test_version_files_agree(self):
        plugin = os.path.join(os.path.dirname(os.path.dirname(SKILL_DIR)), ".claude-plugin", "plugin.json")
        if not os.path.exists(plugin):
            self.skipTest("a copied install has no plugin.json")
        with open(os.path.join(SKILL_DIR, "VERSION"), encoding="utf-8") as fh:
            version = fh.read().split()[0]
        with open(plugin, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["version"], version)

    def test_stale_label_is_corrected_when_read(self):
        store = tempfile.mkdtemp()
        rows = [{"session": "a", "slug": "early", "start": "2026-11-19T00:21:43Z", "skill_version": "0.17.3"},
                {"session": "b", "slug": "late", "start": "2026-11-25T03:33:52Z", "skill_version": "0.17.3"},
                {"session": "c", "slug": "new", "start": "2026-11-29T03:00:00Z", "skill_version": "0.21.6"}]
        item = {"bucket": "tool_error", "who": "worker u1", "count": 1, "detail": "same problem"}
        for r in rows:
            r["journal"] = {"items": [item]}
        with open(os.path.join(store, "runs.jsonl"), "w", encoding="utf-8") as fh:
            fh.write("".join(json.dumps(r) + "\n" for r in rows))
        with mock.patch.dict(os.environ, {"BMAD_RUNS_DIR": store}):
            m = load("metrics_versions", "metrics.py")
            got = {r["slug"]: r["skill_version"] for r in m.bundle(clear=True)["runs"]}
            self.assertEqual(got, {"early": "0.17.3", "late": "0.17.3+", "new": "0.21.6"})
            summary = load("runs_summary_versions", "runs-summary.py")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                summary.main(["--problems"])
            self.assertIn("[0.17.3, 0.17.3+, 0.21.6]", out.getvalue())
            # The file itself is not rewritten.
            with open(os.path.join(store, "runs.jsonl"), encoding="utf-8") as fh:
                self.assertEqual([json.loads(x)["skill_version"] for x in fh], ["0.17.3", "0.17.3", "0.21.6"])

    def test_ship_bumps_both_files_from_the_higher_version(self):
        rel = "plugins/bmad-batch-build"
        stub = "#!/usr/bin/env bash\nexit 0\n"
        origin, git = git_repo({
            f"{rel}/.claude-plugin/plugin.json": json.dumps({"name": "bmad-batch-build", "version": "0.21.5"}, indent=2) + "\n",
            f"{rel}/skills/bmad-batch-build/VERSION": "0.17.3 2026-11-18\n",
            f"{rel}/skills/bmad-batch-build/scripts/self-test.sh": stub,
            f"{rel}/skills/bmad-batch-build/scripts/install-skill.py": "",
            "a.txt": "a\n"})
        subprocess.run(git + ["config", "receive.denyCurrentBranch", "updateInstead"], check=True)
        store = tempfile.mkdtemp().replace("\\", "/")
        src = os.path.join(store, "src", "sip-of-cafe")
        subprocess.run(["git", "clone", "-q", origin, src], check=True)
        sgit = ["git", "-C", src, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(sgit + ["checkout", "-q", "-b", "enhance/x"], check=True)
        with open(os.path.join(src, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("b\n")
        subprocess.run(sgit + ["commit", "-q", "-am", "fix: x"], check=True)
        env = dict(os.environ, BMAD_RUNS_DIR=store, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "ship-enhancement.sh"), "enhance/x"],
                           capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        show = lambda path: subprocess.run(git + ["show", f"main:{path}"], capture_output=True, text=True).stdout
        self.assertEqual(json.loads(show(f"{rel}/.claude-plugin/plugin.json"))["version"], "0.21.6")
        self.assertEqual(show(f"{rel}/skills/bmad-batch-build/VERSION").split()[0], "0.21.6")


class InheritedGitEnv(unittest.TestCase):
    """Tests run inside `git rebase --exec` must not write into the caller's
    repo, nor into the caller's home or global git config."""

    GIT_VARS = isolation.GIT_VARS

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _repo(self, name):
        path = os.path.join(self.tmp, name)
        os.makedirs(path)
        subprocess.run(["git", "init", "-q", path], check=True, env=os.environ.copy())
        return path

    def _config(self, repo):
        return subprocess.run(["git", "config", "--file", os.path.join(repo, ".git", "config"),
                               "--get", "fixture.marker"], capture_output=True, text=True).stdout.strip()

    def test_each_test_module_isolates_itself_from_the_callers_repo_and_home(self):
        tests = os.path.dirname(os.path.abspath(__file__))
        modules = sorted(f for f in os.listdir(tests) if f.startswith("test_") and f.endswith(".py"))
        self.assertIn("test_layouts.py", modules)
        for module in modules:
            with self.subTest(module=module):
                caller = self._repo(module + "-caller")
                fixture = self._repo(module + "-fixture")
                home = os.path.join(self.tmp, module + "-home")
                os.makedirs(home)
                system = os.path.join(self.tmp, module + "-system")
                with open(system, "w") as fh:
                    fh.write("[core]\n\thooksPath = /nonexistent-system-hooks\n")
                child = ("import importlib.util, subprocess, sys\n"
                         "spec = importlib.util.spec_from_file_location('mod', sys.argv[1])\n"
                         "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n"
                         "git = ['git', '-C', sys.argv[2]]\n"
                         "subprocess.run(git + ['config', 'fixture.marker', 'written'], check=True)\n"
                         "subprocess.run(git + ['config', '--global', 'fixture.marker', 'written'], check=True)\n"
                         "print(subprocess.run(git + ['config', 'core.hooksPath'],\n"
                         "                     capture_output=True, text=True).stdout.strip())\n"
                         "import os; print(*(os.environ.get(v, '') for v in sys.argv[3:]))\n")
                env = dict(os.environ, GIT_DIR=os.path.join(caller, ".git"), HOME=home, USERPROFILE=home,
                           GIT_CONFIG_SYSTEM=system)
                # The caller's whole home is a scratch one, so a module that
                # fails to isolate writes there and not into the real one.
                env.update({var: os.path.join(self.tmp, module + "-" + var) for var in isolation.XDG_VARS})
                env.pop("GIT_CONFIG_GLOBAL", None)
                env.pop("GIT_CONFIG_NOSYSTEM", None)
                r = subprocess.run([sys.executable, "-W", "ignore", "-c", child,
                                    os.path.join(tests, module), fixture, *isolation.XDG_VARS],
                                   capture_output=True, text=True, env=env)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self._config(caller), "", "the fixture write reached the caller's repo")
                self.assertEqual(self._config(fixture), "written")
                self.assertEqual(os.listdir(home), [], "a --global write reached the caller's home")
                hooks, xdg = (r.stdout.split("\n") + ["", ""])[:2]
                self.assertEqual(hooks, "", "the system git config still applied")
                self.assertEqual(xdg.strip(), "", "the caller's XDG directories were kept")

    def test_self_test_unsets_every_git_variable_before_running_anything(self):
        with open(os.path.join(SCRIPTS, "self-test.sh"), encoding="utf-8") as fh:
            text = fh.read()
        unset = re.search(r"^unset (.+)$", text, re.M)
        self.assertIsNotNone(unset)
        self.assertEqual(sorted(unset.group(1).split()), sorted(self.GIT_VARS))
        self.assertLess(unset.start(), text.index('for f in "$skill"/scripts/*.sh'))


# What a copy of the skill needs for self-test.sh to run.
SELF_TEST_SCRIPTS = ("self-test.sh", "repo-state.sh")


class ScratchRepo:
    """A scratch repository with one commit, for the self-test checks."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        self.git("init", "-q", "-b", "main", self.repo, cwd=self.tmp)
        self.git("commit", "-q", "--allow-empty", "-m", "init")

    @staticmethod
    def write(path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    def git(self, *args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd or self.repo, check=True, capture_output=True)


class SelfTestRun(ScratchRepo, unittest.TestCase):
    """The real self-test.sh, run on a minimal copy of the skill."""

    def self_test(self, skill, test_body):
        for f in SELF_TEST_SCRIPTS:
            self.write(os.path.join(skill, "scripts", f), skill_file("scripts", f))
        self.write(os.path.join(skill, "scripts", "x.py"), "")  # self-test compiles scripts/*.py
        self.write(os.path.join(skill, "tests", "test_x.py"),
                   "import subprocess, sys, unittest\n"
                   "class T(unittest.TestCase):\n"
                   "    def test_x(self):\n"
                   f"        {test_body}\n"
                   "unittest.main()\n")
        r = subprocess.run([bash_path(), os.path.join(skill, "scripts", "self-test.sh")],
                           capture_output=True, text=True)
        return r.returncode, r.stdout

    def test_self_test_runs_the_tests_with_a_throwaway_home(self):
        seen = os.path.join(self.tmp, "seen.json")
        keys = ["HOME", "USERPROFILE", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", *isolation.XDG_VARS]
        code, out = self.self_test(os.path.join(self.repo, "skill"),
                                   f"import json, os; json.dump({{k: os.environ.get(k) for k in {keys!r}}}, "
                                   f"open({seen!r}, 'w'))")
        self.assertEqual(code, 0, out)
        with open(seen) as fh:
            env = json.load(fh)
        self.assertNotEqual(env["HOME"], os.environ["HOME"])
        self.assertEqual(env["USERPROFILE"], env["HOME"])
        self.assertEqual(env["GIT_CONFIG_GLOBAL"], os.path.join(env["HOME"], ".gitconfig"))
        self.assertEqual(env["GIT_CONFIG_NOSYSTEM"], "1")
        self.assertEqual([env[v] for v in isolation.XDG_VARS], [None] * len(isolation.XDG_VARS))

    def test_self_test_fails_when_a_test_writes_into_the_repository(self):
        skill = os.path.join(self.repo, "skill")
        code, out = self.self_test(skill, f"subprocess.run(['git', '-C', {skill!r}, 'config', 'fixture.marker', 'x'])")
        self.assertEqual(code, 1, out)
        self.assertIn("FAIL repo guard", out)
        self.assertIn("> fixture.marker=x", out)

    def test_self_test_passes_the_guard_when_nothing_changed(self):
        code, out = self.self_test(os.path.join(self.repo, "skill"), "pass")
        self.assertEqual(code, 0, out)
        self.assertIn("repo guard: ok", out)

    def test_self_test_skips_the_guard_outside_git(self):
        code, out = self.self_test(os.path.join(self.tmp, "plain", "skill"), "pass")
        self.assertEqual(code, 0, out)
        self.assertIn("repo guard: skipped", out)


class RepoState(ScratchRepo, unittest.TestCase):
    """repo-state.sh, which self-test.sh compares before and after the tests:
    test settings once landed in the developer's real .git and nothing
    noticed."""

    def state(self, where=None):
        r = subprocess.run([bash_path(), os.path.join(SCRIPTS, "repo-state.sh"), where or self.repo],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_each_kind_of_stray_write_changes_the_state(self):
        def hook(name):
            return lambda: self.write(os.path.join(self.repo, ".git", "hooks", name), "#!/bin/sh\n")
        mutations = {
            "config": lambda: self.git("config", "fixture.marker", "written"),
            "hook": hook("pre-commit"),
            "exclude": lambda: self.write(os.path.join(self.repo, ".git", "info", "exclude"), "fixture\n"),
            "worktree": lambda: self.git("worktree", "add", "-q", "--detach", os.path.join(self.tmp, "wt")),
            "branch": lambda: self.git("branch", "fixture"),
        }
        for name, mutate in mutations.items():
            with self.subTest(name):
                before = self.state()
                mutate()
                self.assertNotEqual(self.state(), before)

    def test_sample_hooks_and_commits_elsewhere_do_not_count(self):
        self.git("worktree", "add", "-q", "-b", "side", os.path.join(self.tmp, "side"))
        before = self.state()
        self.write(os.path.join(self.repo, ".git", "hooks", "pre-push.sample"), "#!/bin/sh\n")
        self.git("commit", "-q", "--allow-empty", "-m", "meanwhile", cwd=os.path.join(self.tmp, "side"))
        self.assertEqual(self.state(), before)

    def test_a_linked_worktree_reads_the_main_repository(self):
        self.git("worktree", "add", "-q", "-b", "side", os.path.join(self.tmp, "side"))
        self.assertEqual(self.state(os.path.join(self.tmp, "side")), self.state())
        self.assertIn("repository: " + os.path.realpath(os.path.join(self.repo, ".git")), self.state())

    def test_outside_git_it_prints_nothing(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        self.assertEqual(self.state(plain), "")


class Rollback(unittest.TestCase):
    """#4: a ship went to every project at once with no way back but a new
    hand-made fix, and nothing recorded which version each place ran."""

    REL = "plugins/bmad-batch-build"

    def setUp(self):
        rel = self.REL
        self.origin, self.git = git_repo({
            f"{rel}/.claude-plugin/plugin.json": json.dumps({"name": "bmad-batch-build", "version": "0.21.4"}) + "\n",
            # Drifted, as before 0.21.6: the higher of the two is the version.
            f"{rel}/skills/bmad-batch-build/VERSION": "0.17.3 2026-11-18\n",
            f"{rel}/skills/bmad-batch-build/scripts/self-test.sh": "#!/usr/bin/env bash\nexit 0\n",
            f"{rel}/skills/bmad-batch-build/scripts/install-skill.py": "",
            f"{rel}/a.txt": "z\n"})
        self.commit({f"{rel}/.claude-plugin/plugin.json": json.dumps({"name": "bmad-batch-build", "version": "0.21.5"}) + "\n",
                     f"{rel}/a.txt": "a\n"}, "release 0.21.5")
        subprocess.run(self.git + ["config", "receive.denyCurrentBranch", "updateInstead"], check=True)
        self.store = tempfile.mkdtemp().replace("\\", "/")
        self.home = tempfile.mkdtemp()
        self.src = os.path.join(self.store, "src", "sip-of-cafe")
        subprocess.run(["git", "clone", "-q", self.origin, self.src], check=True)
        self.proj = tempfile.mkdtemp().replace("\\", "/")
        os.makedirs(os.path.join(self.proj, ".claude", "skills", "bmad-batch-build"))
        with open(os.path.join(self.proj, ".claude", "skills", "bmad-batch-build", "VERSION"), "w") as fh:
            fh.write("0.21.6 2026-11-29\n")
        os.makedirs(os.path.join(self.store, "install"))
        with open(os.path.join(self.store, "install", "installs.json"), "w") as fh:
            json.dump({"targets": [{"root": self.proj}]}, fh)
        for d in (self.origin, self.store, self.home, self.proj):
            self.addCleanup(shutil.rmtree, d, True)

    def commit(self, files, msg):
        for path, text in files.items():
            with open(os.path.join(self.origin, path), "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
        subprocess.run(self.git + ["commit", "-q", "-am", msg], check=True)

    def ship(self, *args):
        env = dict(os.environ, BMAD_RUNS_DIR=self.store, HOME=self.home, USERPROFILE=self.home,
                   GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        return subprocess.run([bash_path(), os.path.join(SCRIPTS, "ship-enhancement.sh"), *args],
                              capture_output=True, text=True, env=env)

    def show(self, path):
        r = subprocess.run(self.git + ["show", f"main:{self.REL}/{path}"], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None

    def version(self):
        return json.loads(self.show(".claude-plugin/plugin.json"))["version"], self.show("skills/bmad-batch-build/VERSION").split()[0]

    def log(self):
        with open(os.path.join(self.store, "releases.jsonl"), encoding="utf-8") as fh:
            return [json.loads(x) for x in fh]

    def draft(self):
        sgit = ["git", "-C", self.src, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(sgit + ["checkout", "-q", "-b", "enhance/x"], check=True)
        with open(os.path.join(self.src, self.REL, "a.txt"), "w", encoding="utf-8") as fh:
            fh.write("b\n")
        with open(os.path.join(self.src, self.REL, "new.txt"), "w", encoding="utf-8") as fh:
            fh.write("new\n")
        subprocess.run(sgit + ["add", "-A"], check=True)
        subprocess.run(sgit + ["commit", "-q", "-m", "fix: x"], check=True)
        subprocess.run(sgit + ["checkout", "-q", "main"], check=True)

    def test_ship_then_roll_back_twice_as_new_versions(self):
        self.draft()
        r = self.ship("enhance/x")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("--rollback", r.stdout)
        head = subprocess.run(self.git + ["rev-parse", "main"], capture_output=True, text=True).stdout.strip()
        row = self.log()[0]
        self.assertEqual((row["action"], row["version"], row["commit"], row["branch"], row["install_exit"]),
                         ("ship", "0.21.6", head, "enhance/x", 0))
        self.assertRegex(row["date"], r"^\d{4}-\d\d-\d\dT")
        self.assertEqual((row["plugin"], row["targets"]), (None, [{"root": self.proj, "version": "0.21.6"}]))
        # The source clone was fast-forwarded, at the very end.
        self.assertEqual(subprocess.run(["git", "-C", self.src, "rev-parse", "HEAD"], capture_output=True,
                                        text=True).stdout.strip(), head)

        r = self.ship("--rollback")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version(), ("0.21.7", "0.21.7"))
        self.assertEqual(self.show("a.txt"), "a\n")
        self.assertIsNone(self.show("new.txt"))  # added by the bad release: gone
        row = self.log()[1]
        self.assertEqual((row["action"], row["version"], row["restores"]), ("rollback", "0.21.7", "0.21.5"))
        # History is kept: the bad release is still there, under the rollback.
        subjects = subprocess.run(self.git + ["log", "--format=%s", "main"], capture_output=True, text=True).stdout
        self.assertEqual(subjects.splitlines()[:2], ["revert(bmad-batch-build): roll back to 0.21.5", "fix: x"])

        # A second rollback goes further back instead of re-shipping 0.21.6.
        r = self.ship("--rollback")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.version(), ("0.21.8", "0.21.8"))
        self.assertEqual(self.show("a.txt"), "z\n")
        self.assertEqual(self.log()[2]["restores"], "0.21.4")
        with open(os.path.join(self.store, "enhance-log.md"), encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertTrue(lines[0].startswith("- shipped enhance/x as "))
        self.assertTrue(lines[2].startswith("- rolled back to 0.21.4 as "), lines)

        # A named version comes back too, even one that is not the latest.
        r = self.ship("--rollback", "0.21.6")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.version()[0], self.show("new.txt")), ("0.21.9", "new\n"))

    def test_a_rollback_that_cannot_be_done_pushes_nothing(self):
        for args, why in ((("--rollback", "9.9.9"), "no release 9.9.9"),
                          (("--rollback", "0.21.5"), "not older than the current release 0.21.5"),
                          (("--rollback", "--force"), "usage:"),
                          (("--rollback", "0.21.4", "x"), "usage:")):
            r = self.ship(*args)
            self.assertNotEqual(r.returncode, 0, args)
            self.assertIn(why, r.stdout, args)
        r = self.ship("--rollback")  # to 0.21.4, then nothing is older
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        before = subprocess.run(self.git + ["rev-parse", "main"], capture_output=True, text=True).stdout
        r = self.ship("--rollback")
        self.assertIn("no release before 0.21.4; nothing pushed", r.stdout)
        self.assertEqual(subprocess.run(self.git + ["rev-parse", "main"], capture_output=True, text=True).stdout, before)
        self.assertEqual(len(self.log()), 1)


if __name__ == "__main__":
    unittest.main()
