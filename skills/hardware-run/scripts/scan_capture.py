#!/usr/bin/env python3
"""Look for identifying details in device captures before they are committed.

A capture taken from a real device (a config dump, a debug log, a recorded message) is the one file
in a hardware run that the author did not write, and it goes into a repository's history for good.
The repo's own tool scrubs it on the way out, but that scrub is a list of the keys someone has seen
so far, and new firmware brings new ones. So this is a second, independent look, by shape instead
of by key list, run on the capture as it would be committed.

It does not rewrite anything. A finding means the repo's scrubber missed something: fix the
scrubber, add a test with a made-up value of the same shape, and take or scrub the capture again.
A capture edited by hand is clean once, and the next dump leaks the same field.

Checks (JSON is walked key by key and value by value, with strings that hold JSON opened up;
anything else is read line by line. Text is also read with %40 and &#64; decoded, and the names of
the files are checked too, since they are committed with the content):

  must fix
    email        an address anywhere in a value, also mid-string
    ip           an IPv4 or IPv6 address that is not loopback or a documentation range
    mac          a hardware address (aa:bb:cc:dd:ee:ff, aa-bb-..., aabbccddeeff, aabb.ccdd.eeff)
    uuid         a UUID that is not all zeros
    secret-key   a JSON key that names a credential (password, token, secret, ...) with a value
    credential   a credential inside a text: `Authorization: Bearer ...`, `password=...`,
                 <token>...</token>, user:password@ in a URL, a JWT, a private key
    deny         a term from --deny FILE (one per line): the names no pattern can know
    not-json     a file that looks like JSON and could not be read as it. It was read as text,
                 which finds less: take the capture again

  look at       (reported; they fail only with --strict)
    id-key       a JSON key that names an identity (serial, account, uuid, session, location, ...)
                 with a value. One line per key name, with how many times it occurs
    opaque       a long single token of mixed letters and digits, or 32 hex digits anywhere: often
                 a hash or a device id

A value that is empty, null or already masked (<redacted>, ***, xxxx) is skipped. The output is
where and which rule, never the value, unless --show is given: tool output ends up in logs and
transcripts too. A key or a file name that is itself a finding is shown as <key 3> or <file 2>.

Usage: scan_capture.py PATH [PATH ...] [--deny FILE] [--strict] [--show] [--json]
Exit status: 0 nothing to fix, 1 findings, 2 usage or setup error.
"""
from __future__ import annotations

import argparse
import html
import ipaddress
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, unquote_plus

EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
PLACEHOLDER_DOMAIN = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|invalid)$", re.I)
IPV4 = re.compile(r"(?<![0-9A-Za-z.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Za-z]|\.[0-9])")
COLONS = re.compile(r"(?<![0-9A-Za-z_])[0-9A-Za-z_]*(?::[0-9A-Za-z_]*){2,}")  # where an IPv6 address can be
# Six pairs, or eight (EUI-64). Longer runs are fingerprints.
MAC_PAIRS = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2})+(?![0-9A-Fa-f])")
MAC_BARE = re.compile(r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{12}(?![0-9A-Za-z])|[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}(?!\.?[0-9A-Za-z]))")
DOC_MAC = "00005e0053"  # RFC 7042 documentation range
UUID = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}(?![0-9A-Fa-f])")
HEX_ID = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{32}(?![0-9A-Za-z])")  # a UUID without hyphens, or a hash
OPAQUE = re.compile(r"^(?:[0-9A-Fa-f]{16,}|[A-Za-z0-9_-]{24,}|[A-Za-z0-9+/]{22,}={1,2})$")
# Between angle brackets only a label counts as a mask: <redacted>, <hub-id>, <ip 2>.
MASKED = re.compile(r"^(?:|<(?:[A-Za-z][A-Za-z :_-]{0,30}\d{0,3})?>|\*+|x{3,}|redacted|removed|null|none|n/a)$", re.I)
DOC_NETS = [
    ipaddress.ip_network(n)
    for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32", "3fff::/20")
]
# Matched against the key in lower case without separators: x-api-key is xapikey.
SECRET_KEY = re.compile(
    r"(?<!com)(?<!by)pass(?:word|wd|phrase|code)?s?\d*(?:hash)?$|secret|token|auth(?:orization)?$|cookie|credential|psk$|pwd|jwt|^bearer|"
    r"(?:api|access|private|client|shared|signing|encryption|security|network|master|wep|wpa|wifi)key"
)
# A pin of a chip is a small number; a PIN has four digits or more.
PIN = re.compile(r"(?:^|[-_. ])pin(?:[-_ ]?[Cc]ode)?$|[a-z]Pin(?:Code)?$|^PIN$")
ID_KEY = re.compile(
    r"e_?mail|user(?:_?name|_?id)?$|account|uuid|guid|serial|mac(?:_?addr(?:ess)?)?$|ssid|session|"
    r"(?:hub|remote|client|household|home|owner)_?id$|lat(?:itude)?$|lon(?:g|gitude)?$|"
    r"zip|postal|address|location|time_?zone|^tz|host(?:_?name)?$|^ip$",
    re.I,
)
# Keys whose values look like addresses but are versions, unless another word says address.
VERSION_WORD = re.compile(r"^(?:[a-z]*(?:version|versions|firmware)|ver|fw|sw|hw|build|release)$")
ADDRESS_WORD = re.compile(r"^(?:ip|ipv4|addr|address|host|server|url|uri|gateway|wan|lan|dns)$")
HASH_WORD = re.compile(r"^(?:commit|sha\d*|rev|revision|hash|checksum|etag|crc\d*|digest)$")
VERSION = re.compile(r"[vV]?\d+(?:\.\d+){3}(?:[-+_ ][\w.()+ -]*)?")

