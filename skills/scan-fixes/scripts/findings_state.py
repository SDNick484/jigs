#!/usr/bin/env python3
"""Say where each finding of a security scan stands against the default branch, one row per finding.

Usage: findings_state.py REPORT.sarif [CHECKOUT] [--copied PATTERN]... [--commit SHA] [--ref REF] [--json]

REPORT is a SARIF 2.1.0 file. CHECKOUT (default: the current directory) is a clone of the scanned
repository. Only the report and git's own objects are read: no file of the working tree is opened,
nothing is fetched, and nothing is written. Fetch first, or the default branch is as old as the
last fetch.

  --copied PATTERN  a path this repository receives from another one: a file, a directory (all of
                    it), or a glob, where * also crosses directories. Repeat it per path
  --commit SHA      the scanned commit, for the parts of the report that record none
  --ref REF         read this ref instead of the default branch

One row per finding, highest severity first:
  ID        F1, F2, ... in the report's own order, so an id stays the same from run to run
  SEVERITY  critical, high, medium or low, from the severity or security-severity the report gives
            the finding or its rule; else the SARIF level (error, warning, note, none), which is
            the tool's setting for the rule and not a measure of the hole
  RULE      the rule id
  FILE      the file and line the finding is at, as the report wrote them. A finding at several
            files has one row, then an "also" line for each further file
  SCANNED   the commit the report was made at, or "not recorded"
  EXISTS    whether the file is on the default branch: yes, no, or moved, with the new path
  CHANGED   whether its content differs from the scanned commit: no, yes, with the commits that
            touched it since, or unknown
  COPIED    yes when the file matches a --copied pattern, by its old path or its new one

CHANGED is about the file, not the finding. "no" does not prove a finding open (what closes it can
be in another file), and "yes" does not prove it fixed.

The report is somebody else's text. Its messages, rule descriptions and snippets are never printed.
A rule id, or a path the repository does not have, is printed only when it is made
of the characters such a name is made of; otherwise its length is printed in its place.

The first line is the verdict:
  READ        every finding's file was compared with the scanned commit
  PARTIAL     at least one could not be. The NOTE lines say why
  UNREADABLE  the report is not a SARIF 2.1 file this script can read

Exit code: 0 READ, 1 PARTIAL, 2 UNREADABLE, 5 not a git checkout or no such ref, 64 usage.
Standard library only.
"""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

EXIT = {"READ": 0, "PARTIAL": 1, "UNREADABLE": 2}
NOT_FOUND, USAGE = 5, 64

COMMIT = re.compile(r"[0-9a-fA-F]{7,64}")
RULE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/@+#-]{0,119}")
PATH = re.compile(r"[A-Za-z0-9_.@+/-]{1,200}")
RANK = {"critical": 4, "high": 3, "error": 3, "medium": 2, "moderate": 2, "warning": 2, "low": 1, "note": 1, "none": 0}
WORDS = ("critical", "high", "medium", "moderate", "low")
LEVELS = ("error", "warning", "note", "none")
SHOWN_COMMITS = 5

Tree = dict[str, tuple[str, str]]  # path -> (mode, object id)


def obj(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def index(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else -1


def withheld(value: str) -> str:
    return f"(withheld: {len(value)} characters)"


def show(name: str) -> str:
    """A file name git has, or a ref, on one line: quoted when it holds anything unusual."""
    return name if PATH.fullmatch(name) else json.dumps(name)


def git(root: Path, *args: str) -> str | None:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "LC_ALL": "C"}
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, env=env,
                          encoding="utf-8", errors="replace")
    return done.stdout if done.returncode == 0 else None


def commit_id(root: Path, name: str) -> str | None:
    found = git(root, "rev-parse", "-q", "--verify", "--end-of-options", f"{name}^{{commit}}")
    return found.strip() if found else None


def default_ref(root: Path) -> str | None:
    """The default branch as a full ref, the remote's copy of it when the checkout has one."""
    here = "refs/remotes/origin/"
    head = (git(root, "symbolic-ref", "-q", here + "HEAD") or "").strip()
    names = [head] if head.startswith(here) else []
    names += [prefix + n for prefix in (here, "refs/heads/") for n in ("main", "master")]
    return next((n for n in names if commit_id(root, n)), None)


