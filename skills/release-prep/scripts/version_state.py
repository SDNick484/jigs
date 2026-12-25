#!/usr/bin/env python3
"""Say whether a checkout is ready to have a release prepared, the same way every time.

Usage: version_state.py [PATH] [--ref REF] [--repo OWNER/REPO] [--no-ci] [--json]

PATH is a git checkout (default: the current directory). Everything is read with read-only git
commands: nothing is fetched, written or checked out, so the answer is as fresh as the last fetch
(the `origin/<default branch>` it names is what it read). Only the CI line goes to the network,
through ci_state.py beside this file and `gh`; if that cannot be read it says UNKNOWN, never an
error. --no-ci skips it. --ref reads the version files at that ref instead of the working tree.

Reports, in this order:
  VERSION    every place a version is stated, and whether they agree. Places: pyproject.toml
             (static, or the module constant it points to), a module constant (`__version__`,
             `VERSION`) in a version module or package `__init__.py`, setup.cfg, Cargo.toml, a
             VERSION file, JSON manifests (package.json, plugin.json, marketplace.json,
             server.json, manifest.json), and the changelog's newest version heading.
  TAG        the newest version tag reachable from the default branch.
  COMMITS    the commits on the default branch since that tag.
  CHANGELOG  whether its unreleased section is empty while commits exist.
  CI         ci_state.py's verdict for the default branch at its head on GitHub.
  RULES      lines in the repo's rules files that say it has no versions.

The first line is the verdict:
  READY               versions agree with the tag (or there is no tag), commits exist since it,
                      and CI is GREEN: a release can be prepared
  BLOCKED             versions disagree, the tag is ahead of the files, or CI is not GREEN
                      (UNKNOWN counts): every reason follows as a STOP line
  PREPARED            the stated versions are already ahead of the tag: what is left is to merge
                      and tag, which is the owner's
  NOTHING_TO_RELEASE  the tag is the head of the default branch
  NO_VERSIONS         no version is stated anywhere and there is no tag: the repo follows its
                      default branch, and a release skill leaves it alone

Exit code: 0 READY, 1 BLOCKED, 2 PREPARED, 3 NOTHING_TO_RELEASE, 4 NO_VERSIONS, 5 not a git
checkout, 64 usage. Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import Any

EXIT = {"READY": 0, "BLOCKED": 1, "PREPARED": 2, "NOTHING_TO_RELEASE": 3, "NO_VERSIONS": 4}
NOT_A_REPO, USAGE = 5, 64

CI_VERDICTS = {"GREEN", "FAILED", "PENDING", "REQUEUE", "NO_CI", "NO_BRANCH"}
VERSION_MODULES = {"__init__.py", "_version.py", "version.py", "__version__.py", "__about__.py"}
JSON_MANIFESTS = {"package.json", "plugin.json", "marketplace.json", "server.json", "manifest.json"}
CHANGELOGS = ("changelog.md", "changes.md", "history.md", "news.md")
RULES_FILES = ("CLAUDE.md", "AGENTS.md", "GEMINI.md", "CONTRIBUTING.md")
SKIP_DIRS = {"tests", "test", "node_modules", "vendor", "docs", "examples", ".worktrees", ".venv", "build", "dist"}
TAG = re.compile(r"^(?:v|release[-/])?(\d+(?:\.\d+)+\S*)$")
CONSTANT = re.compile(r"""^(?:__version__|VERSION)\s*(?::\s*\w+\s*)?=\s*["']([^"']+)["']""", re.M)
HEADING = re.compile(r"^##\s+\[?v?(\d+(?:\.\d+)+[^\]\s]*)\]?")
UNRELEASED = re.compile(r"^##\s+\[?unreleased\]?", re.I)
NO_VERSION_RULE = re.compile(
    r"(\bno versions?\b|\b(?:neither|never|not|n't|without)\b[^.\n]{0,30}\b(?:carry|carries|have|has|state|states|use|uses|keep)\b"
    r"[^.\n]{0,20}\bversions?\b|\bfollows? (?:the commits on |the head of )?(?:the )?(?:`?main`?|default branch))", re.I)
SLUG = re.compile(r"github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
HINT = re.compile(r"\b(breaking|behaviou?r change|incompatible)\b", re.I)

Ci = Callable[[str, str], "tuple[str, str, str]"]


def git(root: Path, *args: str) -> str | None:
    """stdout of a read-only git command, or None when it fails. GIT_OPTIONAL_LOCKS=0 keeps even
    `git status` from refreshing the index. A name or a message need not be UTF-8: such a byte is
    kept in a form that git gets back unchanged, and `readable` makes it printable."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, env=env,
                          encoding="utf-8", errors="surrogateescape")
    return done.stdout if done.returncode == 0 else None


