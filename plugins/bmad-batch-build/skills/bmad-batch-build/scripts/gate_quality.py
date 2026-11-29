"""The quality half of the unit gate: check-unit.sh runs it after its trace checks.

usage: python gate_quality.py <worktree> <branch> <base rev> <spec>
                              [--intake <intake.md> --unit <id>] [--no-tests]

Prints one NOT READY reason per line, each naming what to fix, and exits 0
when there is none, 1 when there is one, and 3 when a check could not run
(check-unit.sh then fails the unit on that). Every check runs only where its
data exists, so a run without an intake, a project without tests and one
without coverage are judged on what they have:

- Triage dispositions. Every finding row under `## Review Triage Log`
  (bmad-build-auto step 04: - `[verdict]` `[route]` <finding> — <evidence>)
  has a route: patch, reject or defer (intent_gap and bad_spec loop back). A
  reject gives its reason after the dash. A defer names its ticket (#123,
  AB#123 or an issue or work item URL) or is counted in the spec's `deferred:` frontmatter list,
  which step 04 appends to; a row whose evidence starts with `carried` was
  recorded by an earlier pass. The last pass routes nothing to intent_gap or
  bad_spec: either one changes the code or the intent after the review.
- Acceptance tests (with --intake and --unit, unless --no-tests). Each AC of
  the unit is named by a test this unit added or changed: a spec line that
  names the AC and a changed test file (the `## Acceptance Tests` lines), or
  an added line in a changed test file that names the AC. A unit the intake
  does not list (a straggler remainder) has no ACs of its own to map.
- Changed-line coverage. When an lcov file in the worktree (lcov.info or
  *.lcov, up to 4 folders deep) is newer than the unit's last code commit, at
  least COVERAGE_MIN of the changed executable lines it records were hit. An
  older lcov describes other code and is ignored, as is a project with none.

Paths outside the unit's own work (_bmad-output: the spec and evidence) are
left out of the test and coverage checks.
"""
import importlib.util
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import intake as intake_mod  # noqa: E402  (the frozen intake's parser)

# One triage row. review-findings.py reads the same rows.
FINDING = re.compile(r"^\s*-\s*`\[([\w-]+)\]`\s*`\[?([\w-]+)\]?`\s*(?:[(\[]([\w-]+)[)\]])?\s*(.*)$")
ROUTES = {"patch", "reject", "defer", "intent_gap", "bad_spec"}
LOOPBACK = {"intent_gap", "bad_spec"}
EVIDENCE = re.compile(r"\s(?:—|–|--?)\s+")
TICKET = re.compile(r"(?<![\w#])(?:AB)?#\d+\b|https?://\S+/(?:issues|_workitems/edit|browse)/\S+")
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*\.py$|_test\.(py|go)$"
                       r"|\.(test|spec)\.[cm]?[jt]sx?$|Tests?\.(cs|java|kt)$|_spec\.rb$")
PATH_TOKEN = re.compile(r"[\w@.\\/-]+\.\w+")
COVERAGE_MIN = 0.8   # SonarQube's default quality gate for new code
LCOV_DEPTH = 4
LCOV_MAX_BYTES = 64 * 1024 * 1024
OWN = "_bmad-output/"


def rel(path):
    """A path as git prints it: forward slashes, no leading ./ (a leading dot of a name stays)."""
    return re.sub(r"^(\./)+", "", path.replace("\\", "/"))


