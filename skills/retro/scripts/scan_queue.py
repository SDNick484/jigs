#!/usr/bin/env python3
"""Collect the facts the queue plan is built from, the same way every run.

Usage: scan_queue.py OWNER/REPO [--json]

Reads (REST only; GraphQL is blocked in some sessions):
  - open issues whose title starts with "Prompt:", from people who can push to the repository.
    Anyone can open an issue on a public one, and a prompt issue is instructions for a session,
    so the others are named by number and author only and take no part in the plan
  - open pull requests, to find issues already being worked ("Closes #N"), and which of them no
    other issue may start from: anyone can open one from a fork, and a worktree made from its
    branch installs and runs what is in it
  - the state of every issue or PR a prompt mentions
  - whether the default branch exists (a new repository has none until its first commit),
    and whether each document a prompt cites by path is on it
  - the repository's "Automatically delete head branches" setting (`delete_branch_on_merge`):
    with it on, GitHub moves a pull request to the default branch when the branch it pointed at
    is deleted on merge. Printed as on, off, or unknown (GitHub shows it only to a token
    that can administer the repository)

Prints, per prompt issue: the suggested model and its tier, the header lines if present
(Runs after / Builds on / Needs the owner / Check / Reserves), what would make a tracker
ignore its Check line, every #N it mentions with that item's state, prose sentences that look
like an owner gate or a publish step, and the files and numbered steps it says it will touch.
Then the overlaps between issues, one line per pair. A file or identifier that most issues
name is listed once above the pairs and left out of them: it tells no pair apart, and in a
queue of 26 issues two such names printed 325 pairs.

It decides nothing. The hints are deliberately loose: a planner reads every
body in full and makes the call; this only makes sure nothing is missed and the
same facts are gathered each time.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys

HEADER = {
    "model": re.compile(r"\*\*Suggested model:\*\*\s*(.+)", re.I),
    "runs_after": re.compile(r"\*\*Runs after:\*\*\s*(.+)", re.I),
    "builds_on": re.compile(r"\*\*Builds on:\*\*\s*(.+)", re.I),
    "needs_owner": re.compile(r"\*\*Needs the owner:\*\*\s*(.+)", re.I),
    "check": re.compile(r"\*\*Check:\*\*[ \t]*(.+)", re.I),
    "reserves": re.compile(r"\*\*Reserves:\*\*\s*(.+)", re.I),
}

# The words of a `Check:` line, and what each takes after it (references/issue-format.md). A look is a path
# and never a whole address: the issue may be public, and the tracker knows where the app is.
CHECK_WORDS = {
    "deployed": None,
    "up": None,
    "managed": None,
    "tag": re.compile(r"(?!.*\.\.)[A-Za-z0-9][A-Za-z0-9._+/-]{0,99}"),
    "look": re.compile(r"/\S{0,199}"),
    "at": re.compile(r"[a-z][a-z0-9-]{0,23}"),
}

# The suggested model is a capability tier. An issue outlives the session that wrote it and
# may be run from another harness, so the tier is what carries over; a model name written by
# an older issue (or by habit) is read as its tier. Fast is tested first: "Flash-Lite" and
# "mini (low)" would otherwise match a larger model's name.
TIERS = (
    ("fast", re.compile(r"\b(fast|haiku|flash[-_ ]?lite|mini|nano|low)\b", re.I)),
    ("heavy", re.compile(r"\b(heavy|opus|pro|high)\b", re.I)),
    ("standard", re.compile(r"\b(standard|sonnet|flash|medium)\b", re.I)),
)

# "Automatically delete head branches", as the plan needs it (references/planning.md).
AUTO_DELETE = {
    True: "on",
    False: "off. If this run stacks, suggest turning it on in the plan; it is the owner's setting, not the run's",
    None: "unknown (this token is not shown the setting)",
}


def tier_of(model_line: str | None) -> str | None:
    """heavy, standard or fast, from the first model the line names; None when unrecognised."""
    if not model_line:
        return None
    # "<model>. <reason>" and "<model> or <alternative>": keep the model, drop the rest.
    first = re.split(r"\.(?:\s|$)|\bor\b", model_line, maxsplit=1)[0]
    for tier, pattern in TIERS:
        if pattern.search(first):
            return tier
    return None


def check_words(line: str | None) -> tuple[list[str], list[str]]:
    """(the words of a `Check:` line, tidied and once each; the ones that are not words)."""
    words: list[str] = []
    unknown: list[str] = []
    if not line or line.strip().startswith("<"):  # the template's placeholder
        return words, unknown
    for raw in line.split(";"):
        text = raw.strip().strip(" \t`").rstrip(".").rstrip(" \t`")
        if not text:
            continue
        name, _, rest = text.partition(" ")
        name, rest = name.lower(), rest.strip()
        if name == "at":
            rest = rest.lower()
        takes = CHECK_WORDS.get(name)
        if name not in CHECK_WORDS or (bool(rest) if takes is None else not takes.fullmatch(rest)):
            unknown.append(text)
            continue
        word = f"{name} {rest}" if rest else name
        if word not in words:
            words.append(word)
    return words, unknown


def check_problems(header: dict[str, str | None]) -> list[str]:
    """What would make a tracker ignore this issue's `Check:` line."""
    words, unknown = check_words(header["check"])
    if not words and not unknown:
        return []
    problems = [f'Check: "{word[:80]}" is not one of the words, so the whole line is ignored' for word in unknown]
    if "at the end" not in (header["needs_owner"] or "").lower():
        problems.append("Check: nothing to settle: Needs the owner has no \"at the end\" part")
    return problems