def readable(value: Any) -> Any:
    """The same text, list or dict with "?" for what is not UTF-8."""
    if isinstance(value, str):
        return value.encode("utf-8", "replace").decode("utf-8")
    if isinstance(value, dict):
        return {readable(k): readable(v) for k, v in value.items()}
    return [readable(v) for v in value] if isinstance(value, (list, tuple)) else value


def version_key(v: str) -> tuple[Any, ...]:
    """Order versions by their numbers; 1.0.0rc1 sorts before 1.0.0."""
    m = re.match(r"(\d+(?:\.\d+)*)(.*)", v)
    if not m:
        return ((), 0, v)
    nums = [int(n) for n in m.group(1).split(".")]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    return (tuple(nums), 1 if not m.group(2) else 0, m.group(2))


class Tree:
    """The files of a checkout: the working tree, or a ref's tree when `ref` is given."""

    def __init__(self, root: Path, ref: str | None = None) -> None:
        self.root, self.ref = root, ref

    def files(self) -> list[str]:
        out = (git(self.root, "ls-tree", "-r", "-z", "--name-only", self.ref) if self.ref
               else git(self.root, "ls-files", "-z"))  # without -z a name that is not ASCII comes in quotes
        return sorted(p for p in (out or "").split("\0") if p and not set(p.split("/")[:-1]) & SKIP_DIRS)

    def read(self, path: str) -> str | None:
        if self.ref:
            return git(self.root, "show", f"{self.ref}:{path}")
        try:
            return (self.root / path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None


def toml_versions(text: str, path: str) -> tuple[list[tuple[str, str]], str | None]:
    """((where, value) for each static version, and a note when the version is declared dynamic)."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return [], f"{path}: not valid TOML, version not read"
    found: list[tuple[str, str]] = []
    for table, keys in (("project", ("project",)), ("poetry", ("tool", "poetry")), ("cargo", ("package",))):
        node: Any = data
        for k in keys:
            node = node.get(k, {}) if isinstance(node, dict) else {}
        if isinstance(node, dict) and isinstance(node.get("version"), str):
            found.append((f"{path} [{'.'.join(keys)}]", node["version"]))
    note = None
    if not found and "version" in (data.get("project", {}).get("dynamic") or []):
        dyn = data.get("tool", {}).get("setuptools", {}).get("dynamic", {}).get("version", {})
        hatch = data.get("tool", {}).get("hatch", {}).get("version", {})
        src = dyn.get("attr") or dyn.get("file") or hatch.get("path") or "no source found in the file"
        note = f"{path}: version is dynamic, read from {src}"
    return found, note


def json_versions(text: str, path: str) -> list[tuple[str, str]]:
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    found = []
    if isinstance(data.get("version"), str):
        found.append((path, data["version"]))
    meta = data.get("metadata")
    if isinstance(meta, dict) and isinstance(meta.get("version"), str):
        found.append((f"{path} metadata", meta["version"]))
    for i, p in enumerate(data.get("plugins") or []):
        if isinstance(p, dict) and isinstance(p.get("version"), str):
            found.append((f"{path} plugins[{i}]", p["version"]))
    return found


def find_places(tree: Tree) -> tuple[list[dict[str, str]], list[str]]:
    """Every place a version is stated, and notes about places that could not be read."""
    places: list[dict[str, str]] = []
    notes: list[str] = []

    def add(where: str, value: str, kind: str) -> None:
        places.append({"where": where, "value": value.strip().lstrip("v"), "kind": kind})

    for path in tree.files():
        name, depth = path.rsplit("/", 1)[-1], path.count("/")
        text = None
        if name in ("pyproject.toml", "Cargo.toml") and depth <= 1:
            text = tree.read(path) or ""
            found, note = toml_versions(text, path)
            for where, value in found:
                add(where, value, "package metadata")
            if note:
                notes.append(note)
        elif name == "setup.cfg" and depth == 0:
            m = re.search(r"^version\s*=\s*([^\s#]+)", tree.read(path) or "", re.M)
            if m and not m.group(1).startswith(("attr:", "file:")):
                add(path, m.group(1), "package metadata")
        elif name == "VERSION" and depth == 0:
            first = (tree.read(path) or "").strip().splitlines()[:1]
            if first and re.match(r"v?\d", first[0]):
                add(path, first[0], "version file")
        elif name in VERSION_MODULES and depth <= 3 and name.endswith(".py"):
            m = CONSTANT.search(tree.read(path) or "")
            if m:
                add(path, m.group(1), "module constant")
        elif name in JSON_MANIFESTS and depth <= 2:
            for where, value in json_versions(tree.read(path) or "", path):
                add(where, value, "manifest")
    return places, notes


def read_changelog(tree: Tree) -> dict[str, Any] | None:
    """{path, heading (newest version heading, or None), has_unreleased, unreleased_empty, text}."""
    path = next((p for p in tree.files() if "/" not in p and p.lower() in CHANGELOGS), None)
    text = tree.read(path) if path else None
    if path is None or text is None:
        return None
    heading, section, in_section, has_unreleased = None, [], False, False
    for line in text.splitlines():
        if line.startswith("## "):
            if UNRELEASED.match(line):
                in_section, has_unreleased = True, True
                continue
            in_section = False
            m = HEADING.match(line)
            if m and heading is None:
                heading = m.group(1)
        elif in_section:
            section.append(line)
    entries = [ln for ln in section if ln.strip() and not ln.lstrip().startswith(("#", "<!--", "---"))]
    return {"path": path, "heading": heading, "has_unreleased": has_unreleased,
            "unreleased_empty": not entries, "text": "\n".join(section)}


def default_branch(root: Path) -> tuple[str | None, str | None]:
    """(branch name, the full ref to read it at): under refs/remotes/origin/ when the checkout has it.

    The remote chooses this name, and "a/--output=x" is a legal one. Git is only ever given the full
    ref, which cannot start with a dash and so cannot be read as an option."""
    head = git(root, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    here = "refs/remotes/origin/"
    name = head.strip().removeprefix(here) if head and head.startswith(here) else None
    if name is None:
        name = next((n for n in ("main", "master")
                     if git(root, "rev-parse", "-q", "--verify", f"refs/heads/{n}") is not None), None)
    if name is None:
        cur = git(root, "symbolic-ref", "-q", "HEAD")
        name = cur.strip().removeprefix("refs/heads/") if cur else None
    if name is None:
        return None, None
    remote = f"refs/remotes/origin/{name}"
    here = git(root, "rev-parse", "-q", "--verify", remote) is not None
    return name, remote if here else f"refs/heads/{name}"


def shown(root: Path, ref: str) -> str:
    """The ref as a reader writes it (origin/main, main). Kept whole when the short form would start
    with a dash, or when git reads it as something else, such as a tag of that name."""
    short = ref.removeprefix("refs/remotes/").removeprefix("refs/heads/")
    if short.startswith("-"):
        return ref
    same = git(root, "rev-parse", "-q", "--verify", short) == git(root, "rev-parse", "-q", "--verify", ref)
    return short if same else ref


def latest_tag(root: Path, ref: str) -> tuple[str, str] | None:
    """(tag, version) of the newest version tag reachable from ref."""
    best = None
    for tag in (git(root, "tag", "--merged", ref) or "").split():
        m = TAG.match(tag)
        if m and (best is None or version_key(m.group(1)) > version_key(best[1])):
            best = (tag, m.group(1))
    return best


def rules_notes(tree: Tree) -> tuple[list[str], list[str]]:
    """(rules files that exist, lines in them that say the repo has no versions)."""
    present, hits = [], []
    files = set(tree.files())
    for name in RULES_FILES:
        if name not in files:
            continue
        present.append(name)
        for n, line in enumerate((tree.read(name) or "").splitlines(), 1):
            if NO_VERSION_RULE.search(line) and len(hits) < 4:
                hits.append(f"{name}:{n}: {line.strip()[:160]}")
    return present, hits


def run_ci(slug: str, branch: str) -> tuple[str, str, str]:
    """(verdict, head sha, detail) from ci_state.py. Anything but a verdict it printed is UNKNOWN."""
    script = Path(__file__).resolve().parent / "ci_state.py"
    try:
        done = subprocess.run([sys.executable, str(script), slug, f"ref:{branch}"],
                              capture_output=True, text=True, timeout=90)
    except FileNotFoundError:
        return "UNKNOWN", "", "ci_state.py is missing"
    except subprocess.TimeoutExpired:
        return "UNKNOWN", "", "GitHub did not answer in 90 seconds"
    return parse_ci(done.stdout, done.stderr)


def parse_ci(stdout: str, stderr: str) -> tuple[str, str, str]:
    """A traceback or an unreadable answer (gh missing, signed out, offline) is UNKNOWN: its exit
    code 1 would otherwise read as FAILED."""
    first = stdout.strip().splitlines()[0] if stdout.strip() else ""
    word = first.split(None, 1)[0] if first else ""
    if word not in CI_VERDICTS:
        why = (stderr.strip().splitlines() or ["no answer"])[-1][:160]
        return "UNKNOWN", "", why
    head = re.search(r"head ([0-9a-f]{7,40})", first)
    return word, head.group(1) if head else "", first[len(word):].strip()


def build(root: Path, ref: str | None = None, slug: str | None = None, ci: Ci | None = run_ci) -> dict[str, Any]:
    """Read everything and decide. `ci` is None for --no-ci."""
    branch, full_ref = default_branch(root)
    branch_ref = shown(root, full_ref) if full_ref else None  # for people; git gets full_ref
    tree = Tree(root, ref)
    places, notes = find_places(tree)
    changelog = read_changelog(tree)
    if changelog and changelog["heading"]:
        places.append({"where": f"{changelog['path']} newest heading", "value": changelog["heading"], "kind": "changelog"})
    present, rule_hits = rules_notes(tree)
    tag = latest_tag(root, full_ref) if full_ref else None

    commits: list[str] = []
    merges = 0
    if full_ref:
        span = f"{tag[0]}..{full_ref}" if tag else full_ref
        # The last "--": a tracked file with the ref's name would otherwise make the argument ambiguous.
        commits = (git(root, "log", "--no-merges", "--format=%h %s", "--end-of-options", span, "--") or "").splitlines()
        merges = len((git(root, "log", "--merges", "--format=%h", "--end-of-options", span, "--") or "").split())

    values = sorted({p["value"] for p in places}, key=version_key)
    agree = len(values) <= 1
    version = values[0] if agree and values else None
    relation = None
    if version and tag:
        a, b = version_key(version), version_key(tag[1])
        relation = "same" if a == b else "ahead" if a > b else "behind"

    stop: list[str] = []
    out_notes = list(notes)
    if not agree:
        stop.append("the stated versions disagree: " + ", ".join(
            f"{p['where']} says {p['value']}" for p in places))
    if relation == "behind":
        stop.append(f"the newest tag {tag[0]} is ahead of the stated version {version}: "
                    "a tag was made without the files being bumped, or a bump was lost")

    head_local = (git(root, "rev-parse", "-q", "--verify", full_ref) or "").strip() if full_ref else ""
    cur = (git(root, "rev-parse", "-q", "--verify", "HEAD") or "").strip()
    if branch_ref and cur and head_local and cur != head_local and not ref:
        out_notes.append(f"the checkout is not at {branch_ref}: the files were read from the working tree; "
                         f"add --ref {shlex.quote(branch_ref)} to read them there")
    if not ref and (git(root, "status", "--porcelain") or "").strip():
        out_notes.append("the working tree has uncommitted changes, and they are what was read")
    if full_ref and not full_ref.startswith("refs/remotes/"):
        out_notes.append(f"no origin/{branch} here: the local {branch} was read, and it may not match GitHub")

    quiet = not places and tag is None
    verdict_ci: tuple[str, str, str] = ("SKIPPED", "", "")
    if quiet:
        verdict_ci = ("SKIPPED", "", "nothing to release")
    elif ci is None:
        verdict_ci = ("SKIPPED", "", "--no-ci")
    elif not slug or not branch:
        verdict_ci = ("UNKNOWN", "", "no GitHub repository found for the origin remote; pass --repo")
    else:
        verdict_ci = ci(slug, branch)
        if verdict_ci[1] and head_local and not head_local.startswith(verdict_ci[1][:7]):
            out_notes.append(f"CI was read at {verdict_ci[1][:7]}, but {branch_ref} here is at {head_local[:7]}: "
                             "fetch, or the answer is about a different commit")
    if verdict_ci[0] not in ("GREEN", "SKIPPED") and not quiet:
        stop.append(f"the default branch's CI is {verdict_ci[0]}"
                    + (f" ({verdict_ci[2]})" if verdict_ci[0] == "UNKNOWN" else "")
                    + (": read it by hand before going on" if verdict_ci[0] == "UNKNOWN" else ""))

    unreleased_empty_with_commits = bool(
        changelog and changelog["unreleased_empty"] and commits and relation != "ahead")
    if changelog is None:
        out_notes.append("no changelog file at the top level")
    elif not changelog["has_unreleased"] and relation != "ahead":
        out_notes.append(f"{changelog['path']} has no unreleased section")
    if tag is None and not quiet:
        out_notes.append("no version tag reachable from the default branch: this is the first release, "
                         "or the tags are not in this checkout (git tag --list)")
    if tag and not places:
        out_notes.append("a tag exists but no file states a version: the version may come from the tag itself")
    if rule_hits and places:
        out_notes.append("a rules file mentions having no versions, yet a version is stated: read the RULES lines first")

    if quiet:
        state = "NO_VERSIONS"
    elif stop:
        state = "BLOCKED"
    elif relation == "ahead":
        state = "PREPARED"
    elif tag and not commits and not merges:
        state = "NOTHING_TO_RELEASE"
    else:
        state = "READY"

    breaking = bool(changelog and HINT.search(changelog["text"])) or any(HINT.search(c) for c in commits)
    return {
        "state": state, "branch": branch, "ref": branch_ref, "places": places, "agree": agree,
        "version": version, "tag": tag[0] if tag else None, "tag_version": tag[1] if tag else None,
        "relation": relation, "commits": commits, "merges": merges,
        "changelog": {k: v for k, v in changelog.items() if k != "text"} if changelog else None,
        "unreleased_empty_with_commits": unreleased_empty_with_commits,
        "breaking_hint": breaking, "ci": {"verdict": verdict_ci[0], "head": verdict_ci[1], "detail": verdict_ci[2]},
        "rules_files": present, "rules_no_versions": rule_hits, "stop": stop, "notes": out_notes,
    }


def render(r: dict[str, Any]) -> str:
    since = f"since {r['tag']}" if r["tag"] else "on the branch (no tag)"
    n = len(r["commits"])
    head = {
        "READY": f"READY  {n} commits {since} on {r['ref']}; CI {r['ci']['verdict']}",
        "BLOCKED": f"BLOCKED  {len(r['stop'])} reason(s) below",
        "PREPARED": f"PREPARED  the files say {r['version']}, the newest tag is {r['tag']}: merge, then tag (the owner's)",
        "NOTHING_TO_RELEASE": f"NOTHING_TO_RELEASE  {r['tag']} is the head of {r['ref']}",
        "NO_VERSIONS": "NO_VERSIONS  no version is stated anywhere and there is no tag: it follows its default branch; leave it alone",
    }[r["state"]]
    out = [head]
    if r["places"]:
        out.append(f"VERSION  {'AGREE ' + str(r['version']) if r['agree'] else 'DISAGREE'} ({len(r['places'])} places)")
        out += [f"  {p['where']}: {p['value']} ({p['kind']})" for p in r["places"]]
    else:
        out.append("VERSION  none stated")
    out.append(f"TAG  {r['tag'] or 'none'}" + (f" (newest reachable from {r['ref']})" if r["tag"] else ""))
    if r["state"] == "NO_VERSIONS":
        out += [f"RULES  {h}" for h in r["rules_no_versions"]]
        out += [f"NOTE  {x}" for x in r["notes"] if not x.startswith("no changelog")]
        return "\n".join(out)
    out.append(f"COMMITS  {n} {since}" + (f" ({r['merges']} merge commits not listed)" if r["merges"] else ""))
    out += [f"  {c}" for c in r["commits"][:25]]
    if n > 25:
        # Both names come from the remote, and this is a command to copy.
        span = shlex.quote(f"{r['tag']}..{r['ref']}" if r["tag"] else r["ref"])
        out.append(f"  ... and {n - 25} more (git log {span})")
    ch = r["changelog"]
    if ch is None:
        out.append("CHANGELOG  none")
    elif r["unreleased_empty_with_commits"]:
        out.append(f"CHANGELOG  {ch['path']}: unreleased section EMPTY with {n} commits since the tag "
                   "(the entries are written from the commits, in the release PR)")
    else:
        out.append(f"CHANGELOG  {ch['path']}: unreleased section "
                   + ("empty" if ch["unreleased_empty"] else "has entries")
                   + (" (expected: the version is already bumped)" if r["relation"] == "ahead" else ""))
    if r["breaking_hint"]:
        out.append("HINT  a commit or the unreleased text says breaking or behaviour change: it is not a patch release")
    ci = r["ci"]
    out.append(f"CI  {ci['verdict']}" + (f"  {ci['detail']}" if ci["detail"] else ""))
    if r["rules_files"]:
        out.append("RULES  read first: " + ", ".join(r["rules_files"]))
    out += [f"RULES  {h}" for h in r["rules_no_versions"]]
    out += [f"NOTE  {x}" for x in r["notes"]]
    out += [f"STOP  {x}" for x in r["stop"]]
    return "\n".join(out)


def main(argv: list[str] | None = None, ci: Ci | None = run_ci) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    opts: dict[str, str | bool] = {"ref": "", "repo": "", "no-ci": False, "json": False}
    path = "."
    seen_path = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--no-ci", "--json"):
            opts[a[2:]] = True
        elif a in ("--ref", "--repo") and i + 1 < len(argv):
            opts[a[2:]] = argv[i + 1]
            i += 1
        elif a.startswith("--") or seen_path:
            print(__doc__, file=sys.stderr)
            return USAGE
        else:
            path, seen_path = a, True
        i += 1
    root = Path(path)
    top = git(root, "rev-parse", "--show-toplevel") if root.is_dir() else None
    if top is None:
        print(f"ERROR  {path} is not inside a git checkout", file=sys.stderr)
        return NOT_A_REPO
    root = Path(top.strip())
    slug = str(opts["repo"]) or None
    if not slug:
        m = SLUG.search((git(root, "remote", "get-url", "origin") or "").strip())
        slug = f"{m.group(1)}/{m.group(2)}" if m else None
    result = build(root, str(opts["ref"]) or None, slug, None if opts["no-ci"] else ci)
    result = readable(result)
    print(json.dumps(result, indent=2) if opts["json"] else render(result))
    return EXIT[result["state"]]


if __name__ == "__main__":
    sys.exit(main())
