#!/usr/bin/env python3
"""Read a commit's CI the same way every time, instead of trusting a report.

Usage: ci_state.py OWNER/REPO (PR | ref:BRANCH_OR_SHA) [--rerun-queued]
       ci_state.py OWNER/REPO TARGET [TARGET ...] [--wait] [--timeout=SECONDS] [--interval=SECONDS]

Use ref:main before planning: a red main makes every branch's checks fail for a reason
that is not the branch's.

With several targets it prints one verdict line each, and the check lines only for a target
that is not GREEN or PENDING. --wait blocks until one of the targets that was PENDING no
longer is (or none was), then prints the same lines: one call and one answer for a batch of
pull requests, where a watcher per pull request wakes the caller once per pull request. It
gives up after --timeout seconds (default 540, under a ten-minute command limit) and says
which are still PENDING; call it again.

Counts both kinds of result GitHub keeps for a commit: check runs (GitHub Actions and
apps) and commit statuses (external CI that reports the older way). Prints one verdict
line, then one line per check:
  GREEN    every check on the head commit finished success/skipped/neutral, every commit
           status is success, and no workflow run for that commit is queued, running,
           waiting for approval, or broken
  PENDING  something is still queued or running, or nothing has reported yet on a repo
           that has CI (an agent that says "done" now is wrong), or GitHub listed fewer
           results than it says it has
  REQUEUE  the only problem is a job cancelled before any step started: a runner-queue
           problem, not a result. --rerun-queued re-runs exactly those jobs.
  FAILED   at least one check failed or was cancelled after it started, a commit status is
           failure/error, or a workflow run ended without running its jobs: it waits for the
           owner's approval (a pull request from outside), or its file is broken. Those leave
           no check behind, so the line names the workflow
  NO_CI    nothing reported and the repository has no workflows and no commit statuses:
           there is no CI to wait for. Not a pass; say so and rely on the local gate.
  NO_BRANCH  ref:NAME does not exist: the repository is empty, or has no such branch or
           commit. Nothing can be based on it until it does.

Exit code: 0 GREEN, 1 FAILED, 2 PENDING, 3 REQUEUE, 4 NO_CI, 5 NO_BRANCH, 64 usage.
With several targets: the first of FAILED, NO_BRANCH, REQUEUE, PENDING, NO_CI that any target
has, else GREEN.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

OK = {"success", "skipped", "neutral"}
EXIT = {"GREEN": 0, "FAILED": 1, "PENDING": 2, "REQUEUE": 3, "NO_CI": 4, "NO_BRANCH": 5}
# How a workflow run can end without a job, and so without a check run that says so.
RUN_FAILED = {
    "action_required": "waits for approval, nothing ran: the owner approves it on GitHub or not",
    "startup_failure": "could not start: read the workflow file",
    "failure": "failure",
    "timed_out": "timed out",
    "stale": "stale",
}
# With several targets, the exit code is the verdict that most needs the caller's attention.
WORST_FIRST = ("FAILED", "NO_BRANCH", "REQUEUE", "PENDING", "NO_CI", "GREEN")

Gh = Callable[..., Any]


def gh(*args: str) -> Any:
    out = subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout
    return json.loads(out) if out.strip() else {}


def ref_is_absent(err: subprocess.CalledProcessError) -> bool:
    """True when GitHub answered that the ref is not there: 409 for an empty repository, 404 or
    422 for a branch or commit it does not have. Any other failure (network, credentials) is
    not an answer about the ref and is raised."""
    return any(f"HTTP {code}" in (err.stderr or "") for code in (404, 409, 422))


def started_no_step(api: Gh, repo: str, job_id: int) -> bool:
    """True when an Actions job was cancelled before any of its steps ran."""
    try:
        job = api(f"repos/{repo}/actions/jobs/{job_id}")
    except subprocess.CalledProcessError:
        return False  # not an Actions job (an external check): treat as a real result
    steps = job.get("steps") or []
    # A job the runner never picked up has no steps at all, or only skipped/unstarted ones.
    return all(st.get("conclusion") == "skipped" or not st.get("started_at") for st in steps)


def repo_has_workflows(api: Gh, repo: str) -> bool:
    """False only when GitHub says the repository has no workflows. Unknown counts as True,
    so a failed lookup can produce PENDING (wait and look again) but never NO_CI."""
    try:
        return int(api(f"repos/{repo}/actions/workflows?per_page=1").get("total_count", 1)) > 0
    except (subprocess.CalledProcessError, TypeError, ValueError):
        return True


def pages(api: Gh, path: str, key: str) -> tuple[list[dict[str, Any]], bool]:
    """(every item of a list that comes in pages, whether that is as many as GitHub counts)."""
    items: list[dict[str, Any]] = []
    page = 1
    while True:
        answer = api(path if page == 1 else f"{path}&page={page}")
        got = answer.get(key, [])
        items += got
        total = answer.get("total_count", len(items))
        if not got or len(items) >= total:
            return items, len(items) >= total
        page += 1


def without_a_result(workflow_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The finished runs that did not pass, the latest one per workflow and event: an earlier run
    of the same workflow on the same commit has been replaced."""
    latest: dict[Any, dict[str, Any]] = {}
    for w in sorted(workflow_runs, key=lambda x: x.get("id") or 0):
        latest[(w.get("workflow_id"), w.get("event"))] = w
    return [w for w in latest.values() if w["status"] == "completed" and w.get("conclusion") in RUN_FAILED]


