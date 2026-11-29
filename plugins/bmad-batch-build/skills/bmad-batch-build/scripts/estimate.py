"""The model of a unit's minutes, which plan-waves.py schedules with.

plan-waves.py's docstring describes the numbers ("Unit minutes"); this module
holds them and the recorded runs they are calibrated from
(~/.claude/bmad-batch-runs/runs.jsonl, BMAD_RUNS_DIR overrides the folder).
"""
import json
import math
import os
import statistics

DEFAULT = {"S": 50, "M": 100, "L": 160}
SPREAD_CAP = 5.0     # the most a p80 factor may be (lane runs measured 4.75x on 2026-11-15)
K = 3                # recorded runs count against this many prior ones
BASE_ITEMS = 40      # minutes before the first item (worktree, install, spec, plan)
PER_ITEM = 2.2      # minutes per item (sonar-zero-5: 21 -> 85 min, 46 -> 140 min)
BIG_FILE = 2500      # lines
BIG_FILE_MIN = 30    # minutes per 1000 lines over BIG_FILE (6500 lines -> 315 min at 64 items)
SPREAD = 1.6         # p80 / p50 until there are measured units


def store():
    return os.environ.get("BMAD_RUNS_DIR") or os.path.expanduser("~/.claude/bmad-batch-runs")


def read_jsonl(name):
    rows, path = [], os.path.join(store(), name)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    return rows


def samples_of(rows):
    """One dict per measured unit of the recorded runs."""
    out = []
    for r in rows:
        for u in r.get("unit_minutes") or []:
            if u.get("size") in DEFAULT and u.get("min"):
                out.append({"project": r.get("project"), "size": u["size"], "min": u["min"],
                            "items": u.get("items") or 0, "est": u.get("est")})
    return out


def blend(prior, got):
    """Recorded values move the prior from the first one on, a median at a time."""
    if not got:
        return prior
    return (len(got) * statistics.median(got) + K * prior) / (len(got) + K)


def quantile(values, q):
    s = sorted(values)
    return s[max(math.ceil(q * len(s)) - 1, 0)]


def calibration(project=None, rows=None):
    """The model of unit minutes: size minutes, minutes per item, p80/p50."""
    samples = samples_of(read_jsonl("runs.jsonl") if rows is None else rows)
    mine = [s for s in samples if project and s["project"] == project]
    size, source = {}, {}
    for name, default in DEFAULT.items():
        g = [s["min"] for s in samples if s["size"] == name]
        p = [s["min"] for s in mine if s["size"] == name]
        size[name] = round(blend(blend(default, g), p))
        source[name] = "default" if not g else f"measured n={len(g)}" + (f", {len(p)} in {project}" if p else "")

    def rates(group):
        return [(s["min"] - BASE_ITEMS) / s["items"] for s in group if s["items"] and s["min"] > BASE_ITEMS + 10]
    g, p = rates(samples), rates(mine)
    per_item = min(max(blend(blend(PER_ITEM, g), p), 0.5), 8.0)
    ratios = []
    for name in DEFAULT:
        got = [s["min"] for s in samples if s["size"] == name]
        if len(got) >= 3:
            m = statistics.median(got)
            ratios += [x / m for x in got]
    spread = SPREAD
    if len(ratios) >= 5:
        q = min(max(quantile(ratios, 0.8), 1.2), SPREAD_CAP)
        spread = (len(ratios) * q + K * SPREAD) / (len(ratios) + K)
    return {"size": size, "source": source, "per_item": per_item,
            "per_item_source": f"measured n={len(g)}" if g else "default", "spread": round(spread, 2),
            "units": len(samples)}


def file_lines(root, path):
    try:
        with open(os.path.join(root, path), "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def unit_minutes(u, model, root=None):
    """A unit's expected minutes: from its items (and big files) when it has
    them, else from its size."""
    items = u.get("items") or 0
    if items <= 0:
        return model["size"][size_key(u)]
    t = BASE_ITEMS + model["per_item"] * items
    if root:
        for f in u.get("files") or []:
            n = file_lines(root, f)
            if n > BIG_FILE:
                t += BIG_FILE_MIN * (n - BIG_FILE) / 1000
    return max(30, round(t))


def size_key(u):
    """The size whose minutes the model has: XL is scheduled as L."""
    return "L" if u.get("size") == "XL" else u.get("size")
