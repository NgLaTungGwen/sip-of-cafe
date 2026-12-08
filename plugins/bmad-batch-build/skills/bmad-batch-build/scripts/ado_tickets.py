"""Create the run's Azure DevOps tickets: User Stories and one Task per unit.

usage: python ado_tickets.py <plan.json>

plan.json (written by the orchestrator, updated in place with the IDs):

    {
      "stories": [
        {"key": "s1", "id": null, "title": "...", "description": "<html>"}
      ],
      "tasks": [
        {"unit": 1, "story": "s1", "id": null, "title": "...", "description": "<html>"}
      ]
    }

An entry whose "id" is already set is an existing work item. It is reused and
never edited or re-parented. Only entries with "id": null are created. Each new
Task becomes a child of the story its "story" key names. Everything created is
assigned to the signed-in az account and tagged bmad-parallel-build (the skill's
former name, kept so board queries on the tag keep working). The
organization and project come from the origin remote (or, when it is not
Azure DevOps, from the `az devops configure` defaults).

Tasks are created in parallel because each az call takes 30-60 s here. The plan
file is rewritten even when something fails, so the IDs that were created are
kept, and a re-run creates only what is still missing.

usage: python ado_tickets.py <plan.json> --link-pr <pr id> --merged <unit,unit,...>

Links the PR to the stories of the merged units and to their tasks, never to a
left-out unit's task. When every task in the plan was merged it also turns on
close-on-complete. Prints the IDs ADO then reports as linked, and whether
close-on-complete is on, in one call instead of three slow ones. With
close-on-complete on, a story that still has open child tasks outside this PR
(a reused story with other work under it) is not linked, because completing
the PR would close it; the script prints which, and the PR description names it.

usage: python ado_tickets.py <plan.json> --link-pr <pr id> --merged <unit> --unit-pr

One PR per unit (bmad-batch-build-split): links only the unit's task and turns
close-on-complete on, so the task closes when its own PR completes. The story
is not linked: ADO transitions every work item linked to a completed PR, so
the first unit PR to complete would close it. The PR description names it.

usage: python ado_tickets.py <plan.json> --link-only <pr id> --merged <unit,...> [--unit-pr]

Reconciles a PR that opened without its links (the run file says TICKETS
pending): creates the work items still missing from the plan, as the first
usage does, then links only the IDs the PR does not have yet, and replaces
the "Tickets: not linked (...)" line synthesis left in the description with
a Work items: line. Exits non-zero while a work item is still missing or
unlinked, so it can simply be run again.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

AZ = shutil.which("az") or shutil.which("az.cmd") or "az"
TAG = "bmad-parallel-build"  # former skill name, kept for board queries


def ado_remote():
    """(organization URL, project) from the origin remote of the current
    directory, so a machine without `az devops configure` defaults still
    works; (None, None) when origin is not Azure DevOps."""
    url = subprocess.run(["git", "remote", "get-url", "origin"], capture_output=True, text=True).stdout.strip()
    for pattern, org in ((r"https://(?:[^@/]+@)?dev\.azure\.com/([^/]+)/([^/]+)/_git/", "https://dev.azure.com/{}"),
                         (r"(?:git@)?ssh\.dev\.azure\.com:v3/([^/]+)/([^/]+)/", "https://dev.azure.com/{}"),
                         (r"https://(?:[^@/]+@)?([^./]+)\.visualstudio\.com/(?:DefaultCollection/)?([^/]+)/_git/",
                          "https://{}.visualstudio.com")):
        m = re.match(pattern, url)
        if m:
            return org.format(m.group(1)), urllib.parse.unquote(m.group(2))
    return None, None


ORG, PROJECT = ado_remote()


def az(*args: str) -> str:
    extra = []
    if ORG and args[:1] in (("boards",), ("repos",)):
        extra = ["--org", ORG]
        if args[:3] == ("boards", "work-item", "create"):
            extra += ["--project", PROJECT]
    result = subprocess.run([AZ, *args, *extra, "--only-show-errors"], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"az {' '.join(args[:3])} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def plan_org(plan: dict) -> None:
    """Keeps the organization in the plan file when the origin remote gives one
    (create time), and takes it from there when it does not (--link-pr run from
    outside a checkout, which failed for 14 PRs with "--organization must be specified")."""
    global ORG, PROJECT
    if ORG:
        plan["organization"], plan["project"] = ORG, PROJECT
    elif plan.get("organization"):
        ORG, PROJECT = plan["organization"], plan.get("project")


def create(kind: str, title: str, description: str, assignee: str) -> int:
    out = az(
        "boards", "work-item", "create",
        "--type", kind,
        "--title", title,
        "--description", description,
        "--assigned-to", assignee,
        "--fields", f"System.Tags={TAG}",
        "--query", "id", "-o", "tsv",
    )
    return int(out)


def run_all(jobs, errors: list) -> None:
    with ThreadPoolExecutor(max_workers=8) as pool:
        for future in [pool.submit(job) for job in jobs]:
            try:
                future.result()
            except Exception as exc:  # report every failure, keep the IDs that worked
                errors.append(str(exc))


def main(path: str) -> None:
    errors = create_missing(path)
    if errors:
        print("\n".join(errors), file=sys.stderr)
        sys.exit(1)


def create_missing(path: str) -> list:
    """Creates the plan's work items whose id is null and writes their IDs
    back; returns the errors."""
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    plan_org(plan)
    errors: list = []
    assignee = az("account", "show", "--query", "user.name", "-o", "tsv")

    def make_story(story: dict):
        def job() -> None:
            if story.get("id") is not None:
                print(f"reusing User Story {story['id']}")
                return
            story["id"] = create("User Story", story["title"], story["description"], assignee)
            print(f"created User Story {story['id']}: {story['title']}")
        return job

    run_all([make_story(s) for s in plan["stories"]], errors)
    story_ids = {s["key"]: s.get("id") for s in plan["stories"]}

    def make_task(task: dict):
        def job() -> None:
            if task.get("id") is not None:
                print(f"reusing work item {task['id']} for unit {task['unit']}")
                return
            parent = story_ids.get(task["story"])
            if parent is None:
                raise RuntimeError(f"unit {task['unit']}: story {task['story']!r} has no id")
            task["id"] = create("Task", task["title"], task["description"], assignee)
            az("boards", "work-item", "relation", "add",
               "--id", str(task["id"]), "--relation-type", "parent",
               "--target-id", str(parent), "-o", "none")
            print(f"created Task {task['id']} under {parent} for unit {task['unit']}: {task['title']}")
        return job

    run_all([make_task(t) for t in plan["tasks"]], errors)

    with open(path, "w", encoding="utf-8") as f:
        json.dump(plan, f, indent=2, ensure_ascii=False)
    return errors


CLOSED_STATES = "'Closed','Done','Removed','Resolved','Completed'"


def open_children(story_id) -> set:
    """IDs of the story's child work items that are not closed yet."""
    out = az("boards", "query", "--wiql",
             f"SELECT [System.Id] FROM WorkItems WHERE [System.Parent] = {int(story_id)}"
             f" AND [System.State] NOT IN ({CLOSED_STATES})",
             "--query", "[].id", "-o", "tsv")
    return {int(i) for i in out.split()}