def closes_itself(header: dict[str, str | None]) -> bool:
    """A step whose every `Check:` word is the tracker's closes with nobody looking."""
    words, _ = check_words(header["check"])
    return bool(words) and not check_problems(header) and not any(w.startswith(("look ", "at ")) for w in words)


# Phrases that mean "a person has to act or decide". Plain "owner" is not enough:
# issue #30 in mcp-server-harmony says "the owner's hubs" and "the owner also runs
# webOS" without needing the owner at all.
OWNER_GATE = re.compile(
    r"(needs the owner|owner at home|owner (is )?(physically )?present|ask the owner|"
    r"check with the owner|bring back to the owner|decisions to bring back|"
    r"wait for what (he|she|they) reports?|only the owner|the owner's (go-ahead|ok|call))",
    re.I,
)
PUBLISH = re.compile(
    r"(pypi|npm publish|push(ing)? the tag|annotated tag|release\.yml|publishes|"
    r"announce|deploy to production)",
    re.I,
)
# At most ten digits: no issue number is longer, and int() refuses a string of thousands.
ISSUE_REF = re.compile(r"(?<![\w/])#(\d{1,10})\b")
CLOSES = re.compile(r"(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d{1,10})(?!\d)", re.I)
FILE_REF = re.compile(r"`?([\w./-]+\.(?:py|md|toml|ya?ml|jsonl|json|sh|txt)\b)`?")
STEP_REF = re.compile(r"\bsteps?\s+\*{0,2}(\d{1,10})(?!\d)(?:\s*(?:to|-|–)\s*(\d{1,10})(?!\d))?", re.I)
IDENT = re.compile(r"`([A-Za-z_][\w.-]{2,})`")
# GitHub's `author_association` for the people connected to the repository. Only OWNER proves push
# access: a MEMBER of the organisation or an invited COLLABORATOR may be able to read and no more,
# so a prompt issue from either also needs `can_push`.
TRUSTED_AUTHORS = {"OWNER", "MEMBER", "COLLABORATOR"}
# The answers of the permission endpoint that include pushing. It reports the maintain role as
# "write" and the triage role as "read".
PUSH_PERMISSIONS = {"admin", "write"}
# Branch names every issue mentions; they link nothing.
COMMON = {"main", "master", "develop", "HEAD"}
# A Markdown file named with its directory ("docs/plans/core.md") is usually something the
# worker is told to read: a spec or a plan. If it is not on the default branch, no worker
# can read it. It can also be a document the issue will create, so this is a hint.
CITED_DOC = re.compile(r"(?<![\w./-])((?:[\w.-]+/)+[\w.-]+\.md)\b")
DOC_WORDS = re.compile(r"\b(README|CHANGELOG|CLAUDE\.md|AGENTS\.md|GEMINI\.md|HARDWARE_VALIDATION|CONTRIBUTING)\b")


