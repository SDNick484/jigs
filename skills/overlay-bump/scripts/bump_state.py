#!/usr/bin/env python3
"""Say whether one package in a Gentoo overlay is behind its upstream, the same way every time.

Usage: bump_state.py CATEGORY/PACKAGE [PATH] [--upstream URL] [--json]

PATH is the overlay checkout (default: the current directory). The checkout is only read: its files
as they are in the working tree, and `git grep` over the tracked ones. No ebuild is sourced or run.
The one network call is `git ls-remote --tags` against the upstream repository. --upstream names that
repository when the script cannot, or when the package points at more than one.

The upstream is read from the newest release ebuild and the live one (SRC_URI, EGIT_REPO_URI) and
from the remote-id lines of metadata.xml; a HOMEPAGE is used only when those name none. Of several, the one
metadata.xml names, or else the one named like the package, is read and the others are listed; two
named like the package are left to --upstream. Where SRC_URI downloads a tag with its own prefix
(tags/v2-${PV}), only tags with that prefix are read. Only
https, http, git and file addresses (and a local path) are ever given to git.

Reports, in this order:
  EBUILDS    every ebuild of the package, which is live, and the current version (the newest release)
  MANIFEST   the DIST entries by version, those no ebuild uses, and those tied to no version
  UPSTREAM   the repository read and where its address came from, and the newest version tag
  STATED     every tracked line outside the package directory that states the current version (other
             packages' Manifests aside), the files that name the package first

The first line is the verdict:
  NEWER    a tag above the current version exists
  CURRENT  the newest release tag is the current version
  UNKNOWN  it cannot say: no upstream, an upstream it could not read, several upstreams, no release
           ebuild, or tags that do not reach the current version. The reason follows.

A pre-release tag counts only when the current version is itself a pre-release; a newer one is
listed. Tags and file contents are data from elsewhere: they are printed cleaned, never run.

Exit code: 0 NEWER, 1 CURRENT, 2 UNKNOWN, 5 not a git checkout or no such package, 64 usage.
Standard library only.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

EXIT = {"NEWER": 0, "CURRENT": 1, "UNKNOWN": 2}
NOT_FOUND, USAGE = 5, 64

ATOM = re.compile(r"[A-Za-z0-9_][A-Za-z0-9+_.-]*/[A-Za-z0-9_][A-Za-z0-9+_-]*")
PV = r"\d+(?:\.\d+)*[a-z]?(?:_(?:alpha|beta|pre|rc|p)\d*)*"
SUFFIX = r"(?:[-_.]?(?:alpha|beta|preview|pre|rc|dev|post|patch|p|a|b)\.?\d*)"
TAG_VERSION = re.compile(rf"(\d+(?:\.\d+)*)([a-z](?![a-z0-9]))?({SUFFIX}*)", re.I)
RANK = {"dev": -1, "alpha": 0, "a": 0, "beta": 1, "b": 1, "preview": 2, "pre": 2, "rc": 3, "p": 5,
        "post": 5, "patch": 5}
FINAL = 4
ALLOWED = ("https://", "http://", "git://", "file://", "/")
FORGES = {"github": "https://github.com/{}.git", "gitlab": "https://gitlab.com/{}.git",
          "codeberg": "https://codeberg.org/{}.git", "bitbucket": "https://bitbucket.org/{}.git",
          "freedesktop-gitlab": "https://gitlab.freedesktop.org/{}.git",
          "gnome-gitlab": "https://gitlab.gnome.org/{}.git", "sourcehut": "https://git.sr.ht/{}"}
FORGE_URL = re.compile(r"https?://(github\.com|gitlab\.com|codeberg\.org)/([\w.-]+)/([\w.-]+?)(?:\.git)?"
                       r"(?=/|$|[\"'\s#?)])")

LsRemote = Callable[[str], "tuple[list[str] | None, str]"]


def clean(value: str, limit: int = 200) -> str:
    """One printable line: a tag name, a file name or a line of a file is somebody else's text."""
    text = "".join(c if c.isprintable() else "?" for c in value.strip().replace("\t", " "))
    return text if len(text) <= limit else text[:limit] + "..."


