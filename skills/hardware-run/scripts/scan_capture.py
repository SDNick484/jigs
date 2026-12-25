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
    ip           an IPv4 or IPv6 address that is not loopback, IPv4 multicast, a netmask, or
                 a documentation range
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

Text is read a line at a time, so a value on the line after its name is not seen, and "token: word" is taken
for a sentence. A value that is
empty, null or already masked (<redacted>, ***, xxxx) is skipped. The output is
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
import os
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, unquote_plus

EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
PLACEHOLDER_DOMAIN = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|example|invalid)$", re.I)
IPV4 = re.compile(r"(?<![0-9A-Za-z.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Za-z]|\.[0-9])")
MAPPED = re.compile(r"(?<![0-9A-Za-z:])::ffff:(?=\d{1,3}(?:\.\d{1,3}){3})", re.I)
COLONS = re.compile(r"(?<![0-9A-Za-z])[0-9A-Za-z]*(?::[0-9A-Za-z]*){2,}")  # where an IPv6 address can be
# Six pairs, or eight (EUI-64). Longer runs are fingerprints.
MAC_PAIRS = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}([:-])[0-9A-Fa-f]{2}(?:\1[0-9A-Fa-f]{2})+(?![0-9A-Fa-f])")
MAC_BARE = re.compile(r"(?<![0-9A-Za-z])(?:[0-9A-Fa-f]{12}(?![0-9A-Za-z])|[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}\.[0-9A-Fa-f]{4}(?!\.?[0-9A-Za-z]))")
DOC_MAC = "00005e0053"  # RFC 7042 documentation range
UUID = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{8}-(?:[0-9A-Fa-f]{4}-){3}[0-9A-Fa-f]{12}(?![0-9A-Fa-f])")
HEX_ID = re.compile(r"(?<![0-9A-Za-z])[0-9A-Fa-f]{32}(?![0-9A-Za-z])")  # a UUID without hyphens, or a hash
OPAQUE = re.compile(r"^(?:[0-9A-Fa-f]{16,}|[A-Za-z0-9_-]{24,}|[A-Za-z0-9+/]{22,}={1,2})$")
# Between angle brackets only a label counts as a mask: <redacted>, <hub-id>, <ip 2>.
MASKED = re.compile(
    r"^(?:|<(?:[A-Za-z][A-Za-z :_-]{0,30}\d{0,3})?>|\*+|x{3,}|redacted|removed|null|none|n/a|\$\{\w+\}|\{\{\s?\w+\s?\}\}|%s|%\(\w+\)s|"
    r"[\[(](?:redacted|removed|hidden|masked|scrubbed|omitted|filtered|secret|not set|unset|empty|none)[\])])$", re.I)
DOC_NETS = [
    ipaddress.ip_network(n)
    for n in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32", "3fff::/20")
]
# Matched against the key in lower case without separators: x-api-key is xapikey.
SECRET_KEY = re.compile(
    r"pass(?:word|wd|phrase|code)s?(?:hash)?(?:\d.*)?$|(?<!com)(?<!by)pass(?:\d.*)?$|secret|token|auth(?:orization)?$|cookie|"
    r"credential|psk(?:\d.*)?$|pwd|jwt|"
    r"(?:api|access|private|client|shared|signing|encryption|security|network|master|wep|wpa|wifi|local|auth|ssh|pass|psk)"
    r"keys?(?:\d.*)?$|apikey|privatekey"
)
# token_type, password_length: about the credential, unless the value looks like one all the same.
ABOUT = re.compile(r"^(?:type|expir\w*|ttl|count|length|len|max|min|size|status|state|mode|enabled|required|slot|index|mgmt|at|timeout)$")
# The credentials are the values, whatever their keys: {"passwords": {"guest": "..."}}.
HOLDER = re.compile(r"^(?:passwords|passphrases|secrets|tokens|cookies?|credentials?|creds|psks)$")
ID_KEY = re.compile(
    r"e_?mail|user(?:_?name|_?id)?$|account|uuid|guid|serial|mac(?:_?addr(?:ess)?)?$|ssid|session|"
    r"(?:hub|remote|client|household|home|owner)_?id$|lat(?:itude)?$|lon(?:g|gitude)?$|"
    r"zip|postal|address|location|time_?zone|^tz|host(?:_?name)?$|^ip$",
    re.I,
)
# Keys whose values look like addresses but are versions, unless another word says address.
VERSION_WORD = re.compile(r"^(?:[a-z]*(?:version|versions|firmware)|ver|fw|sw|hw|build|release)$")
ADDRESS_WORD = re.compile(r"^(?:ip|ipv4|addr|address|host|server|url|uri|gateway|wan|lan|dns|mac|bssid)$")
HASH_WORD = re.compile(r"^(?:commit|sha\d*|rev|revision|hash|checksum|etag|crc\d*|digest)$")
VERSION = re.compile(r"[vV]?\d+(?:\.\d+){3}(?:[-+_ ][\w.()+ -]*)?")

