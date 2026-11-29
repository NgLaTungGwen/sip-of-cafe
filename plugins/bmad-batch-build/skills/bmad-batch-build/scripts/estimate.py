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
FIT_MIN = 8          # a project's measured units with items (and no big file) before its own base and rates are fitted
FIT_WINDOW = 60      # the latest such units a fit uses: recent, and the pairwise slopes stay cheap
BIG_FILE = 2500      # lines
BIG_FILE_MIN = 30    # minutes per 1000 lines over BIG_FILE (6500 lines -> 315 min at 64 items): the prior
# Units with big files (big_lines > 0) a project needs before its own big-file
# rate is fitted: a rate from fewer is one or two odd units, not the project.
BIG_FIT_MIN = 5
POOL_WEIGHT = 3      # the most units a similar project's values count for: a weak prior, at most half
COLD_UNITS = 3       # measured units of a project before its estimates may cut a unit (below: cold)
CALIBRATED_UNITS = 10  # more measured units than this, and beating the baseline, make a project calibrated
COLD_SPREAD = 2.5    # p80 / p50 of a cold project: nothing of it is measured yet
BEAT_MIN = 5         # units with a recorded estimate before the model can be said to beat the baseline
DRIFT_WINDOW = 5     # the latest units with a recorded estimate that drift detection compares with the older ones
DRIFT_RATIO = 1.5    # their mean log error over the older units' that counts as drift
DRIFT_KEEP = 8       # the latest units of a drifting project that still train its model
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
                # big_lines: a row from before 0.23.1 has none and counts as 0.
                out.append({"project": r.get("project"), "size": size, "min": minutes, "kind": kind_of(u),
                            "items": int(number(u.get("items")) or 0), "est": number(u.get("est")),
                            "big_lines": int(number(u.get("big_lines")) or 0)})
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


def gate(own):
    """beats, worse or unproven: whether the estimates recorded for this
    project's units beat its naive baseline, over at least BEAT_MIN units."""
    err, base, n = errors(own)
    if n < BEAT_MIN:
        return "unproven"
    return "beats" if err < base else "worse"


def drifting(own):
    """True when the latest DRIFT_WINDOW units with a recorded estimate erred
    DRIFT_RATIO times more, on average, than the ones before them (at least
    as many)."""
    errs = [abs(math.log(s["min"] / s["est"])) for s in own if s["est"]]
    if len(errs) < 2 * DRIFT_WINDOW:
        return False
    recent, older = errs[-DRIFT_WINDOW:], errs[:-DRIFT_WINDOW]
    return statistics.mean(recent) > DRIFT_RATIO * statistics.mean(older)


def confidence(own):
    """cold, warming or calibrated, from one project's measured units: cold
    under COLD_UNITS, calibrated over CALIBRATED_UNITS when the recorded
    estimates beat the baseline (gate) and are not drifting, else warming."""
    if len(own) < COLD_UNITS:
        return "cold"
    return "calibrated" if len(own) > CALIBRATED_UNITS and gate(own) == "beats" and not drifting(own) else "warming"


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


RUNNER_WORDS = {"npx", "bunx", "pnpm", "yarn", "npm", "exec", "run", "dlx", "--"}  # not the test runner itself


def stack_of(prof):
    """What makes two projects similar, from the profile: the package manager
    (the first install command's first word), the full-suite command and the
    test runner (the targeted test command's first word that is not a
    launcher). None without a profile; a field it lacks is None."""
    if not prof:
        return None
    install = prof.get("install") if isinstance(prof.get("install"), list) else []
    first = install[0] if install and isinstance(install[0], dict) else {}
    suite = prof.get("suite") if isinstance(prof.get("suite"), dict) else {}
    targeted = prof.get("targeted") if isinstance(prof.get("targeted"), dict) else {}
    words = str(targeted.get("test") or "").split()
    return {"pm": (str(first.get("cmd") or "").split() or [None])[0],
            "suite": " ".join(str(suite.get("cmd") or "").split()) or None,
            "runner": next((w for w in words if w.lower() not in RUNNER_WORDS), None)}


