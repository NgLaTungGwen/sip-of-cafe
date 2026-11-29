"""Says which running units have passed their budget, and lets the
orchestrator watch a wave that runs in the background.

usage: python straggler.py <plan.json> <unit>=<minutes running> [<unit>=<minutes> ...]
       python straggler.py beat <plan.json> <unit> <step>
       python straggler.py watch <plan.json> [<minutes>]

plan-waves.py writes a p50, a p80 and a budget (twice the estimate, at least
60 min over it and 30 min past the p80) for every unit under "unit_estimates"
in the plan file. The p80 comes from the recorded runs of the plan's mode
(their ceil((n+1) x 0.8) order statistic) once there are five, so a budget
follows how runs of that kind really went. A budget under the p80, from an
older plan, counts as the p80.
A unit past its p80 is **Slow**; one past its budget is a **Straggler**, and
the script exits 1. A unit whose estimates may not cut it ("cut": false: the
project is cold, fewer than 3 units of it measured, or its estimates lose to
its own median) is only ever Slow, past its budget too, so no data never
stops a unit. A plan without "cut" cuts. sonar-zero-5 (2026-11-07) was
estimated at 6 h and ran 13.4 h, one unit 315 min, with nothing comparing a
running unit with its estimate.

A parallel wave was a black box: its Agent calls return together. So every
worker writes a heartbeat: `beat` appends {"unit", "step", "t"} to
<slug>-heartbeat.jsonl beside the plan (<slug>-plan.json) at its start
(step "start"), after planning, before each implementation round, and as its
last command ("done"). `watch` reads it once a minute: each unit's minutes
since its latest start, unless it is done since. It returns as soon as a unit
turns Straggler, Slow, or Silent (no heartbeat for SILENT_MIN minutes), each
once per unit and start (it records what it reported in the same file), or
when every started unit is done, or after <minutes> (default and most
WATCH_MIN); it exits 1 when it reported a Straggler. With fork mode on, the
orchestrator runs it as a background Bash call, acts on what it prints, and
starts it again while units run (references/launch.md, "Stragglers").

A straggler is not stopped by this script: the orchestrator decides
(references/launch.md, "Stragglers"). Never fails the caller on bad input: it says what it
could not read and exits 0.
"""
import datetime as dt
import json
import os
import sys
import time

SILENT_MIN = 60  # minutes without a heartbeat before a running unit is reported Silent (a long round can be quiet)
WATCH_MIN = 20   # minutes one watch runs at most before it returns, so the orchestrator sees it is alive
POLL_SEC = 60    # seconds between two reads of the heartbeat file


def check(plan, running):
    """[(level, line)] for the units past their p80; level is 'straggler' or 'slow'."""
    est = plan.get("unit_estimates") or {}
    out = []
    for unit, minutes in sorted(running.items()):
        e = est.get(str(unit))
        if not e:
            continue
        # A plan written before budgets followed the p80 can have a budget
        # under it; the p80 then is the budget.
        cap = max(e["budget"], e["p80"])
        if minutes > cap and e.get("cut") is False:
            out.append(("slow", f"Slow: unit {unit} has run {minutes} min, past its budget of {cap} (estimate "
                                f"{e['p50']}, p80 {e['p80']}), but its estimates may not cut it yet (cold, or "
                                "losing to the project's median), so it is not cut. Check its fix rounds at the "
                                "next return."))
        elif minutes > cap:
            out.append(("straggler", f"Straggler: unit {unit} has run {minutes} min, over its budget of {cap} "
                                     f"(estimate {e['p50']}, p80 {e['p80']}). Stop it after its current round, gate what "
                                     "it committed, and give the items still open to a fresh worker."))
        elif minutes > e["p80"]:
            out.append(("slow", f"Slow: unit {unit} has run {minutes} min, past its p80 of {e['p80']} "
                                f"(estimate {e['p50']}, budget {cap}). Check its fix rounds at the next return."))
    return out


def heartbeat_path(plan_path):
    folder, name = os.path.split(os.path.abspath(plan_path))
    slug = name[:-len("-plan.json")] if name.endswith("-plan.json") else os.path.splitext(name)[0]
    return os.path.join(folder, f"{slug}-heartbeat.jsonl")


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def append(plan_path, unit, step, t=None):
    """One heartbeat line: {"unit", "step", "t"} (t an ISO time, UTC)."""
    with open(heartbeat_path(plan_path), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"unit": unit, "step": step,
                             "t": (t or now_utc()).isoformat(timespec="seconds")}) + "\n")