SCHEME = re.compile(r"\b(?:Bearer|Basic|Digest)\s+([A-Za-z0-9._~+/=-]{8,})", re.I)
JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY")
USERINFO = re.compile(r"://[^/\s:@]{0,200}:([^/\s@]{1,200})@")
# The value is only looked at, so that the next name can stand in it: https://host/?token=...
NAMED = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9_.-]{0,60})[\"']?\s{0,8}[=:]\s{0,8}[\"']?(?=([^\s\"'&;,<>]{1,200}|<[^<>]{0,40}>))")
ELEMENT = re.compile(r"<([A-Za-z][\w:.-]{0,60})(?:\s[^<>]{0,300})?>([^<>]+)<")
NAME_VALUE = re.compile(r"\b(?:name|key|id)\s?=\s?[\"']([^\"'<>]{1,60})[\"'][^<>]{0,200}?\b(?:value|content)\s?=\s?[\"']([^\"'<>]+)", re.I)
# What a log says about a credential, which is not one ("token: expired"), and the schemes, whose
# token SCHEME reads.
STATUS = set("""ok true false yes no none null unset set required missing invalid valid expired failed failure success
    enabled disabled unknown error denied accepted rejected refused incorrect wrong empty bearer basic digest""".split())
MUST_FIX = ("email", "ip", "mac", "uuid", "secret-key", "credential", "deny", "not-json")
LOOK_AT = ("id-key", "opaque")
PER_RULE = 20  # lines printed per file and rule before the rest are counted


def key_words(key: str) -> list[str]:
    """hubIpAddress, hub_ip_address and hub-ip-address are the same words."""
    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).lower().replace("_", " ").replace("-", " ").replace(".", " ").split()


def names_a_secret(key: str, value: str = "") -> bool:
    return bool(SECRET_KEY.search(re.sub(r"[-_.\s]", "", key.lower())) or (PIN.search(key) and len(value.strip()) >= 4))


def is_a_version(words: list[str]) -> bool:
    return any(VERSION_WORD.match(w) for w in words) and not any(ADDRESS_WORD.match(w) for w in words)


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def forms(text: str) -> list[str]:
    """The text as it stands, and as it reads once URL and HTML escapes are taken off."""
    found = [text]
    for _ in range(2):  # an escaped URL inside an escaped URL
        for decode in (unquote, unquote_plus, html.unescape):
            for known in list(found):
                plain = decode(known)
                if plain not in found:
                    found.append(plain)
    return found