def link_targets(plan: dict, merged: set, unit_pr: bool = False, children=None, skipped=None):
    """(story ids, task ids, close-on-complete) for a PR holding the merged units.
    One PR for the run links the stories too and closes only when no unit was
    left out; a unit's own PR (unit_pr) links its task alone and closes it.
    With close-on-complete on and `children` (story id -> open child ids)
    given, a story with open children outside this PR is left out, since
    completing the PR would close it; it goes to `skipped` as (id, others)."""
    tasks = [t for t in plan["tasks"] if t.get("id") is not None and str(t["unit"]) in merged]
    task_ids = [t["id"] for t in tasks]
    if unit_pr:
        return [], task_ids, bool(tasks)
    keys = {t["story"] for t in tasks}
    stories = [s["id"] for s in plan["stories"] if s["key"] in keys and s.get("id") is not None]
    close = len(tasks) == len(plan["tasks"])
    if close and children is not None:
        kept = []
        for sid in stories:
            try:
                others = sorted(set(children(sid)) - {int(i) for i in task_ids})
            except Exception as exc:  # unknown children: never risk closing the story
                others = [f"unknown ({exc})"]
            if others:
                if skipped is not None:
                    skipped.append((sid, others))
            else:
                kept.append(sid)
        stories = kept
    return stories, task_ids, close