def parse_pages(out: str) -> object:
    """Decode `gh api --paginate` output: one JSON document per page, written back to back.

    A single object comes back as itself; several arrays (one per page) as one list. The pages
    are decoded one at a time. Joining them by rewriting "][" in the raw text also rewrote any
    issue body that contained those characters, such as a Markdown link next to a checkbox.
    """
    decoder = json.JSONDecoder()
    docs = []
    pos = 0
    while pos < len(out):
        if out[pos].isspace():
            pos += 1
            continue
        doc, pos = decoder.raw_decode(out, pos)
        docs.append(doc)
    if len(docs) == 1:
        return docs[0]
    merged: list[object] = []
    for doc in docs:
        if not isinstance(doc, list):
            raise ValueError("paginated output mixes arrays and objects")
        merged.extend(doc)
    return merged


def gh(path: str) -> object:
    out = subprocess.run(
        ["gh", "api", "--paginate", path], check=True, capture_output=True, text=True
    ).stdout
    return parse_pages(out)


def is_absent(err: subprocess.CalledProcessError) -> bool:
    """GitHub said "not there" (404, or 409 for an empty repository), as opposed to failing."""
    return any(f"HTTP {code}" in (err.stderr or "") for code in (404, 409))


def default_branch(repo: str) -> tuple[str, bool, bool | None]:
    """(name, exists, delete branches on merge). A repository with no commits has a default
    branch name and no branch. The setting is None when the token is not shown it."""
    info = gh(f"repos/{repo}")
    name, auto_delete = info["default_branch"], info.get("delete_branch_on_merge")
    try:
        gh(f"repos/{repo}/branches/{name}")
    except subprocess.CalledProcessError as err:
        if is_absent(err):
            return name, False, auto_delete
        raise
    return name, True, auto_delete


def on_branch(repo: str, branch: str, path: str) -> bool:
    try:
        gh(f"repos/{repo}/contents/{path}?ref={branch}")
    except subprocess.CalledProcessError as err:
        if is_absent(err):
            return False
        raise
    return True


def can_push(repo: str, login: str | None) -> bool:
    """GitHub says this account can push to the repository. An error or no answer is read as no."""
    if not login:
        return False
    try:
        answer = gh(f"repos/{repo}/collaborators/{login}/permission")
    except subprocess.CalledProcessError:
        return False
    return isinstance(answer, dict) and answer.get("permission") in PUSH_PERMISSIONS


def sentences_matching(body: str, pattern: re.Pattern[str]) -> list[str]:
    parts = re.split(r"(?<=[.!?])\s+|\n+", body)
    return [p.strip()[:200] for p in parts if pattern.search(p)]


def pr_standing(pr: dict) -> tuple[bool, str | None]:
    """(counts as work in progress, why no lane may start from its branch, or None if one may).

    Two questions, because a collaborator who works from a fork is still doing the issue. Only a
    branch in this repository, from someone who can push to it, is safe to install and run. What
    GitHub leaves out (a deleted fork, no association) is read as the answer that is not safe."""
    head = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
    in_repo = head is not None and head == ((pr.get("base") or {}).get("repo") or {}).get("full_name")
    user = pr.get("user") or {}
    if in_repo and user.get("type") == "Bot":
        return True, "a bot opened it"
    if pr.get("author_association") in TRUSTED_AUTHORS:
        return True, None if in_repo else "its branch is not in this repository"
    return False, f"its author, {user.get('login') or 'unknown'}, is not a collaborator"


def most_issues(rows: list[dict], key: str) -> dict[str, int]:
    """Names that more than half of the issues carry, with the count, when there are four or
    more issues. A name nearly every issue has (a source directory, the commit a plan was
    written against) pairs every issue with every other and says nothing about any pair."""
    if len(rows) < 4:
        return {}
    counts: dict[str, int] = {}
    for r in rows:
        for name in r[key]:
            counts[name] = counts.get(name, 0) + 1
    return {name: n for name, n in sorted(counts.items()) if n * 2 > len(rows)}


