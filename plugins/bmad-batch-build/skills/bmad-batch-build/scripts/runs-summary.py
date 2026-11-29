"""Summary of every recorded bmad-batch-build run, grouped by skill version.

usage: python runs-summary.py [--since YYYY-MM-DD] [--out <file>]
       python runs-summary.py --problems [--since YYYY-MM-DD]

Reads ~/.claude/bmad-batch-runs/runs.jsonl (BMAD_RUNS_DIR overrides the
folder), which `cost-report.py --record` appends to at the end of every run.
Medians, not means: one stuck run can cost as much as ten normal ones.

--problems lists the run journals' problems (journal.py) that recur across
runs: each kind of problem, the number of runs it happened in, the skill
versions it happened under, and an example. The enhancer reads it to tell a
pattern from a one-off.
"""
import collections
import json
import os
import re
import statistics
import sys

from metrics import effective_version


def med(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def machine(r):
    hw = r.get("hardware") or {}
    return f" [{hw.get('cpus', '?')} CPU, {hw.get('ram_gb', '?')} GB]" if hw else ""


def fmt(v, unit=""):
    if v is None:
        return "-"
    return f"{v:.1f}{unit}" if isinstance(v, float) and not v.is_integer() else f"{v:.0f}{unit}"


def pct(v):
    return "-" if v is None else f"{v * 100:.0f}%"


def intake_section(rows):
    """Runs with an intake against runs without, medians per run. A run
    without one has no gate, so its whole user wait and question count stand
    in for the 'after the gate' columns (marked with *)."""
    groups = [("with intake", [r for r in rows if r.get("intake")]),
              ("without", [r for r in rows if not r.get("intake")])]
    if not groups[0][1]:
        return []
    lines = ["", "Intake, medians per run (* without an intake: the whole run, there is no gate)",
             f"{'':12} {'runs':>4} {'intake':>6} {'q gate':>6} {'q after':>7} {'wait gate':>9} {'wait after':>10} "
             f"{'intent rej':>10} {'fix(merge)':>10} {'scen pass':>9} {'escapes':>7}"]
    for label, rs in groups:
        if not rs:
            continue
        gated = label == "with intake"
        q_after = med(r.get("questions_after_gate") if gated else r.get("questions") for r in rs)
        w_after = med(r.get("wait_min_after_gate") if gated else r.get("min_user_wait") for r in rs)
        star = "" if gated else "*"
        lines.append(
            f"{label:12} {len(rs):4} {fmt(med(r.get('intake_min') for r in rs), 'm'):>6} "
            f"{fmt(med(r.get('questions_at_gate') for r in rs)):>6} {fmt(q_after) + star:>7} "
            f"{fmt(med(r.get('wait_min_gate') for r in rs), 'm'):>9} {fmt(w_after, 'm') + star:>10} "
            f"{pct(med(r.get('intent_auditor_reject_rate') for r in rs)):>10} "
            f"{fmt(med(r.get('fix_merge_commits') for r in rs)):>10} "
            f"{pct(med(r.get('scenario_pass_rate') for r in rs)):>9} {fmt(med(r.get('escape_count') for r in rs)):>7}")
    return lines


def shape(detail):
    """A problem's detail with the run-specific parts (ids, numbers, paths,
    quoted text) taken out, so the same problem in two runs compares equal."""
    d = re.sub(r"[A-Za-z]:[/\\][^\s`'\"]*|/[\w.-]+(/[\w.$-]+)+", "<path>", detail or "")
    d = re.sub(r"\b[0-9a-f]{7,40}\b", "<id>", d)
    d = re.sub(r"\d+", "N", d)
    return re.sub(r"\s+", " ", d).strip()[:110]


def problems(rows):
    seen = collections.defaultdict(lambda: {"runs": set(), "versions": set(), "count": 0, "example": None})
    for r in rows:
        for it in (r.get("journal") or {}).get("items", []):
            key = (it["bucket"], it["who"].split(" (")[0].split(" u")[0].split(" #")[0], shape(it["detail"]))
            s = seen[key]
            s["runs"].add(r["slug"])
            s["versions"].add(r.get("skill_version") or "?")
            s["count"] += it.get("count", 1)
            s["example"] = s["example"] or f"{r['slug']}: {it['detail'][:160]}" + (f" — `{it['cmd'][:80]}`" if it.get("cmd") else "")
    ranked = sorted(seen.items(), key=lambda kv: (-len(kv[1]["runs"]), -kv[1]["count"]))
    lines = [f"Recurring problems across {len(rows)} runs (journal items; runs, total count, versions)", ""]
    for (bucket, who, d), s in ranked[:40]:
        lines.append(f"{len(s['runs']):3} runs {s['count']:4}x  {bucket:17} {who:12} {d}")
        lines.append(f"{'':28}e.g. {s['example']}  [{', '.join(sorted(s['versions']))}]")
    return lines or ["none"]


def main(args):
    since = args[args.index("--since") + 1] if "--since" in args else ""
    out = args[args.index("--out") + 1] if "--out" in args else None
    store = os.environ.get("BMAD_RUNS_DIR") or os.path.expanduser("~/.claude/bmad-batch-runs")
    path = os.path.join(store, "runs.jsonl")
    rows = []
    if os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if (row.get("start") or "") >= since:
                row["skill_version"] = effective_version(row)
                rows.append(row)
    if "--problems" in args:
        sys.stdout.write("\n".join(problems(rows)) + "\n")
        return
    lines = [f"bmad-batch-build runs{' since ' + since if since else ''}: {len(rows)} (data: {path})", ""]
    if not rows:
        lines.append("No runs recorded yet.")
    by_version = collections.defaultdict(list)
    for row in rows:
        by_version[row.get("skill_version") or "?"].append(row)
    head = (f"{'version':14} {'runs':>4} {'$/run':>6} {'wall-user':>9} {'slowest wkr':>11} {'synth':>6} "
            f"{'rest':>5} {'reviewed':>8} {'hi+med':>6} {'fix(merge)':>10} {'1h writes':>9} {'budget hit':>10} "
            f"{'intake':>6} {'q after':>7} {'intent rej':>10} {'scen pass':>9}")
    if rows:
        lines += ["Medians per run (minutes exclude user wait)", head]
    for version, rs in sorted(by_version.items()):
        units = sum(r["workers"] for r in rs)
        reviewed = sum(r["units_reviewed"] for r in rs)
        lines.append(
            f"{version:14} {len(rs):4} {fmt(med(r['usd'] for r in rs), ''):>6} "
            f"{fmt(med(r['min_wall'] - r['min_user_wait'] for r in rs), 'm'):>9} "
            f"{fmt(med(r['min_slowest_worker'] for r in rs), 'm'):>11} {fmt(med(r['min_synthesis'] for r in rs), 'm'):>6} "
            f"{fmt(med(r['min_rest'] for r in rs), 'm'):>5} {f'{reviewed}/{units}':>8} "
            f"{fmt(med(r['first_review_high_medium'] for r in rs)):>6} {fmt(med(r['fix_merge_commits'] for r in rs)):>10} "
            f"{sum(1 for r in rs if r['mtok_w1h_subagents'] > 0)}/{len(rs):<7} "
            f"{sum(1 for r in rs if r['turn_budget_hit']):>10} "
            f"{fmt(med(r.get('intake_min') for r in rs), 'm'):>6} {fmt(med(r.get('questions_after_gate') for r in rs)):>7} "
            f"{pct(med(r.get('intent_auditor_reject_rate') for r in rs)):>10} "
            f"{pct(med(r.get('scenario_pass_rate') for r in rs)):>9}")
    lines += intake_section(rows)
    # Code discovery: lookups and context size per role, medians per run.
    roles = ("explore", "worker", "haiku", "synthesis")
    with_roles = [r for r in rows if r.get("by_role")]
    if with_roles:
        lines += ["", "Code discovery, medians per run: turns, context per turn (k tokens), Read + Grep/Glob + small Bash calls"]
        lines.append(f"{'version':14} " + " ".join(f"{role:>24}" for role in roles))
        for version, rs in sorted(by_version.items()):
            rs = [r for r in rs if r.get("by_role")]
            if not rs:
                continue
            cells = []
            for role in roles:
                got = [r["by_role"].get(role) for r in rs if r["by_role"].get(role)]
                if not got:
                    cells.append(f"{'-':>24}")
                    continue
                turns = med(g["turns"] for g in got)
                ctx = med(g["ktok_ctx_per_turn"] for g in got)
                look = med(g["read"] + g["grep_glob"] + g["bash_other"] for g in got)
                cells.append(f"{fmt(turns) + 't ' + fmt(ctx) + 'k ' + fmt(look) + ' look':>24}")
            lines.append(f"{version:14} " + " ".join(cells))
    if rows:
        lines += ["", "Per run"]
        for r in sorted(rows, key=lambda r: r["start"]):
            lines.append(
                f"  {r['start'][:10]} {r.get('project', '?'):14} {r['slug'][:28]:28} {r.get('skill_version') or '?':14} "
                f"${r['usd']:6.1f} {r['min_wall'] - r['min_user_wait']:4}m {r['workers']:2} units, reviewed {r['units_reviewed']}"
                f"{', BUDGET HIT ' + '/'.join(r['turn_budget_hit']) if r['turn_budget_hit'] else ''}"
                f"{', no 1h-TTL writes' if r['mtok_w1h_subagents'] == 0 else ''}"
                f"{machine(r)}")
        lines += ["", "Checks: '1h writes' should be every run (otherwise the agents' cacheTtl did not apply);",
                  "'budget hit' should be 0 (otherwise raise maxTurns or look at that agent)."]
        issues = [(r, i) for r in sorted(rows, key=lambda r: r["start"]) for i in r.get("skill_issues") or []]
        lines += ["", "Skill issues (workarounds the agents reported for the skill's own scripts)"]
        lines += [f"  {r['start'][:10]} {r['slug'][:28]:28} {r.get('skill_version') or '?':14} {i}" for r, i in issues] or ["  none"]
    text = "\n".join(lines) + "\n"
    if out:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text)
    sys.stdout.write(text)


if __name__ == "__main__":
    main(sys.argv[1:])