NOT_LINKED = re.compile(r"^Tickets: not linked\b[^\r\n]*", re.M)  # a CRLF description keeps its \r


def link(path: str, pr: str, merged: set, unit_pr: bool = False, only_missing: bool = False) -> None:
    with open(path, encoding="utf-8") as f:
        plan = json.load(f)
    plan_org(plan)
    skipped: list = []
    stories, tasks, close = link_targets(plan, merged, unit_pr, open_children, skipped)
    for sid, others in skipped:
        names = " ".join(o if isinstance(o, str) else f"#{o}" for o in others)
        print(f"story #{sid} not linked: open tasks outside this PR ({names}), and "
              "close-on-complete would close the story; name it in the PR description")
    ids = [str(i) for i in stories + tasks]
    if not ids:
        sys.exit("no merged unit has a ticket id")
    todo = ids
    if only_missing:
        have = set(az("repos", "pr", "work-item", "list", "--id", pr, "--query", "[].id", "-o", "tsv").split())
        todo = [i for i in ids if i not in have]
    if todo:
        az("repos", "pr", "work-item", "add", "--id", pr, "--work-items", *todo, "-o", "none")
    if close:
        az("repos", "pr", "update", "--id", pr, "--transition-work-items", "true", "-o", "none")
    linked = az("repos", "pr", "work-item", "list", "--id", pr, "--query", "[].id", "-o", "tsv").split()
    print(f"linked: {' '.join('#' + i for i in linked)}")
    print(f"close-on-complete: {'on' if close else 'off (a unit was left out)'}")
    missing = set(ids) - set(linked)
    if missing:
        sys.exit(f"not linked: {' '.join(sorted(missing))}")
    if only_missing:
        replace_not_linked(pr, "Work items: " + " ".join(f"#{i}" for i in ids))


def replace_not_linked(pr: str, line: str) -> None:
    """Swaps the description's "Tickets: not linked" line for `line`. The text
    goes through a file (az reads @<file>): a multi-line argument breaks in
    az.cmd on Windows."""
    desc = json.loads(az("repos", "pr", "show", "--id", pr, "--query", "description", "-o", "json") or "null") or ""
    new = NOT_LINKED.sub(lambda _: line, desc, count=1)
    if new == desc:
        return
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8", newline="") as f:
        f.write(new)
    try:
        az("repos", "pr", "update", "--id", pr, "--description", f"@{f.name}", "-o", "none")
    finally:
        os.unlink(f.name)
    print("description: the Tickets: not linked line is now the Work items: line")


def link_only(path: str, pr: str, merged: set, unit_pr: bool = False) -> None:
    """Creates what the plan still lacks, then links what the PR lacks (see the docstring)."""
    errors = create_missing(path)
    if errors:
        print("\n".join(errors), file=sys.stderr)
    link(path, pr, merged, unit_pr, only_missing=True)
    if errors:
        sys.exit(f"still missing: {len(errors)} work item(s) could not be created; run --link-only again")


if __name__ == "__main__":
    # A Windows console is cp1252, which has no '≈' or '≤' (UnicodeEncodeError).
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    mode = next((m for m in ("--link-pr", "--link-only") if m in args), None)
    if mode:
        merged = args[args.index("--merged") + 1].split(",") if "--merged" in args else []
        (link if mode == "--link-pr" else link_only)(args[0], args[args.index(mode) + 1], set(merged),
                                                     "--unit-pr" in args)
    else:
        main(sys.argv[1])
