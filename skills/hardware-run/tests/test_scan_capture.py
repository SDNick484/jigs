"""scan_capture.py against made-up captures.

Values that look like real addresses are put together at run time, so that this file holds none:
the repository's own privacy scan reads it too.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import scan_capture as sc  # noqa: E402

SCRIPT = Path(sc.__file__)

LAN_IP = ".".join(["10", "20", "30", "40"])
PUBLIC_IP = ".".join(["8", "8", "4", "4"])
DOC_IP = "192.0.2.7"
REAL_MAC = ":".join(["A4", "5E", "60", "01", "02", "03"])
DOC_MAC = "00:00:5E:00:53:0A"
MAIL = "owner" + "@" + "mail.test"
UUID = "-".join(["72d0aab4", "2ed8", "4644", "84d2", "0031bdae356e"])
FOUR_PART_VERSION = ".".join("1234")  # a build number after a three-part version parses as an address
BARE_MAC = REAL_MAC.replace(":", "")
JWT = ".".join(["eyJ" + "hbGciOiJIUzI1NiJ9", "eyJ" + "zdWIiOiIxIn0", "c2lnbmF0dXJl"])
GLOBAL_V6 = ":".join(["2606", "4700", "", "1111"])


def scan(doc: object | str, *args: str, name: str = "capture.json") -> tuple[int, dict]:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / name
        path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = sc.main([str(path), "--json", *args])
        report = json.loads(out.getvalue()) if out.getvalue() else {}
    return code, report


def rules(report: dict, group: str = "must_fix") -> list[tuple[str, str]]:
    return [(f["where"].split(":", 1)[1], f["rule"]) for f in report[group]]


class MustFixTests(unittest.TestCase):
    def test_a_clean_capture_passes(self):
        code, report = scan({"name": "tv-1", "port": 8000, "at": "2026-01-02T12:30:00+00:00",
                             "url": "https://mcp.example.com/x", "contact": "user@example.com",
                             "host": DOC_IP, "v6": "2001:db8::1", "hw": DOC_MAC,
                             "none": "00000000-0000-0000-0000-000000000000"})
        self.assertEqual((code, report["must_fix"]), (0, []))

    def test_an_email_in_the_middle_of_a_value_is_found(self):
        # The case a key list misses: the address sits inside a longer value under a harmless key.
        code, report = scan({"global": {"stamp": f"{{abc}};{MAIL};2026"}})
        self.assertEqual((code, rules(report)), (1, [("global.stamp", "email")]))

    def test_addresses_of_each_kind(self):
        code, report = scan({"a": LAN_IP, "b": f"http://{PUBLIC_IP}:8080/x", "c": REAL_MAC,
                             "d": REAL_MAC.replace(":", "-").lower(), "e": GLOBAL_V6, "f": f"key/{UUID.upper()}.png"})
        self.assertEqual(code, 1)
        self.assertEqual(rules(report), [("a", "ip"), ("b", "ip"), ("c", "mac"), ("d", "mac"), ("e", "ip"), ("f", "uuid")])

    def test_a_mac_is_not_also_reported_as_an_ipv6_address(self):
        _, report = scan({"c": REAL_MAC})
        self.assertEqual(rules(report), [("c", "mac")])

    def test_versions_and_times_are_not_addresses(self):
        code, report = scan({"firmware_version": "4.15.600.2", "sw": FOUR_PART_VERSION, "time": "12:30:00",
                             "range": "0::", "ratio": "16:9", "version": "300.1.1.1"})
        self.assertEqual((code, report["must_fix"]), (0, []))

    def test_a_string_that_holds_json_is_opened(self):
        code, report = scan({"device": [{"action": json.dumps({"command": "VolumeUp", "target": LAN_IP})}]})
        self.assertEqual((code, rules(report)), (1, [("device[0].action<json>.target", "ip")]))

    def test_a_credential_key_with_a_value_must_be_fixed_and_a_masked_one_is_skipped(self):
        code, report = scan({"auth": {"password": "hunter2", "api_key": "<redacted>", "token": "", "secret": None,
                                      "refreshToken": "***"}})
        self.assertEqual((code, rules(report)), (1, [("auth.password", "secret-key")]))

    def test_deny_terms_are_found_without_regard_to_case_and_reported_by_position(self):
        with tempfile.TemporaryDirectory() as tmp:
            deny = Path(tmp) / "deny.txt"
            deny.write_text("# names\nfront room\n\nplumbus\n", encoding="utf-8")
            code, report = scan({"label": "Front Room TV", "model": "Plumbus 9"}, "--deny", str(deny))
        self.assertEqual((code, rules(report)), (1, [("label", "deny #1"), ("model", "deny #2")]))

    def test_values_are_printed_only_with_show(self):
        _, quiet = scan({"a": LAN_IP})
        _, shown = scan({"a": LAN_IP}, "--show")
        self.assertNotIn("value", quiet["must_fix"][0])
        self.assertEqual(shown["must_fix"][0]["value"], LAN_IP)
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(out):
            path = Path(tmp) / "c.json"
            path.write_text(json.dumps({"a": LAN_IP}), encoding="utf-8")
            sc.main([str(path)])
        self.assertNotIn(LAN_IP, out.getvalue())
        self.assertIn("ip", out.getvalue())


def found(value: object, key: str = "message") -> list[str]:
    return [rule for _, rule in rules(scan({key: value})[1])]


class ShapeTests(unittest.TestCase):
    """The ways a device writes the same thing."""

    def test_hardware_addresses(self):
        dotted = ".".join([BARE_MAC[:4], BARE_MAC[4:8], BARE_MAC[8:]]).lower()
        for text in (BARE_MAC, BARE_MAC.lower(), dotted, f"MAC:{REAL_MAC}", f"client-{REAL_MAC}", f"device-{REAL_MAC}",
                     f"esp-{BARE_MAC}", f"shelly_{BARE_MAC}/up", REAL_MAC + ":FF:FE", f"mac={REAL_MAC}, up"):
            self.assertEqual(found(text), ["mac"], text)
        for text in ("202612121212", "deadbeefcafe", DOC_MAC.replace(":", ""), "a45e6001020", ":".join(["ab", "12"] * 10)):
            self.assertEqual(found(text), [], text)
        for key in ("build", "commit", "sw_version", "gitHash"):
            self.assertEqual(found(BARE_MAC.lower(), key), [], key)

    def test_internet_addresses(self):
        padded = ".".join(["010", "020", "030", "040"])
        for text in (padded, f"addr:{GLOBAL_V6}", f"peer.{GLOBAL_V6}", f"[{GLOBAL_V6}]:443", f"src:{GLOBAL_V6}:up", f"ip:{LAN_IP}"):
            self.assertEqual(found(text), ["ip"], text)
        for text in ("addr:2001:db8::1", "std::dec", "code::beef", "at 12:30:00:", "a::b::c", "192.000.002.007", "300.1.1.1"):
            self.assertEqual(found(text), [], text)

    def test_an_address_next_to_something_else_is_still_one(self):
        for text in (f"{LAN_IP}:80:80", f"{LAN_IP}:00:00:00:00:00:00", "fd00:" + "10:20:30:40:50:60:70", "ff02::" + "1:ffa1:b2c3",
                     f"{LAN_IP}:12:30:45 GET /", f"{LAN_IP}-12-25", f"listen {LAN_IP}:53:53/udp",
                     "fd00:" + "10:20:30::5", "2606:" + "4700:10:20:30::1", "client_" + GLOBAL_V6, GLOBAL_V6 + "_eth0"):
            self.assertEqual(found(text), ["ip"], text)
        for text in ("255." + "255.255.0", "::ffff:" + "127.0.0.1", "::ffff:" + DOC_IP, "239." + "255.255.250"):
            self.assertEqual(found(text), [], text)

    def test_times_hashes_and_blanks_are_not_hardware_addresses(self):
        for text in ("2026-12-25-10-30-45-12", "01:02:03:04:05:06:07", "commit 3f2a9bc1d2e4", "00:00:00:00:00:00", "ff:ff:ff:ff:ff:ff"):
            self.assertEqual(found(text), [], text)
        for key in ("hw_mac", "fwMac"):
            self.assertEqual(found(BARE_MAC, key), ["mac"], key)

    def test_only_a_version_under_a_version_key_is_not_an_address(self):
        for key in ("switch_ip", "switch", "fw_wan_ip", "hw_controller", "hwPeer", "firmware_server", "releaseHost", "software"):
            self.assertEqual(found(LAN_IP, key), ["ip"], key)
        self.assertEqual(found(f"http://{LAN_IP}/fw.bin", "firmware"), ["ip"])
        self.assertEqual(found(GLOBAL_V6, "version"), ["ip"])
        for key in ("sw", "fw_version", "firmwareVersion", "build", "hw", "server_version", "gatewayFirmware"):
            self.assertEqual(found(FOUR_PART_VERSION, key), [], key)
            self.assertEqual(found("v" + FOUR_PART_VERSION + "-rc1", key), [], key)

    def test_uuids_after_a_hyphen_and_ids_without_hyphens(self):
        self.assertEqual(found(f"device-{UUID}"), ["uuid"])
        self.assertEqual(found(f"topic/client-{UUID}/state"), ["uuid"])
        _, report = scan({"m": f"id {UUID.replace('-', '')} joined"})
        self.assertEqual((report["must_fix"], rules(report, "look_at")), ([], [("m", "opaque")]))

    def test_escaped_text_is_read_unescaped(self):
        self.assertEqual(found(MAIL.replace("@", "%40")), ["email"])
        self.assertEqual(found(MAIL.replace("@", "&#64;")), ["email"])
        self.assertEqual(found(MAIL.replace("@", "%2540")), ["email"])
        self.assertEqual(found(REAL_MAC.replace(":", "%3A")), ["mac"])
        self.assertEqual(found("next=%2Fcb%3Ftoken%3Dabc123"), ["credential"])

    def test_brackets_hide_only_a_label(self):
        self.assertEqual(found(f"<{MAIL}>"), ["email"])
        self.assertEqual(found(f"<{REAL_MAC}>"), ["mac"])
        self.assertEqual(found("<hunter2!>", "password"), ["secret-key"])
        for label in ("<redacted>", "<hub-id>", "<ip 2>", "<client_name>", "***"):
            self.assertEqual(found(label, "password"), [], label)


class CredentialTests(unittest.TestCase):
    def test_key_names(self):
        for key in ("x-api-key", "client-key", "private-key", "wpa_psk", "pwd", "passcode", "passwords", "password1",
                    "password_hash", "access_key", "jwt", "intercom_password", "standbyPassword", "telecom_pass", "localKey",
                    "auth_key", "passkey", "wifi_password_5g", "wpa_psk_2g", "wifiPassword", "networkKey", "Set-Cookie"):
            self.assertEqual(found("hunter2", key), ["secret-key"], key)
        self.assertEqual((found("1234", "pin"), found(4321, "pinCode")), (["secret-key"], ["secret-key"]))
        self.assertEqual((found("1234", "DevicePIN"), found("abc123def", "bearer")), (["secret-key"], ["secret-key"]))
        for key, value in (("pin", "GPIO4"), ("led_pin", "GPIO17"), ("wpa_key_mgmt", "WPA-PSK"), ("network_key_index", 1),
                           ("sharedKeyboard", "on1"), ("bearer", "lte"), ("PWD", "/root"), ("tokenExpiry", 3600),
                           ("token_type", "x1"), ("cookieCount", 3), ("pin", 4), ("compass", 180), ("bypass", "x1"), ("spinner", "abcd"), ("keyboard", "us"), ("author", "x"),
                           ("OAuth2PasswordBearer", "roms.read")):
            self.assertEqual(found(value, key), [], key)

    def test_a_credential_one_level_down(self):
        self.assertEqual(rules(scan({"token": {"value": "abc", "expires": 5, "type": "x"}})[1]), [("token.value", "secret-key")])
        self.assertEqual(rules(scan({"params": [{"name": "password", "value": "abc"}]})[1]), [("params[0].value", "secret-key")])
        self.assertEqual(rules(scan({"password": ["abc"]})[1]), [("password[0]", "secret-key")])
        self.assertEqual(rules(scan({"auth": {"mode": "pairing"}, "params": [{"name": "volume", "value": "9"}]})[1]), [])

    def test_a_word_about_a_credential_counts_only_after_it(self):
        for key, value in (("ap_mode_password", "hunter2"), ("ap_mode_password", "4096"), ("apModePassword", "sunshine"), ("status_token", "k9x2b7"),
                           ("secret_pin", "abcd12"), ("access_token_bearer", "abcdefgh"), ("pin", "031-45-154"), ("pin", "1234 5678")):
            self.assertEqual(found(value, key), ["secret-key"], key)
        self.assertEqual((found(4096, "max_tokens"), found("x1", "password_type")), ([], []))
        for text in ("ap_mode_password=hunter2", "wifi_pass: sunshine", "auth_token: xKqTzWbNpLmR", "api_token: 12345",
                     "access_token: QWERTYUIOPASDFGHJKLZXCVBNM"):
            self.assertEqual(found(text), ["credential"], text)
        self.assertEqual(found("%hunters", "password"), ["secret-key"])

    def test_a_pin_named_beside_or_above_its_value(self):
        self.assertEqual(rules(scan({"name": "pin", "value": "48215"})[1]), [("value", "secret-key")])
        self.assertEqual(rules(scan({"pin": {"value": 48215}})[1]), [("pin.value", "secret-key")])
        self.assertEqual(rules(scan({"name": "pin", "value": 4})[1]), [])

    def test_a_token_that_is_a_key_is_not_printed(self):
        self.assertNotIn("k9x2b7q4", json.dumps(scan({"tokens": {"k9x2b7q4": {"user": "a"}}})[1]))

    def test_an_object_of_credentials(self):
        self.assertEqual(rules(scan({"passwords": {"guest": 48215}})[1]), [("passwords.guest", "secret-key")])
        self.assertEqual(rules(scan({"credentials": {"type": "oauth2", "ttl": 86400}})[1]), [])
        self.assertEqual(rules(scan({"passwords": {"guest": "abc"}})[1]), [("passwords.guest", "secret-key")])
        self.assertEqual(rules(scan({"cookie": {"sid": "abc"}})[1]), [("cookie.sid", "secret-key")])
        self.assertEqual(rules(scan({"credentials": {"key": "abc", "ok": True}})[1]), [("credentials.key", "secret-key")])

    def test_a_log_with_json_or_xml_in_it(self):
        for text in (r"\x22password\x22:\x22hunter2\x22", r'recv {\"password\":\"hunter2\"}', '12:00 {"m":"' + MAIL.replace("@", r"\u0040") + '"}',
                     "<password><![CDATA[hunter2]]></password>", '<setting id="password">hunter2</setting>',
                     '<param value="hunter2" name="password"/>', "user[password]=hunter2", "Authorization: Bearer abcdefghijk"):
            with self.subTest(text=text):
                self.assertEqual(scan(text + "\n", name="debug.log")[0], 1)
        self.assertEqual(found("up\\n" + LAN_IP), ["ip"])

    def test_inside_a_text(self):
        texts = ("https://host.example/state?access_token=abc123", "Authorization: Bearer abc.def-123", f"got {JWT} back",
                 "mqtt://" + "user:hunter2" + "@host.example", "password = hunter2", '"token":"abc"', "<token>abc</token>",
                 "<Password type='x'>abc</Password>", '<param name="password" value="abc"/>', "Set-Cookie: sid=1",
                 "-----BEGIN " + "RSA PRIVATE KEY-----", "wpa_psk=abcdefgh", "Basic dXNlcjpodW50ZXIy")
        for text in texts:
            self.assertEqual(found(text), ["credential"], text)
            code, report = scan(f"ok\n{text}\n", name="debug.log")
            self.assertEqual((code, rules(report)), (1, [("2", "credential")]), text)

    def test_talk_about_a_credential_is_not_one(self):
        for text in ("token: expired", "password required", "auth: ok", "token=<redacted>", "Authorization: Bearer <redacted>",
                     "basic information", "https://user:***@host.example", "<password></password>", "compass: 180", "pin: 4",
                     "the token bucket: 5 left", "pin: GPIO4", "bearer: lte", "PWD=/root", "auth: pending", "auth: idle",
                     "authorization: granted", "token: refreshed", "password: changed", "self test pass: 12 fail: 0",
                     "cookies: 3", "max_tokens: 5", "token_expires=3600", "auth: 802.1x", "password=[REDACTED]",
                     "password: [hidden]", "secret=${SECRET}", "token=%s"):
            self.assertEqual(found(text), [], text)

    def test_said_once_under_a_key_that_says_it_too(self):
        self.assertEqual(found("Bearer abc123def", "authorization"), ["secret-key"])


class KeyAndNameTests(unittest.TestCase):
    def deny(self, *terms: str, encoding: str = "utf-8") -> str:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "deny.txt"
        path.write_text("\n".join(terms), encoding=encoding)
        return str(path)

    def test_a_key_is_scanned_and_not_printed(self):
        doc = {"clients": {"x": 1, REAL_MAC: {"addr": LAN_IP}, MAIL: 2, "Front Room": 3}}
        _, report = scan(doc, "--deny", self.deny("front room"))
        self.assertEqual(rules(report), [("clients.<key 2>", "mac"), ("clients.<key 2>.addr", "ip"),
                                         ("clients.<key 3>", "email"), ("clients.<key 4>", "deny #1")])
        self.assertNotIn(REAL_MAC, json.dumps(report))
        self.assertIn(REAL_MAC, json.dumps(scan(doc, "--show")[1]))

    def test_an_identity_key_that_holds_one_is_not_printed_either(self):
        _, report = scan({f"{REAL_MAC}_account": "x"})
        self.assertNotIn(REAL_MAC, json.dumps(report))

    def test_both_of_two_equal_keys_are_read(self):
        self.assertEqual(rules(scan('{"token": "abc", "token": ""}')[1]), [("token", "secret-key")])

    def test_a_file_name_is_scanned_and_not_printed(self):
        code, report = scan({"a": LAN_IP}, name=f"dump-{BARE_MAC}.json")
        self.assertEqual((code, [f["where"] for f in report["must_fix"]]), (1, ["<file 1>: its name", "<file 1>:a"]))
        code, report = scan({"a": 1}, "--deny", self.deny("front room"), name="Front%20Room.json")
        self.assertEqual([f["rule"] for f in report["must_fix"]], ["deny #1"])

    def test_a_folder_above_is_not_printed_when_it_is_a_finding(self):
        with tempfile.TemporaryDirectory(prefix="plumbus") as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
            (Path(tmp) / "a.json").write_text('{"password": "abc"}')
            self.assertEqual(sc.main([tmp, "--deny", self.deny("plumbus")]), 1)
        self.assertIn(" a.json:password", out.getvalue())
        self.assertNotIn("plumbus", out.getvalue())

    def test_a_path_that_goes_up_is_judged_by_what_is_under_it(self):
        with tempfile.TemporaryDirectory(prefix="plumbus") as tmp, contextlib.redirect_stdout(io.StringIO()):
            (Path(tmp) / "a.json").write_text("{}")
            self.assertEqual(sc.main([os.path.relpath(tmp, Path.cwd()), "--deny", self.deny("plumbus")]), 0)

    def test_a_long_hex_id_in_a_key_or_a_file_name_is_reported_and_not_printed(self):
        bare = UUID.replace("-", "")
        _, report = scan({f"dev:{bare}": 1}, name=f"{bare}.json")
        self.assertEqual([f["rule"] for f in report["look_at"]], ["opaque", "opaque"])
        self.assertNotIn(bare, json.dumps(report))

    def test_a_file_that_cannot_be_read_does_not_end_the_scan(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
            (Path(tmp) / f"a-{BARE_MAC}.json").symlink_to(Path(tmp) / "gone")
            (Path(tmp) / "b.json").write_text('{"password": "abc"}')
            self.assertEqual(sc.main([tmp]), 1)
        self.assertIn("unreadable", out.getvalue())
        self.assertIn("b.json:password", out.getvalue())
        self.assertNotIn(BARE_MAC, out.getvalue())

    def test_a_folder_that_cannot_be_read_is_said(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()) as out:
            (Path(tmp) / "lock").mkdir()
            (Path(tmp) / "a.json").write_text("{}")
            (Path(tmp) / "lock").chmod(0)
            try:
                if os.access(Path(tmp) / "lock", os.R_OK):
                    self.skipTest("this user can read everything")
                self.assertEqual(sc.main([tmp]), 1)
            finally:
                (Path(tmp) / "lock").chmod(0o700)
        self.assertIn("unreadable", out.getvalue())

    def test_a_link_keeps_its_name_on_a_path_that_goes_up(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            (Path(tmp) / "caps").mkdir()
            (Path(tmp) / "a.json").write_text("{}")
            (Path(tmp) / "caps" / f"dump-{BARE_MAC}.json").symlink_to(Path(tmp) / "a.json")
            self.assertEqual(sc.main([os.path.relpath(Path(tmp) / "caps", Path.cwd())]), 1)

    def test_a_key_cannot_add_a_line_or_break_the_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.json").write_text(json.dumps({"a\nmust fix (0):": {"password": "x1"}, "\ud83d": {"token": "x1"}}))
            done = subprocess.run([sys.executable, str(SCRIPT), tmp], capture_output=True, text=True, env={**os.environ, "PYTHONIOENCODING": "ascii"})
        self.assertEqual((done.returncode, done.stderr), (1, ""))
        self.assertNotIn("\nmust fix (0):", done.stdout)
        self.assertIn("must fix (2):", done.stdout)

    def test_the_folder_a_scan_is_started_in_is_not_a_name_to_commit(self):
        with tempfile.TemporaryDirectory(prefix="plumbus") as tmp:
            (Path(tmp) / "a.json").write_text("{}")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(sc.main([tmp, "--deny", self.deny("plumbus")]), 0)

    def test_the_deny_file(self):
        self.assertEqual(scan({"a": "Plumbus 9"}, "--deny", self.deny("plumbus", encoding="utf-8-sig"))[0], 1)
        self.assertEqual(scan({"a": "front%20room"}, "--deny", self.deny("Front Room"))[0], 1)
        self.assertEqual(scan({"a": "<front room>"}, "--deny", self.deny("Front Room"))[0], 1)
        self.assertEqual(scan({"a": "x"}, "--deny", self.deny("# only a comment", ""))[0], 2)
        self.assertEqual(scan({"a": "x"}, "--deny", self.deny("caf\u00e9", encoding="utf-16"))[0], 2)


class LookAtTests(unittest.TestCase):
    def test_identity_keys_are_reported_once_per_key_and_do_not_fail(self):
        code, report = scan({"hub": {"serial": "SN123", "hubId": "771", "tz": "UTC+1"},
                             "devices": [{"serial": "SN124", "id": "5", "deviceId": "9"}]})
        self.assertEqual(code, 0)
        self.assertEqual(report["must_fix"], [])
        found = sorted(f["where"].split(": ", 1)[1] for f in report["look_at"])
        self.assertEqual(found, [
            "key 'hubId' has a value in 1 place(s), first at hub.hubId",
            "key 'serial' has a value in 2 place(s), first at hub.serial",
            "key 'tz' has a value in 1 place(s), first at hub.tz",
        ])

    def test_strict_fails_on_them(self):
        code, _ = scan({"hub": {"serial": "SN123"}}, "--strict")
        self.assertEqual(code, 1)

    def test_an_opaque_token_is_reported_and_an_ordinary_long_name_is_not(self):
        token = "9f8e7d6c5b4a" + "39281706f5e4"
        _, report = scan({"hash": token, "command": "Audio2EQ/Multi/MusicModeOn", "label": "InputHdmiArcSelectTheLongOne"})
        self.assertEqual(rules(report, "look_at"), [("hash", "opaque")])

    def test_a_masked_identity_key_is_not_reported(self):
        _, report = scan({"account": "<redacted>", "email": "", "uuid": "<masked>"})
        self.assertEqual(report["look_at"], [])


class FileTests(unittest.TestCase):
    def test_a_log_is_read_line_by_line(self):
        code, report = scan(f"connect ok\nws://{LAN_IP}:8088/ open\nbye {MAIL}\n", name="debug.log")
        self.assertEqual(code, 1)
        self.assertEqual(rules(report), [("2", "ip"), ("3", "email")])

    def test_one_json_document_per_line(self):
        code, report = scan(json.dumps({"topic": "up"}) + "\n" + json.dumps({"topic": REAL_MAC + "/up"}) + "\n",
                            name="messages.jsonl")
        self.assertEqual((code, rules(report)), (1, [("[line 2].topic", "mac")]))

    def test_a_byte_order_mark_does_not_turn_json_into_text(self):
        self.assertEqual(rules(scan("\ufeff" + json.dumps({"password": "abc"}))[1]), [("password", "secret-key")])

    def test_one_bad_line_does_not_turn_the_others_into_text(self):
        log = "\n".join([json.dumps({"password": "abc"}), "12 connected", '{"cut": "of', json.dumps([1])])
        for name in ("m.log", "m.jsonl"):
            self.assertEqual(rules(scan(log, name=name)[1]), [("[line 1].password", "secret-key")], name)

    def test_json_that_cannot_be_read_must_be_taken_again(self):
        cut = json.dumps({"a": {"b": 1, "c": [1, 2]}}, indent=2)[:-6]
        self.assertEqual([f["rule"] for f in scan(cut)[1]["must_fix"]], ["not-json"])
        self.assertEqual([f["rule"] for f in scan(cut, name="dump")[1]["must_fix"]], ["not-json"])
        self.assertIn("not-json", [f["rule"] for f in scan("[" * 5000 + "]" * 5000)[1]["must_fix"]])
        self.assertEqual(scan("[2026-01-02 12:30] up\n", name="debug.log")[1]["must_fix"], [])

    def test_a_long_value_is_read_quickly(self):
        started = time.monotonic()
        for text in ("a" * 300000, "a." * 150000, "ab:" * 100000, "a@" * 100000, "token" * 60000, "<a " * 100000,
                     "%25" * 50000, "1." * 100000, "Bearer " * 40000, "://a" * 60000, "a_" * 100000, "name='a' " * 30000, "\\u0041" * 40000, "value='a' " * 30000, "id='a'>" * 30000, "a=" * 100000, "token=" * 40000):
            with self.subTest(text=text[:8]):
                scan({"a": text})
        self.assertLess(time.monotonic() - started, 20)

    def test_a_directory_is_walked_and_a_binary_file_is_named_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.json").write_text(json.dumps({"ok": True}), encoding="utf-8")
            (Path(tmp) / "sub").mkdir()
            (Path(tmp) / "sub" / "b.bin").write_bytes(b"\0\1\2")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = sc.main([tmp, "--json"])
        report = json.loads(out.getvalue())
        self.assertEqual((code, report["files"]), (1, 2))
        self.assertIn("binary", report["must_fix"][0]["rule"])

    def test_a_missing_path_or_deny_file_is_a_usage_error(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(sc.main(["/no/such/capture.json"]), 2)
            self.assertIn("no such file", err.getvalue())
        code, _ = scan({"a": 1}, "--deny", "/no/such/deny.txt")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