def git(wt, *args):
    r = subprocess.run(["git", "-C", wt, "-c", "core.quotePath=false", *args], capture_output=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def snip(text, n=60):
    text = " ".join(text.split()).replace(";", ",")  # check-unit.sh joins the reasons with ;
    return text if len(text) <= n else text[:n - 3] + "..."


def listed(items, n=3):
    shown = ", ".join(f"'{snip(i)}'" for i in items[:n])
    return shown + (f" (+{len(items) - n} more)" if len(items) > n else "")


# ---------------------------------------------------------------- triage

def split_spec(text):
    """(frontmatter lines, body) of a spec, HTML comments removed from the body."""
    lines = text.replace("\r\n", "\n").split("\n")
    front = []
    if lines and lines[0].startswith("---"):
        end = next((i for i in range(1, len(lines)) if lines[i].startswith("---")), None)
        if end is not None:
            front, lines = lines[1:end], lines[end + 1:]
    return front, re.sub(r"<!--.*?-->", "", "\n".join(lines), flags=re.S)


def deferred_count(front):
    """Items of the frontmatter's `deferred:` list (each starts with `- summary:`)."""
    count, inside = 0, False
    for line in front:
        if re.match(r"^deferred\s*:", line):
            inside = True
            continue
        if inside and line[:1] not in (" ", "\t", "-", ""):
            break
        if inside and re.match(r"^\s*-\s+summary\s*:", line):
            count += 1
    return count


def review_passes(body):
    """The rows of each `### ... Review pass` entry, oldest first. A row is a
    bullet that starts with a backtick, or a bullet one level under
    `- findings:` (a deeper bullet is a note on the row above it)."""
    section = re.search(r"^## Review Triage Log[ \t]*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    passes = []
    for line in (section.group(1) if section else "").split("\n"):
        if re.match(r"^###\s.*Review pass", line):
            passes.append([])
            nested = level = None
            continue
        if not passes:
            continue
        m = re.match(r"^(\s*)-\s*findings\s*:", line, re.I)
        if m:
            nested, level = len(m.group(1)), None
            continue
        bullet = re.match(r"^(\s*)-\s+(.*)$", line)
        if not bullet:
            continue
        indent = len(bullet.group(1))
        if nested is not None and indent > nested and level is None:
            level = indent
        if bullet.group(2).startswith("`") or (level is not None and indent == level):
            passes[-1].append(line)
    return passes


def triage_reasons(spec_text):
    front, body = split_spec(spec_text)
    passes = review_passes(body)
    no_route, no_reason, untracked, open_last = [], [], [], []
    for i, rows in enumerate(passes):
        for row in rows:
            m = FINDING.match(row)
            route = m.group(2) if m else None
            if route not in ROUTES:
                no_route.append(row.strip().lstrip("- "))
                continue
            text = m.group(4)
            parts = EVIDENCE.split(text, 1)
            evidence = parts[1] if len(parts) == 2 else ""
            if route == "reject" and not re.search(r"\w", evidence):
                no_reason.append(text)
            elif route == "defer" and not evidence.lower().startswith("carried") and not TICKET.search(text):
                untracked.append(text)
            elif route in LOOPBACK and i == len(passes) - 1:
                open_last.append(f"{text} ({route})")
    reasons = []
    if no_route:
        reasons.append(f"triage row with no disposition {listed(no_route)}: give each row its route "
                       "(`patch`, `reject` or `defer`) after its verdict")
    if no_reason:
        reasons.append(f"rejected finding with no reason {listed(no_reason)}: write why it was rejected after "
                       "the dash (`— <reason>`)")
    if len(untracked) > deferred_count(front):
        reasons.append(f"{len(untracked)} deferred finding(s), {deferred_count(front)} in the spec's deferred: list "
                       f"{listed(untracked)}: add each to `deferred:` as step-04-review.md says, or name its "
                       "ticket (#<id>) in the row")
    if open_last:
        reasons.append(f"the last review pass left {listed(open_last)} open: the code or intent changed after "
                       "that review, so finish the loop and run step-04-review.md again")
    return reasons


# ---------------------------------------------------------------- acceptance tests

def changed_files(wt, base, branch):
    out = git(wt, "diff", "--name-only", "--diff-filter=d", "-z", f"{base}...{branch}")
    return [p for p in out.split("\0") if p and not p.startswith(OWN)]


def ac_reasons(wt, base, branch, spec_text, intake, unit):
    text = intake_mod.read(intake)
    uid = intake_mod.norm_unit(unit)
    found = [u for u in intake_mod.units(text) if u["id"] == uid]
    acs = found[0]["acs"] if found else []
    if not acs:
        return []
    tests = [p for p in changed_files(wt, base, branch) if TEST_FILE.search(p)]
    added = ""
    if tests:
        added = "\n".join(ln[1:] for ln in git(wt, "diff", "-U0", "--no-color", f"{base}...{branch}", "--", *tests)
                          .split("\n") if ln.startswith("+") and not ln.startswith("+++"))

    def names_test(line):
        toks = [rel(t) for t in PATH_TOKEN.findall(line)]
        return any(t and (f == t or f.endswith("/" + t)) for f in tests for t in toks)

    spec_lines = split_spec(spec_text)[1].split("\n")
    missing = []
    for ac in acs:
        pat = re.compile(rf"(?<![\w-]){re.escape(ac)}(?!\d)")
        if pat.search(added) or any(pat.search(ln) and names_test(ln) for ln in spec_lines):
            continue
        missing.append(ac)
    if not missing:
        return []
    return [f"no test this unit changed names {', '.join(missing)}: add a test for each and list it in the "
            f"spec's `## Acceptance Tests` as `- {missing[0]}: <test file> <test name>`, or put the AC id in "
            "the test's name"]


# ---------------------------------------------------------------- coverage

def lcov_parse():
    spec = importlib.util.spec_from_file_location("lcov_gaps", os.path.join(HERE, "lcov-gaps.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.parse


def lcov_files(wt, newer_than):
    out = []
    for dirpath, dirs, files in os.walk(wt):
        depth = os.path.relpath(dirpath, wt).count(os.sep) + (dirpath != wt)
        dirs[:] = [] if depth >= LCOV_DEPTH else [d for d in dirs if d not in (
            "node_modules", ".git", ".claude", "_bmad", "_bmad-output")]
        for f in files:
            p = os.path.join(dirpath, f)
            if (f == "lcov.info" or f.endswith(".lcov")) and os.path.getmtime(p) >= newer_than \
                    and os.path.getsize(p) <= LCOV_MAX_BYTES:
                out.append(p)
    return sorted(out)


def changed_lines(wt, base, branch):
    """{path: {line numbers}} added or changed by the unit, in source files only."""
    out, path = {}, None
    for line in git(wt, "diff", "-U0", "--no-color", "--no-renames", f"{base}...{branch}").split("\n"):
        if line.startswith("+++ "):
            p = line[4:].rstrip("\t")  # git ends a name that holds a space with a tab
            path = p[2:] if p.startswith("b/") else None
            if path and (path.startswith(OWN) or TEST_FILE.search(path)):
                path = None
        elif path and line.startswith("@@"):
            m = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", line)
            if m:
                start, n = int(m.group(1)), int(m.group(2) or 1)
                out.setdefault(path, set()).update(range(start, start + n))
    return out


def same_file(changed, recorded, wt):
    r = recorded.replace("\\", "/")
    root = wt.replace("\\", "/").rstrip("/") + "/"
    if r.lower().startswith(root.lower()):
        r = r[len(root):]
    r = rel(r)
    return changed == r or changed.endswith("/" + r) or r.endswith("/" + changed)


def coverage_reasons(wt, base, branch):
    last = git(wt, "log", "-1", "--format=%ct", f"{base}..{branch}", "--", ".", ":(exclude)_bmad-output").strip()
    if not last:
        return []
    lcovs = lcov_files(wt, int(last))
    if not lcovs:
        return []
    parse = lcov_parse()
    records = []
    for p in lcovs:
        with open(p, encoding="utf-8", errors="replace") as fh:
            records += parse(fh.read())
    hit, missed = 0, {}
    for path, lines in sorted(changed_lines(wt, base, branch).items()):
        da = {}
        for rec in records:
            if same_file(path, rec["path"], wt):
                for n, h in rec["da"].items():
                    da[n] = da.get(n, 0) + h
        for n in sorted(lines & set(da)):
            if da[n]:
                hit += 1
            else:
                missed.setdefault(path, []).append(n)
    miss = sum(len(v) for v in missed.values())
    if not hit + miss or hit / (hit + miss) >= COVERAGE_MIN:
        return []
    where = " | ".join(f"{p}: {', '.join(map(str, ns[:8]))}{' ...' if len(ns) > 8 else ''}"
                      for p, ns in list(missed.items())[:3])
    names = ", ".join(os.path.relpath(p, wt).replace("\\", "/") for p in lcovs)
    return [f"changed lines {hit}/{hit + miss} covered ({100 * hit // (hit + miss)}%, under "
            f"{int(COVERAGE_MIN * 100)}%) by {names}: uncovered {where}: add tests that run them, then run the "
            "coverage again"]


# ---------------------------------------------------------------- main

def reasons(wt, branch, base, spec, intake=None, unit=None, tests=True):
    with open(spec, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    out = triage_reasons(text)
    if intake and unit and tests:
        out += ac_reasons(wt, base, branch, text, intake, unit)
    return out + coverage_reasons(wt, base, branch)


def main(argv):
    opts, pos, i = {}, [], 0
    while i < len(argv):
        if argv[i] in ("--intake", "--unit") and i + 1 < len(argv):
            opts[argv[i][2:]] = argv[i + 1]
            i += 2
            continue
        if argv[i] == "--no-tests":
            opts["no-tests"] = True
        else:
            pos.append(argv[i])
        i += 1
    if len(pos) != 4:
        print(__doc__.strip().splitlines()[2].strip(), file=sys.stderr)
        return 2
    try:
        found = reasons(*pos, intake=opts.get("intake"), unit=opts.get("unit"), tests=not opts.get("no-tests"))
    except Exception as e:  # exit 1 means "reasons found": a crash must not look like one, or like a pass
        print(f"gate_quality.py failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 3
    for r in found:
        print(r)
    return 1 if found else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
