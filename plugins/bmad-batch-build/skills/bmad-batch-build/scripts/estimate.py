"""The model of a unit's minutes, which plan-waves.py schedules with.

plan-waves.py's docstring describes the numbers ("Unit minutes"); this module
holds them and the recorded runs they are calibrated from
(~/.claude/bmad-batch-runs/runs.jsonl, BMAD_RUNS_DIR overrides the folder).
"""
import json
import math
import os
import re
import statistics

DEFAULT = {"S": 50, "M": 100, "L": 160}
SPREAD_CAP = 5.0     # the most a p80 factor may be (lane runs measured 4.75x on 2026-11-15)
K = 3                # recorded runs count against this many prior ones
BASE_ITEMS = 40      # minutes before the first item (worktree, install, spec, plan)
# Prior minutes per item, by the kind of item a unit has. Recorded units of the
# kind replace them; only "finding" is measured (sonar-zero-5: 21 -> 85 min,
# 46 -> 140 min), the others are first guesses (RATIONALE.md).
KIND_RATE = {"finding": 2.2, "ac": 10.0, "bug": 8.0, "refactor": 5.0}
DEFAULT_KIND = "ac"  # a unit or recorded unit with no kind: a feature or change, delivering ACs
RATE_FLOOR = 0.5     # the fewest minutes per item, however fast the recorded units were
FIT_MIN = 8          # a project's measured units with items before its own base and rates are fitted
FIT_WINDOW = 60      # the latest such units a fit uses: recent, and the pairwise slopes stay cheap
BIG_FILE = 2500      # lines
BIG_FILE_MIN = 30    # minutes per 1000 lines over BIG_FILE (6500 lines -> 315 min at 64 items)
SPREAD = 1.6         # p80 / p50 until there are measured units
COLD_UNITS = 3       # measured units of a project before its estimates may cut a unit (below: cold)
CALIBRATED_UNITS = 10  # more measured units than this, and beating the baseline, make a project calibrated
COLD_SPREAD = 2.5    # p80 / p50 of a cold project: nothing of it is measured yet
BEAT_MIN = 5         # units with a recorded estimate before the model can be said to beat the baseline
VERIFY_ROUNDS = 2    # full-suite runs every unit pays (its baseline and its final verify)
PLAN_MIN = 20        # minutes of spec and plan on top of the measured install and suites
FIXED_RECENT = 5     # the latest installs and suites of a repository that measure its fixed cost
INSTALL_TOOL = "bg:install"  # the event of a worker's whole install step (bg.sh run <wt> install)
SUITE = re.compile(r"vitest|bun test|npm (run )?test|jest|pytest|--coverage")  # a test command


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