# --- the report -----------------------------------------------------------------------------------


def severity(result: dict[str, Any], rule: dict[str, Any]) -> tuple[str, int]:
    """(what to print, rank). The finding's own answer comes before its rule's."""
    for props in (obj(result.get("properties")), obj(rule.get("properties"))):
        word = text(props.get("severity")).lower()
        if word in WORDS:
            return word, RANK[word]
        try:
            score = float(props.get("security-severity"))
        except (TypeError, ValueError, OverflowError):
            continue
        if 0 <= score <= 10:
            word = "critical" if score >= 9 else "high" if score >= 7 else "medium" if score >= 4 else "low"
            return f"{word} ({score:g})", RANK[word]
    level = result.get("level") or obj(rule.get("defaultConfiguration")).get("level") or "warning"
    return (f"{level} (level)", RANK[level]) if level in LEVELS else ("unknown", 0)


def rule_of(run: dict[str, Any], result: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """(the rule id, the rule's own entry) for a finding, from the tool or one of its extensions."""
    tool, ref = obj(run.get("tool")), obj(result.get("rule"))
    part = obj(tool.get("driver"))
    extensions = items(tool.get("extensions"))
    where = index(obj(ref.get("toolComponent")).get("index"))
    if 0 <= where < len(extensions):
        part = obj(extensions[where])
    rules = [obj(r) for r in items(part.get("rules"))]
    name = text(result.get("ruleId")) or text(ref.get("id"))
    at = index(result.get("ruleIndex", ref.get("index")))
    rule = rules[at] if 0 <= at < len(rules) else {}
    if not rule and name:
        # "RULE/sub" is a finding of the rule "RULE".
        rule = next((r for r in rules if text(r.get("id")) in (name, name.rpartition("/")[0]) and r.get("id")), {})
    return name or text(rule.get("id")), rule


def uri_path(uri: str) -> str | None:
    """The path of a relative or file: address; None for any other."""
    try:
        parts = urlsplit(uri)
    except ValueError:
        return None
    return unquote(parts.path) if parts.scheme in ("", "file") else None


def repo_path(run: dict[str, Any], location: dict[str, Any], root: Path) -> str | None:
    """The path a location names, from the top of the repository; None when it is outside or no path.
    It is only ever looked up in git's trees, never opened."""
    at = index(location.get("index"))
    artifacts = items(run.get("artifacts"))
    if not text(location.get("uri")) and 0 <= at < len(artifacts):
        location = obj(obj(artifacts[at]).get("location"))
    bases = obj(run.get("originalUriBaseIds"))
    path = uri_path(text(location.get("uri")))
    seen: set[str] = set()
    while path and not path.startswith("/"):
        base = text(location.get("uriBaseId"))
        if base in seen or base not in bases:
            break
        seen.add(base)
        location = obj(bases[base])
        above = uri_path(text(location.get("uri"))) or ""
        joined = posixpath.join(above, path)
        if above.startswith("/") and not inside(joined, root):
            break  # the scanner's own folder, on its own machine: the path below it is what counts
        path = joined
    if not path:
        return None
    if path.startswith("/"):
        if not inside(path, root):
            return None
        path = posixpath.relpath(path, str(root))
    if not path.isprintable():
        return None
    path = posixpath.normpath(path)
    return None if path == ".." or path.startswith("../") else path


def inside(path: str, root: Path) -> bool:
    return (posixpath.normpath(path) + "/").startswith(str(root).rstrip("/") + "/")


def read_report(report: dict[str, Any], root: Path) -> tuple[list[dict[str, Any]], list[str]]:
    findings: list[dict[str, Any]] = []
    notes: list[str] = []
    other = 0
    for number, run in enumerate((obj(r) for r in items(report.get("runs"))), 1):
        if not isinstance(run.get("results"), list):
            notes.append(f"run {number} of the report holds no list of results: the scan did not finish, or they "
                         "are in another file")
        if any(obj(i).get("executionSuccessful") is False for i in items(run.get("invocations"))):
            notes.append(f"run {number} of the report says the scan did not succeed: it may have missed findings")
        given = {text(obj(v).get("revisionId")).lower() for v in items(run.get("versionControlProvenance"))} - {""}
        commit = given.pop() if len(given) == 1 else None
        if given:
            notes.append(f"run {number} of the report names several commits: give the right one with --commit")
        elif commit and not COMMIT.fullmatch(commit):
            notes.append(f"run {number} of the report records a revision that is not a commit id")
            commit = None
        for result in map(obj, items(run.get("results"))):
            # A result can also say that a check passed, or did not apply.
            if result.get("kind", "fail") not in ("fail", "open", "review"):
                other += 1
                continue
            rule_id, rule = rule_of(run, result)
            shown, rank = severity(result, rule)
            files: list[dict[str, Any]] = []
            for place in items(result.get("locations")):
                physical = obj(obj(place).get("physicalLocation"))
                if not physical:
                    continue
                path = repo_path(run, obj(physical.get("artifactLocation")), root)
                line = index(obj(physical.get("region")).get("startLine"))
                if path not in [f["path"] for f in files]:
                    files.append({"path": path, "line": line if line > 0 else None})
            suppressed = any(obj(s).get("status", "accepted") == "accepted" for s in items(result.get("suppressions")))
            findings.append({
                "id": f"F{len(findings) + 1}", "severity": shown, "rank": rank,
                "rule": rule_id if RULE.fullmatch(rule_id) else withheld(rule_id) if rule_id else "(none given)",
                "files": files or [{"path": None, "line": None}], "scanned": commit,
                "suppressed": suppressed, "absent": result.get("baselineState") == "absent",
            })
    if other:
        notes.append(f"{other} results of the report are not findings (a check that passed or did not apply)")
    for key, words in (("suppressed", "suppressed"), ("absent", "gone since an earlier scan")):
        marked = [f["id"] for f in findings if f[key]]
        if marked:
            notes.append(f"the report itself marks as {words}: {', '.join(marked)}")
    return findings, notes


# --- the repository -------------------------------------------------------------------------------


class Repo:
    """What git knows about two commits. Each question is asked once."""

    def __init__(self, root: Path, ref: str, head: str) -> None:
        self.root, self.ref, self.head = root, ref, head
        self.trees: dict[str, Tree] = {}
        self.renames: dict[str, dict[str, str] | None] = {}

    def tree(self, commit: str) -> Tree:
        if commit not in self.trees:
            rows = (git(self.root, "ls-tree", "-r", "-z", "--full-tree", commit) or "").split("\0")
            pairs = [row.split("\t", 1) for row in rows if "\t" in row]
            self.trees[commit] = {name: (meta.split()[0], meta.split()[2]) for meta, name in pairs}
        return self.trees[commit]

    def at(self, commit: str, path: str) -> Tree:
        """The file, or everything below the directory, by path relative to it."""
        tree = self.tree(commit)
        if path in tree:
            return {"": tree[path]}
        below = "" if path == "." else path + "/"
        return {name[len(below):]: entry for name, entry in tree.items() if name.startswith(below)}

    def moved(self, commit: str, path: str) -> str | None:
        """Where a file of that commit is on the default branch, when git sees a rename."""
        if commit not in self.renames:
            out = git(self.root, "diff", "--no-ext-diff", "-M", "-l0", "--diff-filter=R", "--name-status", "-z",
                      commit, self.head, "--")
            cells = (out or "").split("\0")
            self.renames[commit] = None if out is None else dict(zip(cells[1::3], cells[2::3]))
        return (self.renames[commit] or {}).get(path)

    def commits(self, commit: str, *paths: str) -> list[str]:
        out = git(self.root, "--literal-pathspecs", "log", "--format=%H", f"{commit}..{self.head}", "--", *paths)
        return (out or "").split()

    def compare(self, path: str, commit: str | None) -> dict[str, Any]:
        """exists: yes, no, moved. changed: yes, no, unknown."""
        now = self.at(self.head, path)
        r: dict[str, Any] = {"exists": "yes" if now else "no", "moved_to": None, "changed": "unknown", "commits": [],
                             "known": bool(now)}
        if commit is None:
            return r
        then = self.at(commit, path)
        r["known"] = bool(now or then)
        if not then:
            r["not_scanned"] = True
            return r
        paths = [path]
        if not now and (new := self.moved(commit, path)):
            r["exists"], r["moved_to"], now = "moved", new, self.at(self.head, new)
            paths.append(new)
        if any(mode in ("120000", "160000") for mode, _ in then.values()):
            r["link"] = True
        elif now == then:
            r["changed"] = "no"
        else:
            r["changed"], r["commits"] = "yes", self.commits(commit, *paths)
        return r


def copied(path: str, patterns: list[str]) -> bool:
    return any(p == "." or path == p or path.startswith(p + "/") or fnmatch.fnmatchcase(path, p) for p in patterns)


def names(ids: list[str]) -> str:
    return ", ".join(ids)


def report_notes(root: Path, report: Path) -> list[str]:
    """The report describes holes: say so when it lies where a commit could pick it up."""
    path = report.resolve()
    if not inside(str(path), root):
        return []
    if git(root, "--literal-pathspecs", "ls-files", "--error-unmatch", "--", str(path)) is not None:
        return ["the report is TRACKED by git in this checkout: tell the owner, and do not push"]
    if git(root, "check-ignore", "-q", "--", str(path)) is None:
        return ["the report is inside the checkout and git does not ignore it: move it out before any commit"]
    return []


def build(report: dict[str, Any], root: Path, ref: str, patterns: list[str] | None = None,
          commit: str | None = None) -> dict[str, Any]:
    """Every finding with the state of its files. ref must name a commit of the checkout."""
    head = commit_id(root, ref)
    assert head is not None
    repo = Repo(root, ref, head)
    patterns = [posixpath.normpath(p) for p in patterns or []]
    findings, notes = read_report(report, root)
    resolved: dict[str, str | None] = {}
    conflict: list[str] = []
    why: dict[str, list[str]] = {k: [] for k in ("none", "missing", "outside", "not_scanned", "link", "nofile")}
    for f in findings:
        if commit and f["scanned"] and not f["scanned"].startswith(commit.lower()) \
                and not commit.lower().startswith(f["scanned"]):
            conflict.append(f["id"])
        f["commit_from"] = "report" if f["scanned"] else "--commit" if commit else None
        f["scanned"] = f["scanned"] or (commit.lower() if commit else None)
        if f["scanned"] and f["scanned"] not in resolved:
            resolved[f["scanned"]] = commit_id(root, f["scanned"])
        base = resolved.get(f["scanned"]) if f["scanned"] else None
        if base is None:
            why["missing" if f["scanned"] else "none"].append(f["id"])
        for file in f["files"]:
            path = file["path"]
            if path is None:
                file.update(exists="unknown", moved_to=None, changed="unknown", commits=[], copied=False)
                why["nofile"].append(f["id"])
                continue
            state = repo.compare(path, base)
            for key in ("not_scanned", "link"):
                if state.pop(key, False):
                    why[key].append(f["id"])
            file["copied"] = any(copied(p, patterns) for p in (path, state["moved_to"]) if p)
            if not state.pop("known") and not PATH.fullmatch(path):
                file["path"] = withheld(path)
            file.update(state)
    if conflict:
        notes.append(f"{names(conflict)}: the report records another commit than --commit, and the report's is used")
    for key, words in (
        ("none", "the report records no commit, so nothing says what changed since: ask when it was made, and give "
                 "the commit with --commit"),
        ("missing", "the scanned commit is not in this checkout: fetch it, or check that the report is about this "
                    "repository"),
        ("nofile", "no file of this repository is named"),
        ("not_scanned", "the file is not in the scanned commit: the scan may have started at a subfolder, read "
                        "uncommitted files, or been of another repository"),
        ("link", "a symbolic link or a submodule: its target was not compared"),
    ):
        if why[key]:
            notes.append(f"{names(list(dict.fromkeys(why[key])))}: {words}")
    for base in sorted({c for c in resolved.values() if c}):
        if git(root, "merge-base", "--is-ancestor", base, head) is None:
            notes.append(f"the scanned commit {base[:12]} is not in the history of {show(short(ref))}: the commits "
                         "listed as touching a file may be incomplete")
        if repo.renames.get(base, {}) is None:
            notes.append(f"git could not compare {base[:12]} for renames: a file listed as gone may have moved")
    for pattern in patterns:
        if not any(copied(p, [pattern]) for p in repo.tree(head)):
            notes.append(f"--copied {show(pattern)} matches no file on {show(short(ref))}")
    partial = any(why.values())
    findings.sort(key=lambda f: -f["rank"])
    return {"verdict": "PARTIAL" if partial else "READ", "ref": short(ref), "head": head, "findings": findings,
            "notes": notes}


def short(ref: str) -> str:
    return ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")


# --- output ---------------------------------------------------------------------------------------


def cells(f: dict[str, Any], file: dict[str, Any]) -> list[str]:
    if file["path"] is None:
        name = "(no file)"
    else:
        name = file["path"] if file["path"].startswith("(withheld") else show(file["path"])
        name += f":{file['line']}" if file["line"] else ""
    changed = file["changed"]
    if file["commits"]:
        more = len(file["commits"]) - SHOWN_COMMITS
        changed += ": " + " ".join(c[:9] for c in file["commits"][:SHOWN_COMMITS]) + (f" +{more}" if more > 0 else "")
    exists = f"moved to {show(file['moved_to'])}" if file["moved_to"] else file["exists"]
    return [f["id"], f["severity"], f["rule"], name, (f["scanned"] or "not recorded")[:12], exists, changed,
            "yes" if file["copied"] else "no"]


def render(r: dict[str, Any]) -> str:
    count = len(r["findings"])
    out = [f"{r['verdict']}  {count} finding{'' if count == 1 else 's'}, against {show(r['ref'])} at {r['head'][:12]}"]
    rows = [["ID", "SEVERITY", "RULE", "FILE", "SCANNED", "EXISTS", "CHANGED", "COPIED"]]
    for f in r["findings"]:
        for i, file in enumerate(f["files"]):
            row = cells(f, file)
            rows.append(row if i == 0 else [row[0], "also", "", *row[3:]])
    if count:
        widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
        out += ["  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in rows]
    out += [f"NOTE  {n}" for n in r["notes"]]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json, args, patterns = False, [], []
    given: dict[str, str] = {}
    while argv:
        a = argv.pop(0)
        if a == "--json":
            as_json = True
        elif a in ("--copied", "--commit", "--ref") and argv:
            if a == "--copied":
                patterns.append(argv.pop(0))
            else:
                given[a] = argv.pop(0)
        elif a.startswith("-"):
            print(__doc__, file=sys.stderr)
            return USAGE
        else:
            args.append(a)
    commit = given.get("--commit")
    if not 1 <= len(args) <= 2 or "" in patterns or (commit is not None and not COMMIT.fullmatch(commit)):
        print(__doc__, file=sys.stderr)
        return USAGE
    root = Path(args[1] if len(args) > 1 else ".")
    top = git(root, "rev-parse", "--show-toplevel") if root.is_dir() else None
    if top is None:
        print(f"ERROR  {show(str(root))} is not inside a git checkout", file=sys.stderr)
        return NOT_FOUND
    root = Path(top.removesuffix("\n"))
    ref = given.get("--ref") or default_ref(root)
    if ref is None or commit_id(root, ref) is None:
        print("ERROR  no such ref here" if ref else "ERROR  no default branch found: name one with --ref",
              file=sys.stderr)
        return NOT_FOUND
    try:
        report = json.loads(Path(args[0]).read_text(encoding="utf-8-sig"))
    except OSError as e:
        print(f"UNREADABLE  the report could not be opened: {e.strerror}")
        return EXIT["UNREADABLE"]
    except (ValueError, RecursionError):
        # The parser's own message can quote the file.
        print("UNREADABLE  the report is not JSON")
        return EXIT["UNREADABLE"]
    if not isinstance(obj(report).get("runs"), list) or not text(report.get("version")).startswith("2.1"):
        print("UNREADABLE  the report is JSON, but not SARIF 2.1")
        return EXIT["UNREADABLE"]
    result = build(report, root, ref, patterns, commit)
    result["notes"] += report_notes(root, Path(args[0]))
    print(json.dumps(result, indent=2) if as_json else render(result))
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