def similar(a, b):
    """True when two stacks name the same package manager, suite command and
    test runner, all known. A missing stack or field is never similar."""
    return isinstance(a, dict) and isinstance(b, dict) and all(
        a.get(k) and a.get(k) == b.get(k) for k in ("pm", "suite", "runner"))


def model_path(project):
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", str(project)) or "_"
    return os.path.join(store(), "models", safe + ".json")


def load_model(project):
    """The stored model of a project (models/<project>.json in the run store),
    or {} when there is none or it is not readable."""
    try:
        with open(model_path(project), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) and data.get("project") == project else {}


def save_model(project, data):
    path = model_path(project)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(dict(data, project=project), fh, indent=2)
    os.replace(tmp, path)


def stacks():
    """{project: stack} of every stored project model."""
    out = {}
    folder = os.path.join(store(), "models")
    for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else []:
        try:
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and data.get("project"):
            out[data["project"]] = data.get("stack")
    return out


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


def fixed_cost(root, prof=None, events=None, since=None):
    """(minutes, source): what every unit of this repository pays before its
    first item, measured from its latest FIXED_RECENT installs and test runs
    in the heavy-command log (those that ended at or after since, an ISO time,
    when the profile changed): install + VERIFY_ROUNDS x suite + PLAN_MIN.
    (None, why) until they are measured; a profile with no install (or no
    suite) needs no measurement of it."""
    if not root:
        return None, "no --root"
    events = read_jsonl("events.jsonl") if events is None else events
    if since:
        events = [e for e in events if isinstance(e, dict) and str(e.get("end") or "") >= since]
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


def big_fit(samples, base, rate):
    """(minutes per 1000 big-file lines, n) from units with items: the median
    slope (Theil-Sen) of what their items leave unexplained (minutes less
    base and rate x items) over pairs of units with different big_lines, at
    least 0, and n the units with big files. (None, n) under BIG_FIT_MIN, or
    when no two units differ in big_lines."""
    big = [s for s in samples if s["big_lines"] > 0]
    if len(big) < BIG_FIT_MIN:
        return None, len(big)
    pts = [(s["big_lines"] / 1000, s["min"] - base - rate[s["kind"]] * s["items"]) for s in samples]
    slopes = [(b[1] - a[1]) / (b[0] - a[0]) for i, a in enumerate(pts) for b in pts[i + 1:] if b[0] != a[0]]
    return (max(statistics.median(slopes), 0) if slopes else None), len(big)


def pooled(prior, got):
    """A prior moved by similar projects' values: they count as at most
    POOL_WEIGHT units, so they can move it no more than half way."""
    if not got:
        return prior
    w = min(len(got), POOL_WEIGHT)
    return (w * statistics.median(got) + K * prior) / (w + K)