def ip_is_fine(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if ip.is_loopback or ip.is_unspecified:
        return True
    return any(ip.version == n.version and ip in n for n in DOC_NETS)


def addresses(text: str, *, version: bool) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for m in [] if version else IPV4.finditer(text):
        octets = [int(o) for o in m.group(0).split(".")]  # with leading zeros it is an address too
        if max(octets) <= 255:
            found.append(ipaddress.IPv4Address(bytes(octets)))
    for m in COLONS.finditer(text):
        # "addr:2606:4700::1111": what is not hex at either end is a label, not a part of it.
        groups = m.group(0).split(":")
        while groups and not re.fullmatch(r"[0-9A-Fa-f]{0,4}", groups[0]):
            groups = groups[1:]
        while groups and not re.fullmatch(r"[0-9A-Fa-f]{0,4}", groups[-1]):
            groups = groups[:-1]
        if len(groups) > 1 and groups[0] == "" and groups[1] != "":
            groups = groups[1:]
        if len(groups) > 1 and groups[-1] == "" and groups[-2] != "":
            groups = groups[:-1]
        # "12:30:00" never parses; "::" and "1::" do, and are not worth a finding on their own.
        if len("".join(groups)) >= 4 and len(groups) <= 9:
            try:
                found.append(ipaddress.IPv6Address(":".join(groups)))
            except ValueError:
                pass
    return found


def is_value(text: str) -> bool:
    """Not empty, masked, or a word about the credential."""
    text = text.strip().rstrip(".)]}")
    return not MASKED.match(text) and text.lower() not in STATUS


def has_credential(text: str) -> bool:
    if JWT.search(text) or PRIVATE_KEY.search(text):
        return True
    # "Basic information" is prose: a token has a digit in it, or is long.
    if any(re.search(r"\d", t) or len(t) >= 24 for t in SCHEME.findall(text)):
        return True
    if any(is_value(v) for v in USERINFO.findall(text)):
        return True
    return any(names_a_secret(name, value) and is_value(value)
               for pattern in (NAMED, ELEMENT, NAME_VALUE) for name, value in pattern.findall(text))


def rules_in(text: str, deny: list[str], key: str = "") -> list[str]:
    """The must-fix rules this piece of text trips, in any of its forms. `key` is the JSON key it
    is the value of: under a version key four numbers with dots is no address, and a build hash no MAC."""
    words = key_words(key)
    version = is_a_version(words)
    build = version or any(HASH_WORD.match(w) for w in words)
    version = version and bool(VERSION.fullmatch(text.strip()))
    hits: dict[str, None] = {}
    for form in forms(text):
        hits.update(dict.fromkeys(_rules_in(form, deny, version, build)))
    order = [*MUST_FIX[:-2], *(f"deny #{n}" for n in range(1, len(deny) + 1))]
    return sorted(hits, key=order.index)


def _rules_in(text: str, deny: list[str], version: bool, build: bool) -> list[str]:
    hits: list[str] = []
    if "@" in text and any(not PLACEHOLDER_DOMAIN.search(m.group(1)) for m in EMAIL.finditer(text)):
        hits.append("email")
    if any(set(m.group(0)) - set("0-") for m in UUID.finditer(text)):
        hits.append("uuid")
    rest = UUID.sub(" ", text)  # its last group has the shape of a hardware address
    macs = [m.group(0) for m in MAC_PAIRS.finditer(rest) if m.group(0).count(m.group(1)) in (5, 6, 7)]
    if not build:  # twelve digits are a number, and twelve letters a word
        macs += [m.group(0) for m in MAC_BARE.finditer(rest) if re.search(r"\d", m.group(0)) and re.search(r"[A-Fa-f]", m.group(0))]
    if any(not re.sub(r"[-:.]", "", m).lower().startswith(DOC_MAC) for m in macs):
        hits.append("mac")
    # Hex pairs with colons also parse as an IPv6 address, or as part of one.
    if any(not ip_is_fine(ip) for ip in addresses(MAC_PAIRS.sub(" ", rest), version=version)):
        hits.append("ip")
    if has_credential(text):
        hits.append("credential")
    if deny:
        low = fold(text)
        hits += [f"deny #{n}" for n, term in enumerate(deny, 1) if term in low]
    return hits


class Pairs(list):
    """A JSON object with every key it was written with: a dict keeps only the last of two."""


def read_json(text: str) -> object:
    """ValueError when it is not JSON."""
    try:
        return json.loads(text, object_pairs_hook=Pairs)
    except RecursionError as e:
        raise ValueError("nested too deep") from e


# {"token": {"value": "..."}}: the keys that hold the credential their parent names.
HOLDS = {"value", "val", "data", "content", "text", "raw", "plain", "current", "access", "refresh", "hash", "encrypted"}


class Scan:
    def __init__(self, deny: list[str], show: bool = False) -> None:
        self.deny, self.show = deny, show
        self.findings: list[tuple[str, str, str]] = []  # (where, rule, value)
        self.keys: dict[tuple[str, str], list[str]] = {}  # (file, key) -> places, for id-key

    def add(self, where: str, rule: str, value: str) -> None:
        self.findings.append((where, rule, value))

    def object(self, file: str, path: str, pairs: Pairs, secret: bool) -> None:
        # {"name": "password", "value": "..."}: the name of a value can be a value itself.
        named = any(k.lower() in ("name", "key", "id", "field", "param") and isinstance(v, str) and names_a_secret(v)
                    for k, v in pairs)
        for n, (k, v) in enumerate(pairs, 1):
            hits = rules_in(k, self.deny)
            shown = k if self.show or not (hits or is_opaque(k)) else f"<key {n}>"
            where = f"{path}.{shown}" if path else shown
            for rule in hits:
                self.add(f"{file}:{where}", rule, k)
            self.value(file, where, k, v, shown=shown, secret=(secret or named) and k.lower() in HOLDS)

    def value(self, file: str, path: str, key: str, value: object, *, shown: str = "", secret: bool = False) -> None:
        """`secret`: this is the value of something a key above, or beside, named as a credential."""
        if isinstance(value, Pairs):
            self.object(file, path, value, secret or names_a_secret(key))
            return
        if isinstance(value, list):
            for i, v in enumerate(value):
                self.value(file, f"{path}[{i}]", key, v, shown=shown, secret=secret)
            return
        if value is None or isinstance(value, bool):
            return
        text = str(value)
        where = f"{file}:{path}"
        if MASKED.match(text.strip()):
            for rule in rules_in(text, self.deny):  # <front room> is a label, and a name
                self.add(where, rule, text)
            return
        if isinstance(value, str) and text.lstrip("\ufeff \t\r\n")[:1] in ("{", "["):
            try:
                inner = read_json(text.lstrip("\ufeff"))
            except ValueError:
                inner = None
            if isinstance(inner, list):
                self.value(file, f"{path}<json>", key, inner, shown=shown, secret=secret)
                return
        secret = secret or names_a_secret(key, text)
        for rule in rules_in(text, self.deny, key):
            if rule != "credential" or not secret:  # said once
                self.add(where, rule, text)
        if secret:
            self.add(where, "secret-key", text)
        elif ID_KEY.search(key):
            self.keys.setdefault((file, shown or key), []).append(path)
        elif isinstance(value, str) and (is_opaque(text) or HEX_ID.search(text)):
            self.add(where, "opaque", text)

    def file(self, path: Path, label: str) -> None:
        data = path.read_bytes()
        if b"\0" in data:
            self.add(label, "binary: not scanned, look at it yourself", "")
            return
        text = data.decode("utf-8-sig", "replace")
        try:
            self.value(label, "", "", read_json(text))
            return
        except ValueError:
            pass
        except RecursionError:
            self.add(label, "not-json", "")
            return
        # A log, a message per line, or a mix: what is JSON is walked, the rest is read as text.
        lines = [(n, line) for n, line in enumerate(text.splitlines(), 1) if line.strip()]
        parsed = 0
        for n, line in lines:
            doc = None
            if line.lstrip()[0] in "{[":
                try:
                    doc = read_json(line)
                except ValueError:
                    pass
            if isinstance(doc, list):
                parsed += 1
                try:
                    self.value(label, f"[line {n}]", "", doc)
                except RecursionError:
                    self.add(f"{label}:{n}", "not-json", "")
                continue
            for rule in rules_in(line, self.deny):
                self.add(f"{label}:{n}", rule, line.strip())
            if HEX_ID.search(line):
                self.add(f"{label}:{n}", "opaque", line.strip())
        looks_like_json = path.suffix.lower() in (".json", ".jsonl", ".ndjson") or text.lstrip()[:1] == "{"
        if looks_like_json and parsed * 2 < len(lines):
            self.add(label, "not-json", "")


def is_opaque(text: str) -> bool:
    return bool(OPAQUE.match(text)) and len(re.findall(r"\d", text)) >= 3 and bool(re.search(r"[A-Za-z]", text))


def read_deny(path: str | None) -> list[str]:
    if not path:
        return []
    try:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    except OSError as e:
        raise SystemExit(f"error: --deny: cannot read {path}: {e.strerror}") from e
    except UnicodeDecodeError as e:
        raise SystemExit(f"error: --deny: {path} is not UTF-8 text: save it as UTF-8") from e
    terms = [fold(x.strip()) for x in lines if x.strip() and not x.strip().startswith("#")]
    if not terms:
        raise SystemExit(f"error: --deny: {path} has no terms in it")
    return terms


def committed_name(file: Path, given: Path) -> str:
    """The part of the path that goes into the repository with the file, as far as it can be told:
    a path given from here is taken whole, and of one from elsewhere only what is under it."""
    if not given.is_absolute():
        return file.as_posix()
    for base in (Path.cwd(), given):
        if file != base and file.is_relative_to(base):
            return file.relative_to(base).as_posix()
    return file.name


def expand(paths: list[str]) -> list[tuple[Path, str]]:
    """(file, its name as it is committed)."""
    out: list[tuple[Path, str]] = []
    for given in paths:
        p = Path(given)
        if p.is_dir():
            out += [(f, committed_name(f, p)) for f in sorted(p.rglob("*")) if f.is_file()]
        elif p.is_file():
            out.append((p, committed_name(p, p)))
        else:
            raise SystemExit(f"error: {given}: no such file or directory")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+", help="capture files, or directories of them")
    ap.add_argument("--deny", metavar="FILE", help="terms that must not appear, one per line (keep this file out of git)")
    ap.add_argument("--strict", action="store_true", help='fail on the "look at" findings too')
    ap.add_argument("--show", action="store_true", help="print the matched values (they will be in your terminal and logs)")
    ap.add_argument("--json", action="store_true", help="print findings as JSON")
    try:
        args = ap.parse_args(argv)
        scan = Scan(read_deny(args.deny), args.show)
        files = expand(args.paths)
    except SystemExit as e:
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
            return 2
        return int(e.code or 0)
    if not files:
        print("error: no files to scan", file=sys.stderr)
        return 2
    for n, (path, name) in enumerate(files, 1):
        hits = rules_in(name, scan.deny)
        label = path.as_posix() if args.show or not hits else f"<file {n}>"
        for rule in hits:
            scan.add(f"{label}: its name", rule, name)
        scan.file(path, label)

    must = [f for f in scan.findings if f[1].split()[0] in MUST_FIX or f[1].startswith("binary")]
    look = [f for f in scan.findings if f[1] in LOOK_AT]
    id_keys = [
        (f"{file}: key {key!r} has a value in {len(places)} place(s), first at {places[0]}", "id-key", "")
        for (file, key), places in sorted(scan.keys.items())
    ]
    if args.json:
        print(json.dumps({
            "files": len(files),
            "must_fix": [{"where": w, "rule": r, **({"value": v} if args.show else {})} for w, r, v in must],
            "look_at": [{"where": w, "rule": r, **({"value": v} if args.show else {})} for w, r, v in look + id_keys],
        }, indent=2))
    else:
        for title, group in (("must fix", must), ("look at", look + id_keys)):
            print(f"{title} ({len(group)}):")
            printed: Counter[tuple[str, str]] = Counter()
            for where, rule, value in group:
                bucket = (where.split(":")[0], rule)
                printed[bucket] += 1
                if printed[bucket] <= PER_RULE:
                    print(f"    {rule:<11} {where}" + (f"   {value[:80]}" if args.show and value else ""))
            for (file, rule), n in printed.items():
                if n > PER_RULE:
                    print(f"    {rule:<11} {file}: {n - PER_RULE} more")
        print(f"scanned {len(files)} file(s) with {len(scan.deny)} term(s) from --deny. Names (people, rooms, "
              "devices, networks) are found only with --deny.")
    return 1 if must or (args.strict and (look or id_keys)) else 0


if __name__ == "__main__":
    sys.exit(main())