def evaluate(api: Gh, repo: str, sha: str) -> tuple[str, list[str], list[dict[str, Any]], dict[str, int]]:
    """(verdict, one line per check, the check runs to re-run on REQUEUE, counts)."""
    runs, all_runs = pages(api, f"repos/{repo}/commits/{sha}/check-runs?per_page=100", "check_runs")
    wf, all_wf = pages(api, f"repos/{repo}/actions/runs?head_sha={sha}&per_page=100", "workflow_runs")
    # The combined status holds the latest status per context; its top-level "state" is
    # "pending" when there are none at all, so read the list, not the summary.
    statuses, all_statuses = pages(api, f"repos/{repo}/commits/{sha}/status?per_page=100", "statuses")
    complete = all_runs and all_wf and all_statuses

    pending: list[Any] = []
    failed: list[Any] = []
    requeue: list[dict[str, Any]] = []
    lines: list[str] = []
    for r in sorted(runs, key=lambda x: x["name"]):
        st, concl = r["status"], r["conclusion"]
        tag = concl or st
        if st != "completed":
            pending.append(r)
        elif concl == "cancelled" and started_no_step(api, repo, r["id"]):
            requeue.append(r)
            tag = "cancelled before any step (runner queue)"
        elif concl not in OK:
            failed.append(r)
        lines.append(f"  {r['name']}: {tag}  {r.get('html_url') or ''}".rstrip())
    for s in sorted(statuses, key=lambda x: x["context"]):
        state = s["state"]
        if state == "pending":
            pending.append(s)
        elif state != "success":
            failed.append(s)
        lines.append(f"  {s['context']} (status): {state}  {s.get('target_url') or ''}".rstrip())
    open_wf = [w for w in wf if w["status"] != "completed"]
    for w in without_a_result(wf):
        failed.append(w)
        lines.append(f"  {w.get('name') or w.get('path') or 'a workflow'} (workflow run): "
                     f"{RUN_FAILED[w['conclusion']]}  {w.get('html_url') or ''}".rstrip())
    if not complete:
        lines.append("  GitHub listed fewer results than it counts: read this commit's checks on GitHub")

    if failed:
        verdict = "FAILED"
    elif pending or open_wf or not complete:
        verdict = "PENDING"
    elif not runs and not statuses:
        # Nothing has reported. Either CI has not started yet, or there is none.
        verdict = "PENDING" if wf or repo_has_workflows(api, repo) else "NO_CI"
    elif requeue:
        verdict = "REQUEUE"
    else:
        verdict = "GREEN"
    counts = {
        "checks": len(runs) + len(statuses),
        "failed": len(failed),
        "pending": len(pending) + len(open_wf),
        "requeue": len(requeue),
    }
    return verdict, lines, requeue, counts