def read_beats(plan_path):
    """The heartbeat lines in order; lines that are not well formed are skipped."""
    beats = []
    try:
        with open(heartbeat_path(plan_path), encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return beats
    for line in lines:
        try:
            b = json.loads(line)
            t = dt.datetime.fromisoformat(b["t"])
            if t.tzinfo is not None:
                beats.append((int(b["unit"]), str(b["step"]), t))
        except (ValueError, KeyError, TypeError):
            continue
    return beats


def units_of(beats):
    """{unit: {"start", "last", "done", "said"}} from the heartbeats: the latest
    start (or the first beat after a done), the last beat, whether it is done
    since, and the alerts already reported since that start."""
    out = {}
    for unit, step, t in beats:
        u = out.setdefault(unit, {"start": None, "last": None, "done": False, "said": set()})
        if step.startswith("alert:"):
            u["said"].add(step[len("alert:"):])
            continue
        if step == "start" or u["start"] is None or u["done"]:
            u.update(start=t, done=False, said=set())
        if step == "done":
            u["done"] = True
        u["last"] = t
    return out


def scan(plan, beats, now):
    """(new alerts [(unit, level, line)], units still running) at time now."""
    state = units_of(beats)
    running = {k: u for k, u in state.items() if not u["done"]}
    minutes = {k: round((now - u["start"]).total_seconds() / 60) for k, u in running.items()}
    alerts = []
    for k, u in sorted(running.items()):
        alerts += [(k, level, line) for level, line in check(plan, {k: minutes[k]}) if level not in u["said"]]
        quiet = round((now - u["last"]).total_seconds() / 60)
        if quiet >= SILENT_MIN and "silent" not in u["said"]:
            alerts.append((k, "silent", f"Silent: unit {k} has written no heartbeat for {quiet} min (running "
                                        f"{minutes[k]} min). Check its worktree's bg.sh logs; it may be in a long "
                                        "round, or its agent may have ended without replying."))
    return alerts, running


def watch(plan_path, limit=WATCH_MIN, clock=now_utc, sleep=time.sleep):
    """Reads the heartbeats every POLL_SEC until an alert, the end of the
    wave, or limit minutes; prints what it found. Returns the exit code."""
    plan = json.load(open(plan_path, encoding="utf-8"))
    end = clock() + dt.timedelta(minutes=min(limit, WATCH_MIN))
    while True:
        beats = read_beats(plan_path)
        now = clock()
        alerts, running = scan(plan, beats, now)
        if alerts:
            for unit, level, line in alerts:
                print(line)
                append(plan_path, unit, "alert:" + level, now)
            return 1 if any(level == "straggler" for _, level, _ in alerts) else 0
        if beats and not running:
            print("Wave done: every unit that started has written its done heartbeat.")
            return 0
        if now >= end:
            print("Still running: " + (", ".join(f"unit {k} ({round((now - u['start']).total_seconds() / 60)} min)"
                                                 for k, u in sorted(running.items())) or "no heartbeat yet")
                  + ". Start the watch again.")
            return 0
        sleep(POLL_SEC)


def main(args):
    try:
        if args and args[0] == "beat":
            append(args[1], int(args[2]), args[3])
            return 0
        if args and args[0] == "watch":
            return watch(args[1], float(args[2]) if len(args) > 2 else WATCH_MIN)
        plan = json.load(open(args[0], encoding="utf-8"))
        running = {}
        for a in args[1:]:
            unit, minutes = a.split("=")
            running[int(unit)] = float(minutes)
    except (IndexError, OSError, ValueError) as e:
        print(f"straggler.py: could not read its input ({e}); usage: straggler.py <plan.json> <unit>=<minutes> ..., "
              "beat <plan.json> <unit> <step>, or watch <plan.json> [<minutes>]")
        return 0
    found = check(plan, running)
    for _, line in found:
        print(line)
    if not found:
        print("No unit is past its p80.")
    return 1 if any(level == "straggler" for level, _ in found) else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