SCHEME = re.compile(r"\b(?:Bearer|Basic|Digest)\s+([A-Za-z0-9._~+/=-]{8,})", re.I)
JWT = re.compile(r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}\.")
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]{0,30}PRIVATE KEY")
USERINFO = re.compile(r"://[^/\s:@]{0,200}:([^/\s@]{1,200})@")
# The value is only looked at, so that the next name can stand in it: https://host/?token=...
NAMED = re.compile(r"(?<![A-Za-z0-9])([A-Za-z][A-Za-z0-9_.-]{0,60})[\"'\]]?(\s{0,8}[=:]\s{0,8}[\"']?)"
                   r"(?=([^\s\"'&;,<>]{1,200}|<[^<>]{0,40}>))")
AUTH_HEADER = re.compile(r"\bauthorization[\"']?\s{0,8}[:=]\s{0,8}[\"']?(?:Bearer|Basic|Digest|Token)\s{1,8}([^\s\"']{1,200})", re.I)
TEXT = r"(?:\s{0,8}<!\[CDATA\[)?([^<>\]]+)"
ELEMENT = re.compile(r"<([A-Za-z][\w:.-]{0,60})(?:\s[^<>]{0,300})?>" + TEXT)
ATTRIBUTE = r"\b(?:name|key|id)\s?=\s?[\"']([^\"'<>]{1,60})[\"']"
VALUE = r"\b(?:value|content)\s?=\s?[\"']([^\"'<>]+)"
NAME_VALUE = re.compile(ATTRIBUTE + r"[^<>]{0,200}?" + VALUE, re.I)
VALUE_NAME = re.compile(VALUE + r"[\"'][^<>]{0,200}?" + ATTRIBUTE, re.I)
NAMED_ELEMENT = re.compile(ATTRIBUTE + r"[^<>]{0,200}>" + TEXT, re.I)
# What a log says about a credential, which is not one ("token: expired"), and the schemes, whose
# token SCHEME reads.
STATUS = set("""ok true false yes no none null unset set required missing invalid valid expired failed failure success
    enabled disabled unknown error denied accepted rejected refused incorrect wrong empty bearer basic digest
    pending pairing paired granted refreshed received changed updated saved stored sent loaded""".split())
# "auth: idle", "cookies: 3", "auth: 802.1x": a log line, where the word is not the name of a value.
WEAK = re.compile(r"(?:auth|authorization|cookies?|tokens?|pass)$", re.I)
PROSE = re.compile(r"[a-z]{1,12}|\d{1,5}|802\.1x", re.I)
MUST_FIX = ("email", "ip", "mac", "uuid", "secret-key", "credential", "deny", "not-json")
LOOK_AT = ("id-key", "opaque")
PER_RULE = 20  # lines printed per file and rule before the rest are counted


def key_words(key: str) -> list[str]:
    """hubIpAddress, hub_ip_address and hub-ip-address are the same words."""
    return re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", key).lower().replace("_", " ").replace("-", " ").replace(".", " ").split()


names_it = SECRET_KEY.search


def names_a_secret(key: str, value: str = "") -> bool:
    words, value = key_words(key), value.strip()
    if words[-1:] in (["pin"], ["pincode"]) or words[-2:] == ["pin", "code"]:
        if re.fullmatch(r"\d(?:[ -]?\d){3,}", value):  # the pin of a chip is 4, or GPIO4
            return True
    if words[-1:] == ["bearer"]:
        if re.search(r"\d", value) and len(value) >= 6:  # and not "lte"
            return True
    if key.lower() in ("pwd", "oldpwd") and value.startswith("/"):
        return False  # the folder a shell is in
    # token_type is about a token, and ap_mode_password is a password.
    about = max((i for i, w in enumerate(words) if ABOUT.match(w)), default=-1)
    after = names_it("".join(words[about + 1:])) or words[-1:] == ["pass"]
    if about >= 0 and (not after or words[-1] in ("tokens", "cookies") and value.isdigit()):  # max_tokens
        if not (len(value) >= 16 and re.search(r"\d", value) and re.search(r"[A-Za-z]", value)):
            return False
    return words[-1:] == ["pass"] or bool(names_it("".join(words)))


def is_a_version(words: list[str]) -> bool:
    if words and VERSION_WORD.match(words[-1]):  # server_version
        return True
    return any(VERSION_WORD.match(w) and w != "hw" for w in words) and not any(ADDRESS_WORD.match(w) for w in words)


def fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


ESCAPE = re.compile(r"\\(?:(u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2})|([\"'/\\nrt]))")