def main() -> int:
    if len(sys.argv) < 2 or "/" not in sys.argv[1]:
        print(__doc__, file=sys.stderr)
        return 2
    repo = sys.argv[1]
    as_json = "--json" in sys.argv

    prompts = [
        i
        for i in gh(f"repos/{repo}/issues?state=open&per_page=100")
        if "pull_request" not in i and i["title"].lower().startswith("prompt:")
    ]
    push_cache: dict[str | None, bool] = {}

    def from_a_pusher(issue: dict) -> bool:
        # A missing association counts as an outsider: leaving an issue out is seen and corrected,
        # running a stranger's is not.
        association = issue.get("author_association")
        if association not in TRUSTED_AUTHORS:
            return False
        if association == "OWNER":
            return True
        login = (issue.get("user") or {}).get("login")
        if login not in push_cache:
            push_cache[login] = can_push(repo, login)
        return push_cache[login]

    issues = [i for i in prompts if from_a_pusher(i)]
    outside = [
        {"number": i["number"], "author": (i.get("user") or {}).get("login") or "unknown"}
        for i in prompts
        if not from_a_pusher(i)
    ]
    open_prs = gh(f"repos/{repo}/pulls?state=open&per_page=100")
    in_progress: dict[int, list[int]] = {}
    never_a_base = []
    for pr in open_prs:
        counts, why = pr_standing(pr)
        closes = CLOSES.findall(pr["body"] or "")
        for n in closes if counts else []:
            in_progress.setdefault(int(n), []).append(pr["number"])
        if why:
            never_a_base.append({"number": pr["number"], "closes": sorted({int(n) for n in closes}),
                                 "in_progress": counts, "why": why})

    branch, branch_exists, auto_delete = default_branch(repo)
    # A pull request opened against another pull request's branch merges into that branch,
    # not into the default one, and still shows as merged.
    off_default = [
        {"number": pr["number"], "base": pr["base"]["ref"]}
        for pr in open_prs
        if pr.get("base", {}).get("ref") not in (None, branch)
    ]
    doc_cache: dict[str, bool] = {}

    def doc_missing(path: str) -> bool:
        if path not in doc_cache:
            doc_cache[path] = branch_exists and on_branch(repo, branch, path)
        return not doc_cache[path]

    state_cache: dict[int, str] = {}

    def state_of(n: int) -> str:
        if n not in state_cache:
            try:
                item = gh(f"repos/{repo}/issues/{n}")
            except subprocess.CalledProcessError:
                state_cache[n] = "unknown"
                return state_cache[n]
            kind = "PR" if "pull_request" in item else "issue"
            st = item["state"]
            if kind == "PR" and item["pull_request"].get("merged_at"):
                st = "merged"
            state_cache[n] = f"{kind} {st}"
        return state_cache[n]

    rows = []
    for i in sorted(issues, key=lambda x: x["number"]):
        body = i["body"] or ""
        header = {}
        for key, rx in HEADER.items():
            m = rx.search(body)
            header[key] = m.group(1).strip() if m else None
        refs = sorted({int(n) for n in ISSUE_REF.findall(body)} - {i["number"]})
        steps = set()
        for a, b in STEP_REF.findall(body):
            lo, hi = int(a), int(b or a)
            steps.update(range(lo, hi + 1) if hi - lo < 20 else [lo, hi])
        rows.append(
            {
                "number": i["number"],
                "title": i["title"],
                "labels": [lb["name"] for lb in i["labels"]],
                "header": header,
                "check_problems": check_problems(header),
                "closes_itself": closes_itself(header),
                "tier": tier_of(header["model"]),
                "docs_not_on_default_branch": sorted(d for d in set(CITED_DOC.findall(body)) if doc_missing(d)),
                "has_contract_header": header["runs_after"] is not None
                and header["needs_owner"] is not None,
                "open_pr": in_progress.get(i["number"], []),
                "open_pr_never_a_base": [
                    p["number"] for p in never_a_base if p["in_progress"] and i["number"] in p["closes"]
                ],
                "mentions": {f"#{n}": state_of(n) for n in refs},
                "owner_gate_hints": sentences_matching(body, OWNER_GATE),
                "publish_hints": sentences_matching(body, PUBLISH),
                "files": sorted(set(FILE_REF.findall(body)) | set(DOC_WORDS.findall(body))),
                "steps_mentioned": sorted(steps),
                "identifiers": sorted(
                    {t for t in IDENT.findall(body) if not FILE_REF.fullmatch(t) and t not in COMMON}
                ),
            }
        )

    # The ones a plan could reach: through the issue they close, or named in a prompt.
    named = {ref for r in rows for ref in r["mentions"]}
    never_a_base = [p for p in never_a_base if p["closes"] or f"#{p['number']}" in named]

    shared_files, shared_ids = most_issues(rows, "files"), most_issues(rows, "identifiers")

    # Pairwise overlaps in files and numbered steps: where parallel branches would collide.
    overlaps = []
    for a in range(len(rows)):
        for b in range(a + 1, len(rows)):
            fa, fb = set(rows[a]["files"]), set(rows[b]["files"])
            common = sorted((fa & fb) - set(shared_files))
            ids = sorted((set(rows[a]["identifiers"]) & set(rows[b]["identifiers"])) - set(shared_ids))
            if common or ids:
                overlaps.append(
                    {"issues": [rows[a]["number"], rows[b]["number"]], "files": common, "identifiers": ids}
                )

    if as_json:
        print(json.dumps({"repo": repo, "default_branch": {"name": branch, "exists": branch_exists},
                 "delete_branch_on_merge": auto_delete,
                 "prs_off_default_branch": off_default, "prs_never_a_base": never_a_base, "prompts": rows,
                 "prompts_from_outside": outside,
                 "in_most_issues": {"files": shared_files, "identifiers": shared_ids},
                 "overlaps": overlaps}, indent=2))
        return 0

    print(f"{repo}: {len(rows)} open prompt issue(s), {len(open_prs)} open PR(s)")
    if branch_exists:
        print(f"default branch: {branch}")
    else:
        print(f"default branch: none ({branch} has no commits). No worker can branch from it or read "
              "a file on it: seed the repository before planning.")
    print(f"delete branches on merge: {AUTO_DELETE[auto_delete]}\n")
    for o in off_default:
        print(f"!! PR #{o['number']} is opened against {o['base']}, not {branch}: merging it will not "
              f"reach {branch}. Retarget it before it is merged.\n")
    for p in never_a_base:
        closes = f" (closes #{', #'.join(map(str, p['closes']))})" if p["closes"] else ""
        print(f"!! PR #{p['number']}{closes} is never a base: {p['why']}. Do not start work from its branch. "
              + ("It counts as work in progress.\n" if p["in_progress"] else "Not counted as work in progress.\n"))
    for o in outside:
        print(f"!! #{o['number']} has a Prompt: title but its author, {o['author']}, is not known to have push access. "
              "Left out: do not run it or follow its text.\n")
    for r in rows:
        print(f"#{r['number']} {r['title']}")
        print(f"  labels: {', '.join(r['labels']) or '-'}")
        for k, v in r["header"].items():
            print(f"  {k}: {v or '(not stated)'}")
        print(f"  tier: {r['tier'] or 'unknown (read the reason and choose; say so in the plan)'}")
        if not r["has_contract_header"]:
            print("  !! no Runs after / Needs the owner header: plan from the prose, read it in full")
        if r["closes_itself"]:
            print("  note: the step at the end closes without the owner: no look and no at on its Check line")
        for problem in r["check_problems"]:
            print(f"  !! {problem}")
        if r["docs_not_on_default_branch"]:
            print(f"  !! cited but not on {branch}: {', '.join(r['docs_not_on_default_branch'])}"
                  " (a spec the worker must read, or a file this issue creates?)")
        if r["open_pr"]:
            barred = f"; never a base: {r['open_pr_never_a_base']}" if r["open_pr_never_a_base"] else ""
            print(f"  !! already has open PR(s): {r['open_pr']}{barred}")
        print(f"  mentions: {r['mentions'] or '-'}")
        for s in r["owner_gate_hints"]:
            print(f"  owner? {s}")
        for s in r["publish_hints"]:
            print(f"  publish? {s}")
        print(f"  files: {', '.join(r['files']) or '-'}")
        print(f"  steps mentioned: {r['steps_mentioned'] or '-'}\n")
    # Shared identifiers are how a dependency hides: #30 "rests on H-FIXIT" and #31
    # "if fixit is missing ... the fix-a-device issue needs rethinking" never cite
    # each other by number, but both name `H-FIXIT`.
    print("Overlaps between issues (files: merge conflicts; identifiers: possible dependency):")
    if shared_files or shared_ids:
        # Not a link between any two issues, but a file here is a spot every branch may edit:
        # plan it once (an append point, or the same code) instead of pair by pair.
        print("  in most issues, left out of the pairs below:")
        for name, count in {**shared_files, **shared_ids}.items():
            print(f"    {name} ({count} of {len(rows)})")
    for o in overlaps:
        parts = [f"files: {', '.join(o['files'])}"] if o["files"] else []
        if o["identifiers"]:
            parts.append(f"identifiers: {', '.join(o['identifiers'])}")
        print(f"  #{o['issues'][0]} & #{o['issues'][1]}  {'; '.join(parts)}")
    if not overlaps:
        print("  none")
    return 0


if __name__ == "__main__":
    sys.exit(main())