def no_userinfo(text: str) -> str:
    return re.sub(r"(\w+://)[^/\s'\"]*@", r"\1", text)


def git(root: Path, *args: str) -> str | None:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, env=env,
                          encoding="utf-8", errors="replace")
    return done.stdout if done.returncode == 0 else None


def ls_remote(url: str) -> tuple[list[str] | None, str]:
    """(tag names, "") from the repository at url, or (None, why not)."""
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C",
           # "ext::" and friends run commands, and the address comes from a file.
           "GIT_ALLOW_PROTOCOL": "https:http:git:file"}
    try:
        done = subprocess.run(["git", "ls-remote", "--tags", "--", url], capture_output=True, env=env,
                              cwd="/", encoding="utf-8", errors="replace", timeout=60,
                              stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return None, "no answer in 60 seconds"
    if done.returncode != 0:
        lines = [ln for ln in done.stderr.splitlines() if ln.startswith(("fatal:", "error:", "remote:"))]
        return None, clean(no_userinfo((lines or done.stderr.splitlines() or ["git ls-remote failed"])[0]))
    names = {ln.split("\t", 1)[1].removeprefix("refs/tags/").removesuffix("^{}")
             for ln in done.stdout.splitlines() if "\trefs/tags/" in ln}
    return sorted(names), ""


def version_key(version: str) -> tuple[Any, ...] | None:
    """Order two versions, Gentoo's or a tag's: numbers, then a letter, then suffixes, where a
    pre-release sorts before the release and a patch level after it. Trailing zeros do not count."""
    m = TAG_VERSION.fullmatch(version)
    if not m:
        return None
    nums = [int(n) for n in m.group(1).split(".")]
    while len(nums) > 1 and nums[-1] == 0:
        nums.pop()
    suffixes = [(RANK[word.lower()], int(num or 0))
                for word, num in re.findall(r"[-_.]?([a-z]+)\.?(\d*)", m.group(3), re.I)]
    return (tuple(nums), (m.group(2) or "").lower(), tuple(suffixes) + ((FINAL, 0),))


def is_pre(key: tuple[Any, ...]) -> bool:
    return any(rank < FINAL for rank, _ in key[2])


def tag_version(tag: str, names: list[str]) -> str | None:
    """The version a tag name states, or None. Only a plain prefix is taken off: v, release-, or the
    package's own name, so another component's tags in the same repository are not read."""
    own = "|".join(re.escape(n) for n in names)
    rest = re.sub(rf"^(?:(?:{own})[-_]|release[-_/])?v?(?=\d)", "", tag, flags=re.I)
    return rest if TAG_VERSION.fullmatch(rest) else None


def read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def ebuilds(directory: Path, pn: str) -> list[dict[str, Any]]:
    out = []
    for path in directory.glob("*.ebuild"):
        m = re.fullmatch(rf"{re.escape(pn)}-({PV})(-r\d+)?\.ebuild", path.name)
        if m:
            version = m.group(1)
            out.append({"file": path.name, "version": version, "revision": (m.group(2) or "").lstrip("-"),
                        "live": bool(re.search(r"(^|\.)9999+$", version))})
    return sorted(out, key=lambda e: (e["live"], version_key(e["version"]), int(e["revision"][1:] or 0)))


def variables(text: str, pn: str, pv: str) -> dict[str, str]:
    """The simple one-line assignments of an ebuild, expanded in order. Nothing is run."""
    found = {"PN": pn, "PV": pv, "P": f"{pn}-{pv}"}
    for name, dq, sq, bare in re.findall(
            r"""^[ \t]*([A-Za-z_]\w*)=(?:"([^"\n]*)"|'([^'\n]*)'|([^\s"'#;()]+))[ \t]*(?:#.*)?$""", text, re.M):
        if name not in found:
            found[name] = expand(dq or bare, found) if not sq else sq
    return found


def expand(text: str, known: dict[str, str]) -> str:
    """${VAR}, $VAR, ${VAR/a/b} and ${VAR//a/b}; anything else is left as it is."""
    def one(m: re.Match[str]) -> str:
        name = m.group("braced") or m.group("plain")
        if name not in known:
            return m.group(0)
        value = known[name]
        if m.group("op"):
            old, new = m.group("old").replace("\\", ""), (m.group("new") or "").replace("\\", "")
            value = value.replace(old, new) if m.group("op") == "//" else value.replace(old, new, 1)
        return value

    return re.sub(r"\$(?:\{(?P<braced>[A-Za-z_]\w*)(?:(?P<op>//?)(?P<old>(?:\\.|[^/}])+)(?:/(?P<new>[^}]*))?)?\}"
                  r"|(?P<plain>[A-Za-z_]\w*))", one, text)


def assigned(text: str, names: str) -> list[str]:
    """The values given to any of the named variables, quoted over several lines or not."""
    code = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
    return [a or b for a, b in re.findall(rf"""\b(?:{names})\+?=(?:"([^"]*)"|([^\s"'();]+))""", code)]


def repo_urls(value: str) -> list[str]:
    """Repository addresses in the value of SRC_URI or EGIT_REPO_URI: a forge's archive or release
    download names its repository."""
    out = []
    for word in value.split():
        m = FORGE_URL.match(word)
        if m and re.match(r"(?:\.git)?(?:/(?:-/)?(?:archive|releases)/|/?$)", word[m.end():]):
            out.append(f"https://{m.group(1)}/{m.group(2)}/{m.group(3)}.git")
    return out


def url_key(url: str) -> str:
    return re.sub(r"(\.git)?/*$", "", re.sub(r"^https?://", "", url)).lower()


def upstreams(directory: Path, pn: str, read_from: list[dict[str, Any]]) -> tuple[list[tuple[str, str]], list[str]]:
    """((url, where it came from) for each distinct repository, notes)."""
    strong: list[tuple[str, str]] = []
    weak: list[tuple[str, str]] = []
    notes: list[str] = []
    for e in read_from:
        text = read(directory / e["file"])
        known = variables(text, pn, e["version"])
        for value in assigned(text, "EGIT_REPO_URI"):
            for word in expand(value, known).split():
                if "$" in word:
                    notes.append(f"{e['file']}: EGIT_REPO_URI {clean(word)} holds a variable the script cannot expand")
                elif word.startswith(ALLOWED):
                    strong.append((word, f"{e['file']} EGIT_REPO_URI"))
                else:
                    notes.append(f"{e['file']}: EGIT_REPO_URI {clean(no_userinfo(word))} is not an address the script reads")
        for value in assigned(text, "SRC_URI"):
            strong += [(u, f"{e['file']} SRC_URI") for u in repo_urls(expand(value, known)) if "$" not in u]
        for value in assigned(text, "HOMEPAGE"):
            for m in FORGE_URL.finditer(expand(value, known) + " "):
                weak.append((f"https://{m.group(1)}/{m.group(2)}/{m.group(3)}.git", f"{e['file']} HOMEPAGE"))
    meta = directory / "metadata.xml"
    if meta.is_file():
        text = read(meta)
        try:
            # An entity declaration has no place in metadata.xml, and expanding one is a risk.
            tree = None if "<!ENTITY" in text else ET.fromstring(text)
        except ET.ParseError:
            tree = None
        if tree is None:
            notes.append("metadata.xml could not be parsed: its remote-id lines were not read")
        else:
            for node in tree.iter("remote-id"):
                kind, value = node.get("type", ""), (node.text or "").strip()
                if kind in FORGES and re.fullmatch(r"~?[\w.-]+(/[\w.-]+)+", value):
                    strong.append((FORGES[kind].format(value), "metadata.xml remote-id"))
                elif value:
                    notes.append(f"metadata.xml remote-id {clean(kind)} {clean(value)}: not a git repository the script reads")
    found: dict[str, tuple[str, str]] = {}
    for url, where in strong or weak:
        found.setdefault(url_key(url), (url, where))
    if len(found) > 1:
        # A download list can also name repositories of bundled or vendored parts. One that
        # metadata.xml names, or failing that one named like the package, is the package's own.
        ids = {url_key(u) for u, w in strong if w.startswith("metadata.xml")}
        names = {pn.lower(), pn.lower().removesuffix("-bin")} | {
            variables(read(directory / e["file"]), pn, e["version"]).get("MY_PN", pn).lower() for e in read_from}
        by_id, by_name = [k for k in found if k in ids], [k for k in found if k.rsplit("/", 1)[-1] in names]
        # Two repositories of the package's name are a fork and its parent: that is not guessed.
        for pick in ([] if len(by_name) > 1 else [by_id, by_name]):
            if len(pick) == 1:
                others = ", ".join(clean(no_userinfo(u)) for k, (u, _) in found.items() if k != pick[0])
                notes.append(f"also named, and not read for tags: {others}")
                return [found[pick[0]]], list(dict.fromkeys(notes))
    return list(found.values()), list(dict.fromkeys(notes))


def tag_prefix(directory: Path, pn: str, release: dict[str, Any], url: str) -> str:
    """What SRC_URI writes before the version in a tag of this repository, when it is more than the
    usual v: a repository with several series of tags is read by the one the ebuild downloads."""
    text = read(directory / release["file"])
    known = variables(text, pn, release["version"])
    del known["PV"], known["P"]
    for value in assigned(text, "SRC_URI"):
        for word in expand(value, known).split():
            if url_key(url) not in [url_key(u) for u in repo_urls(word)]:
                continue
            m = re.search(r"/(?:archive(?:/refs/tags)?|releases/download)/([^/$]*)\$(?:\{PV\}|PV\b)", word)
            if m and m.group(1).lower() not in ("", "v", f"{pn}-".lower(), f"{pn}-v".lower()):
                return m.group(1)
    return ""


def manifest(directory: Path, pn: str, builds: list[dict[str, Any]]) -> dict[str, Any]:
    """Tie each DIST entry to a version by its name. `unused` is only what is named after the package
    with a version no ebuild has and none mentions; a vendored file is named after something else."""
    path = directory / "Manifest"
    dist = [ln.split()[1] for ln in read(path).splitlines() if ln.startswith("DIST ") and len(ln.split()) > 1]
    texts = {e["file"]: read(directory / e["file"]) for e in builds}
    names = {pn}
    for e in builds:
        my = variables(texts[e["file"]], pn, e["version"]).get("MY_PN")
        if my and "$" not in my:
            names.add(my)
    versions = [e["version"] for e in builds if not e["live"]]
    used: dict[str, list[str]] = {}
    unused: list[dict[str, str]] = []
    untied: list[str] = []
    for entry in dist:
        hit = [v for v in dict.fromkeys(versions)
               if re.search(rf"(?<![\d.]){re.escape(v)}(?![\d]|\.\d|_(?:alpha|beta|pre|rc|p))", entry)]
        if hit:
            used.setdefault(max(hit, key=len), []).append(entry)
            continue
        m = None
        for name in names:
            m = m or re.match(rf"{re.escape(name)}[-_]v?({PV})(?![\d])", entry)
        if m and not any(m.group(1) in t for t in texts.values()):
            unused.append({"file": entry, "version": m.group(1)})
        else:
            untied.append(entry)
    return {"present": path.is_file(), "versions": used, "unused": unused, "untied": untied,
            "without_entry": [v for v in dict.fromkeys(versions) if v not in used]}


def stated(root: Path, atom: str, version: str) -> list[dict[str, Any]]:
    """Every tracked line outside the package directory with this version in it, not as part of a
    longer number."""
    out = git(root, "grep", "-n", "-I", "-z", "--no-color", "--full-name", "-F", "-e", version, "--",
              ".", f":(exclude){atom}", ":(exclude,glob)*/*/Manifest")
    whole = re.compile(rf"(?<!\d)(?<!\d\.){re.escape(version)}(?!\d|\.\d|_(?:alpha|beta|pre|rc|p)\d*)")
    pn = atom.split("/")[1]
    found = []
    for line in (out or "").split("\n"):
        parts = line.split("\0", 2)
        if len(parts) == 3 and whole.search(parts[2]):
            path, number, text = parts
            found.append({"file": clean(path), "line": int(number), "text": clean(text, 160),
                          "names_package": bool(re.search(rf"(?<![\w-]){re.escape(pn)}(?![A-Za-z_]|-[A-Za-z])",
                                                          f"{path} {text}"))})
    return found


def build(root: Path, atom: str, upstream: str | None = None, ls: LsRemote = ls_remote) -> dict[str, Any]:
    directory = root / atom
    pn = atom.split("/")[1]
    builds = ebuilds(directory, pn)
    releases = [e for e in builds if not e["live"]]
    live = [e for e in builds if e["live"]]
    current = releases[-1]["version"] if releases else None

    if upstream:
        found, notes = [(upstream, "--upstream")], []
    else:
        found, notes = upstreams(directory, pn, releases[-1:] + live)

    verdict, reason = "UNKNOWN", ""
    source: dict[str, str] | None = None
    newest: dict[str, str] | None = None
    newer_pre: dict[str, str] | None = None
    tags_read = unread = 0
    matched = False
    if not found:
        reason = "no upstream git repository found in the ebuilds or metadata.xml; pass --upstream"
    elif len(found) > 1:
        reason = "the package points at more than one repository; say which with --upstream: " + ", ".join(
            f"{clean(no_userinfo(u))} ({w})" for u, w in found)
    else:
        url, where = found[0]
        source = {"url": clean(no_userinfo(url)), "from": where}
        if url.startswith(ALLOWED):
            names, why = ls(url)
        else:
            names, why = None, "not an https, http, git or file address"
        if names is None:
            reason = f"the upstream could not be read: {why}"
        else:
            tags_read = len(names)
            my = [variables(read(directory / e["file"]), pn, e["version"]).get("MY_PN", pn) for e in builds]
            versions = []
            prefix = tag_prefix(directory, pn, releases[-1], url) if releases else ""
            if prefix and any(n.startswith(prefix) for n in names):
                notes.append(f"only tags starting with {clean(prefix)} are read, as SRC_URI downloads them")
            else:
                prefix = ""
            for name in names:
                if prefix:
                    rest = name.removeprefix(prefix) if name.startswith(prefix) else ""
                    v = rest if TAG_VERSION.fullmatch(rest) else None
                else:
                    v = tag_version(name, [pn, *my])
                if v is None:
                    unread += 1
                else:
                    versions.append((version_key(v), v, name))
            have = version_key(current) if current else None
            matched = any(k == have for k, _, _ in versions)
            finals = [t for t in versions if not is_pre(t[0]) or (have is not None and is_pre(have))]
            if finals:
                key, v, name = max(finals)
                newest = {"tag": clean(name), "version": clean(v)}
            pres = [t for t in versions if t not in finals and (have is None or t[0] > have)
                    and (not finals or t[0] > max(finals)[0])]
            if pres:
                newer_pre = {"tag": clean(max(pres)[2]), "version": clean(max(pres)[1])}
            if current is None:
                reason = ("a live ebuild only: there is no release version to compare" if live
                          else "no ebuild to compare")
            elif newest is None:
                reason = f"no release tag the script can read as a version ({tags_read} tags)"
            elif max(finals)[0] > have:
                verdict = "NEWER"
                if not matched:
                    notes.append(f"no tag states the current version {current}: check that the tags follow "
                                 "the same scheme before believing the newest one")
            elif max(finals)[0] == have:
                verdict = "CURRENT"
            else:
                reason = (f"the newest release tag {newest['tag']} is below the current version {current}: "
                          "this repository's tags do not show where the ebuild came from")

    head = (git(root, "rev-parse", "--short", "HEAD") or "").strip()
    branch = (git(root, "symbolic-ref", "-q", "--short", "HEAD") or "").strip()
    if (git(root, "status", "--porcelain", "--", atom) or "").strip():
        notes.append(f"{atom} has uncommitted changes, and they are what was read")
    default = (git(root, "symbolic-ref", "-q", "--short", "refs/remotes/origin/HEAD") or "").strip()
    behind = (git(root, "rev-list", "--count", f"HEAD..refs/remotes/{default}") or "0").strip() if default else "0"
    if behind != "0":
        notes.append(f"the checkout is {behind} commits behind {clean(default)}: fetch and update it, then run again")

    return {
        "verdict": verdict, "reason": reason, "package": atom, "head": head, "branch": clean(branch),
        "ebuilds": builds, "current": current,
        "manifest": manifest(directory, pn, builds),
        "upstream": source, "newest": newest, "newer_prerelease": newer_pre, "tags": tags_read,
        "tags_not_versions": unread, "stated": stated(root, atom, current) if current else [], "notes": notes,
    }


def render(r: dict[str, Any]) -> str:
    if r["verdict"] == "NEWER":
        first = f"NEWER  {r['package']}: {r['current']} here, {r['newest']['version']} upstream"
    elif r["verdict"] == "CURRENT":
        first = f"CURRENT  {r['package']}: {r['current']} is the newest release tag upstream"
    else:
        first = f"UNKNOWN  {r['package']}: {r['reason']}"
    out = [first, f"READ  {r['head'] or 'no commit'} on {r['branch'] or 'a detached HEAD'}",
           f"EBUILDS  current: {r['current'] or 'no release ebuild'}"]
    out += [f"  {e['file']}{'  (live)' if e['live'] else ''}" for e in r["ebuilds"]] or ["  none"]
    m = r["manifest"]
    if not m["present"]:
        out.append("MANIFEST  none")
    else:
        out.append(f"MANIFEST  entries for: {', '.join(m['versions']) or 'no ebuild version'}")
        out += [f"  {v}: {', '.join(clean(f) for f in files)}" for v, files in m["versions"].items()]
        out += [f"  UNUSED {clean(u['file'])} (version {u['version']}: no ebuild has it)" for u in m["unused"]]
        if m["untied"]:
            shown = ", ".join(clean(f) for f in m["untied"][:8])
            out.append(f"  {len(m['untied'])} entries name no ebuild version, so whether they are used is not "
                       f"known: {shown}{', ...' if len(m['untied']) > 8 else ''}")
    if m["without_entry"]:
        out.append(f"  no entry names: {', '.join(m['without_entry'])}")
    u = r["upstream"]
    out.append(f"UPSTREAM  {u['url']}  (from {u['from']})" if u else "UPSTREAM  none read")
    if u and r["newest"]:
        out.append(f"  newest release tag: {r['newest']['tag']}  ({r['tags']} tags, "
                   f"{r['tags_not_versions']} not read as versions)")
    if r["newer_prerelease"]:
        out.append(f"  newer pre-release tag, not counted: {r['newer_prerelease']['tag']}")
    if r["current"]:
        files = list(dict.fromkeys(s["file"] for s in sorted(r["stated"], key=lambda s: not s["names_package"])))
        out.append(f"STATED  {r['current']} in {len(files)} tracked files outside {r['package']}")
        for path in files:
            hits = sorted((s for s in r["stated"] if s["file"] == path), key=lambda s: not s["names_package"])
            out += [f"  {path}:{s['line']}{'  [names the package]' if s['names_package'] else ''}  | {s['text']}"
                    for s in hits[:5]]
            if len(hits) > 5:
                out.append(f"  {path}: {len(hits) - 5} more lines")
    out += [f"NOTE  {n}" for n in r["notes"]]
    return "\n".join(out)


def main(argv: list[str] | None = None, ls: LsRemote = ls_remote) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json, upstream, args = False, None, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--json":
            as_json = True
        elif a == "--upstream" and i + 1 < len(argv):
            upstream = argv[i + 1]
            i += 1
        elif a.startswith("-"):
            print(__doc__, file=sys.stderr)
            return USAGE
        else:
            args.append(a)
        i += 1
    if not 1 <= len(args) <= 2 or not ATOM.fullmatch(args[0]):
        print(__doc__, file=sys.stderr)
        return USAGE
    atom = args[0]
    root = Path(args[1] if len(args) > 1 else ".")
    top = git(root, "rev-parse", "--show-toplevel") if root.is_dir() else None
    if top is None:
        print(f"ERROR  {clean(str(root))} is not inside a git checkout", file=sys.stderr)
        return NOT_FOUND
    root = Path(top.strip())
    if not (root / atom).is_dir():
        print(f"ERROR  no package directory {atom} in this checkout", file=sys.stderr)
        return NOT_FOUND
    result = build(root, atom, upstream, ls)
    print(json.dumps(result, indent=2) if as_json else render(result))
    return EXIT[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