def resolve(api: Gh, repo: str, target: str) -> tuple[str, str | None]:
    """(label, head sha). The sha is None when ref:NAME is not there."""
    if target.startswith("ref:"):
        try:
            # Quoted: in a URL, "main#x" would otherwise be read as "main".
            return target, api(f"repos/{repo}/commits/{quote(target[4:], safe='/')}")["sha"]
        except subprocess.CalledProcessError as err:
            if not ref_is_absent(err):
                raise
            return target, None
    return f"PR #{target}", api(f"repos/{repo}/pulls/{target}")["head"]["sha"]


def read_all(api: Gh, repo: str, targets: list[str]) -> list[tuple[str, list[str]]]:
    """One (verdict, lines to print) per target, in the order given. Every head is read again
    on each call: a push while waiting moves it, and the old commit's result is not the PR's."""
    out = []
    for target in targets:
        label, sha = resolve(api, repo, target)
        if sha is None:
            out.append(("NO_BRANCH", [f"NO_BRANCH  {label}: the repository is empty or has no such branch or commit"]))
            continue
        verdict, lines, _, n = evaluate(api, repo, sha)
        head = (f"{verdict}  {label} head {sha[:7]}  checks={n['checks']} failed={n['failed']} "
                f"pending={n['pending']} requeue={n['requeue']}")
        out.append((verdict, [head] + (lines if verdict not in ("GREEN", "PENDING") else [])))
    return out


def option(argv: list[str], name: str, default: int) -> int:
    for a in argv:
        if a.startswith(f"--{name}="):
            return int(a.split("=", 1)[1])
    return default


def many(argv: list[str], api: Gh, repo: str, targets: list[str],
         sleep: Callable[[float], None], clock: Callable[[], float]) -> int:
    timeout, interval = option(argv, "timeout", 540), max(1, option(argv, "interval", 30))
    results = read_all(api, repo, targets)
    if "--wait" in argv:
        start = clock()
        waiting = sum(v == "PENDING" for v, _ in results)
        # Return on the first change: the caller may be able to act on one pull request (merge
        # it, read its failure) while the others are still running.
        while waiting and sum(v == "PENDING" for v, _ in results) == waiting:
            if clock() - start + interval > timeout:
                break
            sleep(interval)
            results = read_all(api, repo, targets)
    for _, lines in results:
        print("\n".join(lines))
    still = sum(v == "PENDING" for v, _ in results)
    if "--wait" in argv and still:
        print(f"{still} still PENDING; run the same command again to keep waiting")
    verdicts = {v for v, _ in results}
    return EXIT[next(w for w in WORST_FIRST if w in verdicts)]


def main(argv: list[str] | None = None, api: Gh = gh,
         sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = [a for a in argv if not a.startswith("--")]
    if len(args) < 2 or "/" not in args[0]:
        print(__doc__, file=sys.stderr)
        return 64
    repo, target = args[0], args[1]
    if len(args) > 2 or "--wait" in argv:
        try:
            return many(argv, api, repo, args[1:], sleep, clock)
        except ValueError:
            print(__doc__, file=sys.stderr)
            return 64
    label, sha = resolve(api, repo, target)
    if sha is None:
        print(f"NO_BRANCH  {target}: the repository is empty or has no such branch or commit")
        return EXIT["NO_BRANCH"]

    verdict, lines, requeue, n = evaluate(api, repo, sha)
    print(f"{verdict}  {label} head {sha[:7]}  checks={n['checks']} failed={n['failed']} "
          f"pending={n['pending']} requeue={n['requeue']}")
    if lines:
        print("\n".join(lines))
    if verdict == "NO_CI":
        print("  no workflows and no commit statuses: nothing will report on this commit")

    if verdict == "REQUEUE" and "--rerun-queued" in argv:
        for r in requeue:
            try:
                api("-X", "POST", f"repos/{repo}/actions/jobs/{r['id']}/rerun")
                print(f"  re-ran {r['name']}")
            except subprocess.CalledProcessError:
                print(f"  could not re-run {r['name']}")
    return EXIT[verdict]


if __name__ == "__main__":
    sys.exit(main())
