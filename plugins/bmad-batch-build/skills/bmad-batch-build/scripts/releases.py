"""The skill's releases: which one a rollback restores, and the log of every
ship and rollback. ship-enhancement.sh runs it.

usage: python releases.py target <release worktree> <plugin dir> [<version>]

Prints "<version> <commit>": the release a rollback restores and the commit
that released it. Releases are read from the worktree's first-parent history
(main's own merges and ship commits): a release is the first commit whose
version (the higher of VERSION and plugin.json, which drifted apart before
0.21.6) differs from its parent's. With <version>, that release; it must be
older than the current one. Without it, the release before the current one,
or, when the current one is itself a rollback ("Restores <v>." in its
message), the release before <v>, so a second rollback goes further back
instead of re-shipping what the first one removed. Exits 1, printing why,
when there is no such release.

usage: python releases.py record <store> ship|rollback <version> <commit>
           [--branch <enhance branch>] [--restores <version>] [--install-exit <code>]

Appends one JSON line to <store>/releases.jsonl: the action, version,
commit, UTC time, the branch shipped or the version restored, the
install-skill.py exit code, and what each place now runs: the user-scope
plugin's version (from ~/.claude/plugins/installed_plugins.json) and, for
every project in install/installs.json, the VERSION of its copied skill
(null when it has none, as with the plugin). enhance-log.md keeps the
human-readable line.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys


VERSION = re.compile(r"\d+\.\d+\.\d+$")


def vkey(v):
    return tuple(int(x) for x in v.split("."))


def git(repo, *args):
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8")
    return r.stdout if r.returncode == 0 else None


def version_at(repo, plugin, commit):
    """The release version at a commit: the higher of VERSION and plugin.json."""
    found = []
    text = git(repo, "show", f"{commit}:{plugin}/skills/bmad-batch-build/VERSION") or ""
    found += text.split()[:1]
    try:
        found.append(str(json.loads(git(repo, "show", f"{commit}:{plugin}/.claude-plugin/plugin.json"))["version"]))
    except (ValueError, KeyError, TypeError):
        pass
    found = [v for v in found if VERSION.match(v)]
    return max(found, key=vkey) if found else None


def releases(repo, plugin):
    """[(version, commit)] newest first, one per release."""
    log = git(repo, "log", "--first-parent", "--format=%H", "HEAD", "--",
              f"{plugin}/.claude-plugin/plugin.json", f"{plugin}/skills/bmad-batch-build/VERSION")
    out = []
    for commit in (log or "").split():
        v = version_at(repo, plugin, commit)
        if v is None:
            continue
        if out and out[-1][0] == v:
            out[-1] = (v, commit)  # an older commit of the same version: closer to its release
        else:
            out.append((v, commit))
    return out


def target(repo, plugin, version=None):
    rel = releases(repo, plugin)
    if not rel:
        return None, "no release found in the history"
    current = rel[0][0]
    if version:
        hit = next((r for r in rel if r[0] == version), None)
        if hit is None:
            return None, f"no release {version} in main's history (releases: {', '.join(r[0] for r in rel[:8])} ...)"
        if vkey(version) >= vkey(current):
            return None, f"{version} is not older than the current release {current}"
        return hit, None
    start = 0
    m = re.search(r"^Restores (\d+\.\d+\.\d+)\.\r?$", git(repo, "log", "-1", "--format=%B", rel[0][1]) or "", re.M)
    if m:
        start = next((i for i, r in enumerate(rel) if r[0] == m.group(1)), 0)
    if start + 1 >= len(rel):
        return None, f"no release before {rel[start][0]}"
    return rel[start + 1], None


def installed():
    """(user plugin {id, version} or None, [{root, version}] for installs.json)."""
    plugin = None
    path = os.path.join(os.path.expanduser("~"), ".claude", "plugins", "installed_plugins.json")
    try:
        with open(path, encoding="utf-8") as fh:
            for pid, entries in (json.load(fh).get("plugins") or {}).items():
                user = [e for e in entries or [] if e.get("scope") == "user"]
                if pid.startswith("bmad-batch-build@") and user:
                    plugin = {"id": pid, "version": user[0].get("version")}
    except (OSError, ValueError, AttributeError):
        pass
    targets = []
    store = os.environ.get("BMAD_RUNS_DIR") or os.path.expanduser("~/.claude/bmad-batch-runs")
    try:
        with open(os.path.join(store, "install", "installs.json"), encoding="utf-8") as fh:
            roots = [t["root"] for t in json.load(fh).get("targets", [])]
    except (OSError, ValueError, KeyError, TypeError):
        roots = []
    for root in roots:
        try:
            with open(os.path.join(root, ".claude", "skills", "bmad-batch-build", "VERSION"), encoding="utf-8") as fh:
                version = fh.read().split()[0]
        except (OSError, IndexError):
            version = None
        targets.append({"root": root, "version": version})
    return plugin, targets


def record(store, action, version, commit, args):
    def opt(name):
        return args[args.index(name) + 1] if name in args[:-1] else None
    plugin, targets = installed()
    code = opt("--install-exit")
    row = {"action": action, "version": version, "commit": commit,
           "date": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "branch": opt("--branch"), "restores": opt("--restores"),
           "install_exit": int(code) if code and code.lstrip("-").isdigit() else None,
           "plugin": plugin, "targets": targets}
    with open(os.path.join(store, "releases.jsonl"), "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(row) + "\n")


def main(argv):
    if len(argv) in (3, 4) and argv[0] == "target":
        hit, why = target(argv[1], argv[2], argv[3] if len(argv) == 4 else None)
        if hit is None:
            print(f"releases: {why}")
            return 1
        print(f"{hit[0]} {hit[1]}")
        return 0
    if len(argv) >= 5 and argv[0] == "record" and argv[2] in ("ship", "rollback"):
        record(argv[1], argv[2], argv[3], argv[4], argv[5:])
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