def number(v):
    """v as a positive finite float, or None (missing, zero, negative or not a number)."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if 0 < x < math.inf else None


def samples_of(rows):
    """One dict per measured unit of the recorded runs, oldest first. Rows and
    units that are not well formed are skipped, never fatal."""
    out = []
    for r in rows:
        if not isinstance(r, dict) or not isinstance(r.get("unit_minutes"), list):
            continue
        for u in r["unit_minutes"]:
            if not isinstance(u, dict):
                continue
            size, minutes = size_key(u), number(u.get("min"))
            if size in DEFAULT and minutes:
                out.append({"project": r.get("project"), "size": size, "min": minutes, "kind": kind_of(u),
                            "items": int(number(u.get("items")) or 0), "est": number(u.get("est"))})
    return out


def errors(own):
    """(model error, baseline error, n) of one project's units, oldest first:
    the mean |log(actual / estimate)| of the units that recorded the plan's
    estimate, against the same for the naive baseline (the median of the
    project's units measured before that one), over the n units that have both."""
    model, base = [], []
    for i, s in enumerate(own):
        if s["est"] and i:
            model.append(abs(math.log(s["min"] / s["est"])))
            base.append(abs(math.log(s["min"] / statistics.median(x["min"] for x in own[:i]))))
    if not model:
        return None, None, 0
    return statistics.mean(model), statistics.mean(base), len(model)


def confidence(own):
    """cold, warming or calibrated, from one project's measured units: cold
    under COLD_UNITS, calibrated over CALIBRATED_UNITS when the recorded
    estimates beat the baseline over at least BEAT_MIN units, else warming."""
    if len(own) < COLD_UNITS:
        return "cold"
    err, base, n = errors(own)
    return "calibrated" if len(own) > CALIBRATED_UNITS and n >= BEAT_MIN and err < base else "warming"


def read_profile(root):
    """The project profile under <root> as a dict, or None (no root, no file,
    or one that is not a JSON object)."""
    if not root:
        return None
    try:
        with open(os.path.join(root, ".claude", "bmad-batch-project.json"), encoding="utf-8") as fh:
            prof = json.load(fh)
    except (OSError, ValueError):
        return None
    return prof if isinstance(prof, dict) else None


def norm_path(p):
    """A path to compare: forward slashes, lower case, no trailing slash, and a
    Git Bash /c/... drive written as c:/..."""
    p = str(p or "").replace("\\", "/").rstrip("/").lower()
    return re.sub(r"^/([a-z])(?=/|$)", r"\1:", p)


def command_minutes(root, match, events=None):
    """Minutes of the successful logged commands run in this repository or in
    its worktrees for which match(event) holds, oldest first."""
    if not root:
        return []
    base = norm_path(os.path.normpath(root))
    got = []
    for e in read_jsonl("events.jsonl") if events is None else events:
        if not isinstance(e, dict):
            continue
        cwd, sec = norm_path(e.get("cwd")), number(e.get("sec"))
        if e.get("rc") == 0 and sec and (cwd == base or cwd.startswith(base + "/")) and match(e):
            got.append(sec / 60)
    return got


def is_suite(e):
    return bool(SUITE.search(str(e.get("cmd") or "")))


def fixed_cost(root, prof=None, events=None):
    """(minutes, source): what every unit of this repository pays before its
    first item, measured from its latest FIXED_RECENT installs and test runs
    in the heavy-command log: install + VERIFY_ROUNDS x suite + PLAN_MIN.
    (None, why) until they are measured; a profile with no install (or no
    suite) needs no measurement of it."""
    if not root:
        return None, "no --root"
    events = read_jsonl("events.jsonl") if events is None else events
    inst = command_minutes(root, lambda e: e.get("tool") == INSTALL_TOOL, events)[-FIXED_RECENT:]
    suite = command_minutes(root, is_suite, events)[-FIXED_RECENT:]
    prof = prof or {}
    if not inst and (not prof or prof.get("install")):
        return None, "no install measured in this repository yet"
    if not suite and (not prof or prof.get("suite")):
        return None, "no test run measured in this repository yet"
    i = statistics.median(inst) if inst else 0
    s = statistics.median(suite) if suite else 0
    return round(i + VERIFY_ROUNDS * s + PLAN_MIN), \
        f"measured: install {i:.0f} + {VERIFY_ROUNDS} x suite {s:.0f} + {PLAN_MIN} plan"


def blend(prior, got):
    """Recorded values move the prior from the first one on, a median at a time."""
    if not got:
        return prior
    return (len(got) * statistics.median(got) + K * prior) / (len(got) + K)


def quantile(values, q):
    s = sorted(values)
    return s[max(math.ceil(q * len(s)) - 1, 0)]


def kind_of(u):
    """The kind of a unit's items: finding, ac, bug or refactor (DEFAULT_KIND
    when it has none or another)."""
    k = str(u.get("kind") or "").strip().lower()
    return k if k in KIND_RATE else DEFAULT_KIND


def fit(samples):
    """(base, {kind: rate}) fitted to units with items, robustly: a kind's rate
    is the median slope over pairs of its units with different item counts
    (Theil-Sen), at least RATE_FLOOR; the base is the median of minutes less
    rate x items over the units of those kinds, at least 0. (None, {}) when no
    kind has two different item counts."""
    by_kind = {}
    for s in samples:
        if s["items"]:
            by_kind.setdefault(s["kind"], []).append(s)
    rate = {}
    for kind, group in by_kind.items():
        slopes = [(b["min"] - a["min"]) / (b["items"] - a["items"])
                  for i, a in enumerate(group) for b in group[i + 1:] if b["items"] != a["items"]]
        if slopes:
            rate[kind] = max(statistics.median(slopes), RATE_FLOOR)
    if not rate:
        return None, {}
    base = statistics.median(s["min"] - rate[k] * s["items"] for k in rate for s in by_kind[k])
    return max(base, 0), rate


def calibration(project=None, rows=None, fixed=None):
    """The model of unit minutes: size minutes, the minutes before the first
    item (the measured fixed cost when there is one), minutes per item of
    each kind, p80/p50 and the project's confidence state."""
    samples = samples_of(read_jsonl("runs.jsonl") if rows is None else rows)
    mine = [s for s in samples if project and s["project"] == project]
    base, base_source = (fixed, "measured fixed cost") if fixed else (BASE_ITEMS, "default")
    fitted = {}
    with_items = [s for s in mine if s["items"]][-FIT_WINDOW:]
    if len(with_items) >= FIT_MIN:
        fit_base, fitted = fit(with_items)
        if fitted:
            base, base_source = round(fit_base), f"fitted to {len(with_items)} units of {project}"
    size, source = {}, {}
    for name, default in DEFAULT.items():
        g = [s["min"] for s in samples if s["size"] == name]
        p = [s["min"] for s in mine if s["size"] == name]
        size[name] = round(blend(blend(default, g), p))
        source[name] = "default" if not g else f"measured n={len(g)}" + (f", {len(p)} in {project}" if p else "")

    def rates(group, kind):
        return [(s["min"] - base) / s["items"] for s in group if s["items"] and s["kind"] == kind]
    rate, rate_source = {}, {}
    for kind, prior in KIND_RATE.items():
        if kind in fitted:
            rate[kind], rate_source[kind] = fitted[kind], base_source
            continue
        g, p = rates(samples, kind), rates(mine, kind)
        rate[kind] = max(blend(blend(prior, g), p), RATE_FLOOR)
        rate_source[kind] = f"measured n={len(g)}" if g else "default"
    ratios = []
    for name in DEFAULT:
        got = [s["min"] for s in samples if s["size"] == name]
        if len(got) >= 3:
            m = statistics.median(got)
            ratios += [x / m for x in got]
    state = confidence(mine)
    spread = COLD_SPREAD if state == "cold" else SPREAD
    if state != "cold" and len(ratios) >= 5:
        q = min(max(quantile(ratios, 0.8), 1.2), SPREAD_CAP)
        spread = (len(ratios) * q + K * SPREAD) / (len(ratios) + K)
    return {"size": size, "source": source, "base": base, "base_source": base_source, "rate": rate,
            "rate_source": rate_source,
            "spread": round(spread, 2),
            "units": len(samples), "state": state, "measured": len(mine)}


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
    t = model["base"] + model["rate"][kind_of(u)] * items
    if root:
        for f in u.get("files") or []:
            n = file_lines(root, f)
            if n > BIG_FILE:
                t += BIG_FILE_MIN * (n - BIG_FILE) / 1000
    return max(30, round(t))


def size_key(u):
    """The size whose minutes the model has: XL is scheduled as L."""
    return "L" if u.get("size") == "XL" else u.get("size")