def unescape(text: str) -> str:
    """JSON in a log line, or in a string after some other text, still has its backslashes."""
    return ESCAPE.sub(lambda m: chr(int(m[1][1:], 16)) if m[1] else {"n": "\n", "r": "\r", "t": "\t"}.get(m[2], m[2]), text)


def forms(text: str) -> list[str]:
    """The text as it stands, and as it reads once URL, HTML, and JSON escapes are taken off."""
    found = [text]
    for _ in range(2):  # an escaped URL inside an escaped URL
        for decode in (unquote, unquote_plus, html.unescape, unescape):
            for known in list(found):
                plain = decode(known)
                if plain not in found:
                    found.append(plain)
    return found


def ip_is_fine(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    ip = getattr(ip, "ipv4_mapped", None) or ip  # ::ffff:7f00:1
    if ip.is_loopback or ip.is_unspecified or (ip.version == 4 and ip.is_multicast) or str(ip).startswith("255."):  # and netmasks
        return True
    return any(ip.version == n.version and ip in n for n in DOC_NETS)


def addresses(text: str, *, version: bool) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    found: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for m in [] if version else IPV4.finditer(text):
        octets = [int(o) for o in m.group(0).split(".")]  # with leading zeros it is an address too
        if max(octets) <= 255:
            found.append(ipaddress.IPv4Address(bytes(octets)))
    text = MAPPED.sub(" ", text)  # what follows it was read above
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
    text = text.strip()
    bare = text.rstrip(".)]}")
    return not MASKED.match(text) and not MASKED.match(bare) and bare.lower() not in STATUS


def has_credential(text: str) -> bool:
    if JWT.search(text) or PRIVATE_KEY.search(text):
        return True
    # "Basic information" is prose: a token has a digit in it, or is long, or stands in its header.
    if any(re.search(r"\d", t) or len(t) >= 24 for t in SCHEME.findall(text)):
        return True
    if any(is_value(v) for v in [*USERINFO.findall(text), *AUTH_HEADER.findall(text)]):
        return True
    for name, sep, value in NAMED.findall(text):
        said = sep.endswith(": ") and WEAK.fullmatch(name) and PROSE.fullmatch(value.rstrip(".)]}"))
        if not said and names_a_secret(name, value) and is_value(value):
            return True
    pairs = [m for pattern in (ELEMENT, NAME_VALUE, NAMED_ELEMENT) for m in pattern.findall(text)]
    pairs += [(name, value) for value, name in VALUE_NAME.findall(text)]
    return any(names_a_secret(name, value) and is_value(value) for name, value in pairs)


def rules_in(text: str, deny: list[str], key: str = "") -> list[str]:
    """The must-fix rules this piece of text trips, in any of its forms. `key` is the JSON key it
    is the value of: under a version key four numbers with dots is no address, and a build hash no MAC."""
    words = key_words(key)
    version = is_a_version(words)
    build = version or (any(HASH_WORD.match(w) for w in words) and not any(ADDRESS_WORD.match(w) for w in words))
    version = version and bool(VERSION.fullmatch(text.strip()))
    hits: dict[str, None] = {}
    for form in forms(text):
        hits.update(dict.fromkeys(_rules_in(form, deny, version, build)))
    order = [*MUST_FIX[:-2], *(f"deny #{n}" for n in range(1, len(deny) + 1))]
    return sorted(hits, key=order.index)


def is_mac_run(m: re.Match[str]) -> bool:
    """Six pairs, or eight. Seven is one with something after it, or only numbers, such as a time."""
    pairs = m[0].count(m[1]) + 1
    return pairs in (6, 8) or pairs == 7 and bool(re.search(r"[A-Fa-f]", m[0]))


def macs_in(text: str, build: bool) -> list[str]:
    found = []
    for m in MAC_PAIRS.finditer(text):
        a_time = not re.search(r"[A-Fa-f]", m[0]) and m[1] == "-" and re.search(r"(?:19|20)\d\d-$", text[max(0, m.start() - 5):m.start()])
        if is_mac_run(m) and not a_time:
            found.append(m[0])
    for m in [] if build else MAC_BARE.finditer(text):
        # Twelve digits are a number, twelve letters a word, and a build has a hash.
        before = re.search(r"([A-Za-z]+)\W{0,3}$", text[max(0, m.start() - 20):m.start()])
        if re.search(r"\d", m[0]) and re.search(r"[A-Fa-f]", m[0]) and not (before and HASH_WORD.match(before[1].lower())):
            found.append(m[0])
    plain = [re.sub(r"[-:.]", "", m).lower() for m in found]
    return [m for m in plain if not m.startswith(DOC_MAC) and set(m) not in ({"0"}, {"f"})]


def _rules_in(text: str, deny: list[str], version: bool, build: bool) -> list[str]:
    hits: list[str] = []
    if "@" in text and any(not PLACEHOLDER_DOMAIN.search(m.group(1)) for m in EMAIL.finditer(text)):
        hits.append("email")
    if any(set(m.group(0)) - set("0-") for m in UUID.finditer(text)):
        hits.append("uuid")
    rest = UUID.sub(" ", text)  # its last group has the shape of a hardware address
    if macs_in(rest, build):
        hits.append("mac")
    # A hardware address also parses as an IPv6 address, or as part of one. A shorter run (:80:80) stays.
    rest = MAC_PAIRS.sub(lambda m: " " if is_mac_run(m) or m[0].count(m[1]) > 7 else m[0], rest)
    if any(not ip_is_fine(ip) for ip in addresses(rest, version=version)):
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

    def object(self, file: str, path: str, pairs: Pairs, above: tuple[str, ...], held: bool) -> None:
        # {"name": "password", "value": "..."}: the name of a value can be a value itself.
        above += tuple(v for k, v in pairs if k.lower() in ("name", "key", "id", "field", "param") and isinstance(v, str))
        for n, (k, v) in enumerate(pairs, 1):
            hits = rules_in(k, self.deny)
            opaque = is_opaque(k) or bool(HEX_ID.search(k))
            hidden = hits or opaque or (held and re.search(r"\d", k))  # {"tokens": {"<the token>": ...}}
            shown = one_line(k) if self.show or not hidden else f"<key {n}>"
            where = f"{path}.{shown}" if path else shown
            for rule in hits:
                self.add(f"{file}:{where}", rule, k)
            if opaque and not hits:
                self.add(f"{file}:{where}", "opaque", k)
            self.value(file, where, k, v, shown=shown, above=above if k.lower() in HOLDS else (), held=held and not ABOUT.match(k.lower()))

    def value(self, file: str, path: str, key: str, value: object, *, shown: str = "", above: tuple[str, ...] = (),
              held: bool = False) -> None:
        """`above`: names for this value given a level up, or beside it, as in {"name": "pin", "value": 1}.
        `held`: it is in an object of credentials."""
        if isinstance(value, Pairs):
            words = key_words(key)
            self.object(file, path, value, (*above, key), held or bool(words and HOLDER.match(words[-1])))
            return
        if isinstance(value, list):
            for i, v in enumerate(value):
                self.value(file, f"{path}[{i}]", key, v, shown=shown, above=above, held=held)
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
                self.value(file, f"{path}<json>", key, inner, shown=shown, above=above, held=held)
                return
        secret = any(names_a_secret(name, text) for name in (*above, key))
        secret = secret or held and is_value(text) and (isinstance(value, str) or len(text) >= 4)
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
        try:
            data = path.read_bytes()
        except OSError as e:
            self.add(label, f"unreadable: not scanned ({type(e).__name__})", "")
            return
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
            self.add(label, "not-json", "")  # and read it as text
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
                    continue
                except RecursionError:
                    self.add(f"{label}:{n}", "not-json", "")
            for rule in rules_in(line, self.deny):
                self.add(f"{label}:{n}", rule, line.strip())
            if HEX_ID.search(line):
                self.add(f"{label}:{n}", "opaque", line.strip())
        looks_like_json = path.suffix.lower() in (".json", ".jsonl", ".ndjson") or text.lstrip()[:1] == "{"
        if looks_like_json and parsed * 2 < len(lines):
            self.add(label, "not-json", "")


def one_line(text: str) -> str:
    """A key or a file name can hold a line break, which must not read as a line of the report."""
    return "".join(c if c.isprintable() else "?" for c in text)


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
    if ".." in given.parts:
        file, given = Path(os.path.abspath(file)), Path(os.path.abspath(given))  # a link keeps its own name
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
            found = []
            for folder, _, names in os.walk(p, onerror=lambda e: found.append(Path(e.filename))):  # reading it says why
                found += [f for name in names if (f := Path(folder, name)).is_file() or not f.exists()]
            out += [(f, committed_name(f, p)) for f in sorted(found)]
        elif p.is_file():
            out.append((p, committed_name(p, p)))
        else:
            raise SystemExit(f"error: {given}: no such file or directory")
    return out


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")  # a key can hold half a character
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
        # The folders above it are not committed, and still not to be printed when they are a finding.
        opaque = bool(HEX_ID.search(name))
        above = path.as_posix()
        label = one_line(above if args.show or not (hits or opaque or HEX_ID.search(above) or rules_in(above, scan.deny))
                         else f"<file {n}>" if hits or opaque else name)
        if opaque and not hits:
            scan.add(f"{label}: its name", "opaque", name)
        for rule in hits:
            scan.add(f"{label}: its name", rule, name)
        scan.file(path, label)

    must = [f for f in scan.findings if f[1].split()[0] in MUST_FIX or f[1].startswith(("binary", "unreadable"))]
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