def calibration(project=None, rows=None, fixed=None, stack=None, project_stacks=None):
    """The model of one project's unit minutes: size minutes and minutes per
    item of each kind, the minutes before the first item (the measured fixed
    cost when there is one, fitted once there are FIT_MIN units without a big
    file), minutes per 1000 big-file lines (big_fit), p80/p50,
    the project's confidence state, drift and accuracy gate, and whether its
    estimates may cut a unit. Only this project's own units train it (only
    the latest DRIFT_KEEP while it drifts); other projects whose profile
    stack is the same (project_stacks maps project -> stack, stack is this
    one's) give its kinds a weak prior, each kind only from units of the
    same kind."""
    samples = samples_of(read_jsonl("runs.jsonl") if rows is None else rows)
    own = [s for s in samples if project and s["project"] == project]
    drift = drifting(own)
    # A drifting project trains on its latest units only.
    mine = own[-DRIFT_KEEP:] if drift else own
    pool = [s for s in samples if s["project"] != project and similar(stack, (project_stacks or {}).get(s["project"]))]
    base, base_source = (fixed, "measured fixed cost") if fixed else (BASE_ITEMS, "default")
    fitted = {}
    with_items = [s for s in mine if s["items"]][-FIT_WINDOW:]
    # Base and item rates come from units without a big file: a big file's
    # minutes belong to the big-file rate, fitted below, not to the items.
    plain = [s for s in with_items if not s["big_lines"]]
    if len(plain) >= FIT_MIN:
        fit_base, fitted = fit(plain)
        if fitted:
            base, base_source = round(fit_base), f"fitted to {len(plain)} units of {project}"

    def source(g, p):
        return ", ".join([f"{len(p)} in {project}"] * bool(p) + [f"{len(g)} similar"] * bool(g)) or "default"
    size, size_source = {}, {}
    for kind in KIND_RATE:
        size[kind], size_source[kind] = {}, {}
        for name, default in DEFAULT.items():
            g = [s["min"] for s in pool if s["size"] == name and s["kind"] == kind]
            p = [s["min"] for s in mine if s["size"] == name]
            size[kind][name] = round(blend(pooled(default, g), p))
            size_source[kind][name] = source(g, p)

    def rates(group, kind):
        return [(s["min"] - base) / s["items"] for s in group
                if s["items"] and s["kind"] == kind and not s["big_lines"]]
    rate, rate_source = {}, {}
    for kind, prior in KIND_RATE.items():
        if kind in fitted:
            rate[kind], rate_source[kind] = fitted[kind], base_source
            continue
        g, p = rates(pool, kind), rates(mine, kind)
        rate[kind] = max(blend(pooled(prior, g), p), RATE_FLOOR)
        rate_source[kind] = source(g, p)
    # The big-file rate, from the same window of units with items as the fit,
    # moved off BIG_FILE_MIN as blend() moves a prior: n units against K.
    slope, n_big = big_fit(with_items, base, rate)
    where = project or "no project"
    big_rate, big_source = BIG_FILE_MIN, f"default; {n_big} of {BIG_FIT_MIN} units with big files in {where}"
    if slope is not None:
        big_rate = (n_big * slope + K * BIG_FILE_MIN) / (n_big + K)
        big_source = f"fitted to {n_big} units with big files in {where}"
    state, verdict = confidence(own), gate(own)
    model = {"size": size, "size_source": size_source, "base": base, "base_source": base_source, "rate": rate,
             "rate_source": rate_source, "big_rate": big_rate, "big_source": big_source, "state": state,
             "measured": len(own), "drift": drift, "gate": verdict,
             # The estimates may cut a unit only once measured, and never while they lose to the baseline.
             "cut": state != "cold" and verdict != "worse"}
    model["spread"] = COLD_SPREAD
    if model["state"] != "cold":
        # How far this project's units ran past what the model says of them.
        ratios = [s["min"] / unit_minutes(s, model) for s in mine]
        q = min(max(order_stat(ratios), 1.2), SPREAD_CAP)
        model["spread"] = round((len(ratios) * q + K * COLD_SPREAD) / (len(ratios) + K), 2)
    return model


def order_stat(values, q=0.8):
    """The ceil((n+1) q)-th smallest value: a p80 that n samples cover with
    80% confidence for the next one (conformal quantile). For n up to 8 that
    is the largest value."""
    s = sorted(values)
    return s[min(math.ceil((len(s) + 1) * q), len(s)) - 1]


def file_lines(root, path):
    try:
        with open(os.path.join(root, path), "rb") as fh:
            return sum(1 for _ in fh)
    except OSError:
        return 0


def big_lines(u, root):
    """The lines beyond BIG_FILE summed over the unit's files under root (each
    file once). Without a root, a recorded unit's own big_lines, else None:
    unknown, not 0."""
    if not root:
        return u.get("big_lines")
    return sum(max(file_lines(root, f) - BIG_FILE, 0) for f in dict.fromkeys(u.get("files") or []))


def unit_minutes(u, model, root=None):
    """A unit's expected minutes: from its items (and big files) when it has
    them, else from its size."""
    items = u.get("items") or 0
    if items <= 0:
        return model["size"][kind_of(u)][size_key(u)]
    t = model["base"] + model["rate"][kind_of(u)] * items
    t += model.get("big_rate", BIG_FILE_MIN) * (big_lines(u, root) or 0) / 1000
    return max(30, round(t))


def size_key(u):
    """The size whose minutes the model has: XL is scheduled as L."""
    return "L" if u.get("size") == "XL" else u.get("size")
