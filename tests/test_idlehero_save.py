import base64
import gzip
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

import idlehero_save as tool  # noqa: E402


def hex_ascii(value: str) -> str:
    data = value.encode("utf-8") + b"\x00"
    return "hex:" + ",".join(f"{b:02x}" for b in data)


def make_reg_text(save_obj: dict, extra_entries: list[str] | None = None) -> str:
    compressed = gzip.compress(
        json.dumps(save_obj, separators=(",", ":")).encode("utf-8"), mtime=0
    )
    b64 = base64.b64encode(compressed) + b"\x00"
    prefix = f'"{tool.NEW_USER_DATA_NAME}"=hex:{b64[0]:02x}'
    lines = [
        "WINE REGISTRY Version 2",
        ";; All keys relative to \\\\User\\\\S-1-5-21-0-0-0-1000",
        "",
        "[Software\\\\Swell Games LLC\\\\IdleHeroTD] 1797558977",
        '"HighestWave_h1358383212"=dword:0000007b',
        '"Prestiges_h708056221"=dword:00000007',
        f'"83d0696a-bc69-423c-9409-8cd06a9c69e2.default.unity.services.authentication.player_id_h2000820817"={hex_ascii("player-abc-123")}',
        f'"83d0696a-bc69-423c-9409-8cd06a9c69e2.default.unity.services.authentication.player_name_h1345282139"={hex_ascii("Nezor#6092")}',
        f'"83d0696a-bc69-423c-9409-8cd06a9c69e2.default.unity.services.authentication.session_token_h3964455178"={hex_ascii("secret-session-token")}',
        f'"unity.cloud_userid_h2665564582"={hex_ascii("cloud-user-999")}',
        f'"unity_connect.session_id_h4145606137"={hex_ascii("unity-session-777")}',
        f'"unity_connect.installation_id_h932087899"={hex_ascii("install-555")}',
        f'"UnityInstallationId_h2692649995"={hex_ascii("install-555")}',
        f'"Language_h3872303031"={hex_ascii("en")}',
    ]
    if extra_entries:
        lines.extend(extra_entries)
    lines.extend(tool.format_hex_value(tool.NEW_USER_DATA_NAME, b64))
    lines.extend([
        "",
        "[Software\\\\Other\\\\Thing] 123",
        '"Unrelated"=dword:00000001',
        "",
    ])
    return "\n".join(lines)


def read_reg_export(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith(b"\xff\xfe"):
        return data[2:].decode("utf-16-le")
    return data.decode("utf-8")


SAMPLE_SAVE = {
    "playerName": "Nezor",
    "lastDeviceIdentifier": "deadbeef-device-id",
    "resGold": 123,
    "onMapNum": 1,
    "prestigeUltimusTokens": 10,
}


class FakeRegMixin:
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.reg = self.root / "user.reg"
        self.reg.write_text(make_reg_text(SAMPLE_SAVE), encoding="utf-8")
        self.backups = self.root / "backups"

    def tearDown(self):
        self.tmp.cleanup()

    def extract(self, *extra_args):
        out = self.root / "out"
        rc = tool.main(
            [
                "extract",
                "--reg",
                str(self.reg),
                "--out",
                str(out),
                *extra_args,
            ]
        )
        self.assertEqual(rc, 0)
        return out

    def decoded_live_save(self):
        lines = tool.split_lines(tool.read_text(self.reg))
        entries = tool.parse_registry_entries(lines)
        entry = tool.get_entry(entries, tool.NEW_USER_DATA_NAME)
        return tool.decode_save_blob(entry.data)


class ParsingTests(unittest.TestCase):
    def test_read_text_preserves_crlf_without_pathlib_newline_arg(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.reg"
            path.write_bytes(b"a\r\nb\r\n")
            self.assertEqual(tool.read_text(path), "a\r\nb\r\n")

    def test_unescape_reg_name_single_pass(self):
        self.assertEqual(tool._unescape_reg_name(r'a\\b\"c'), 'a\\b"c')


class ExtractTests(FakeRegMixin, unittest.TestCase):
    def test_extract_obfuscates_identity_by_default(self):
        out = self.extract()
        save_json = (out / "save_decoded.json").read_text(encoding="utf-8")
        decoded = json.loads(save_json)
        self.assertEqual(decoded["playerName"], "OBFUSCATED_playerName")
        self.assertEqual(
            decoded["lastDeviceIdentifier"],
            "OBFUSCATED_lastDeviceIdentifier",
        )
        self.assertEqual(decoded["resGold"], 123)
        self.assertEqual(decoded["prestigeUltimusTokens"], 10)

        readable = (out / "IdleHeroTD-key-readable.txt").read_text(
            encoding="utf-8"
        )
        reg_export = read_reg_export(out / "IdleHeroTD-HKCU.reg")
        for secret in (
            "Nezor",
            "deadbeef-device-id",
            "player-abc-123",
            "secret-session-token",
            "cloud-user-999",
            "unity-session-777",
            "install-555",
            "83d0696a-bc69-423c-9409-8cd06a9c69e2",
            "H4sI",
        ):
            self.assertNotIn(secret, save_json)
            self.assertNotIn(secret, readable)
            self.assertNotIn(secret, reg_export)

    def test_obfuscated_reg_contains_valid_placeholder_save_blob(self):
        out = self.extract()
        reg_export = read_reg_export(out / "IdleHeroTD-HKCU.reg")
        self.assertTrue(
            (out / "IdleHeroTD-HKCU.reg").read_bytes().startswith(b"\xff\xfe")
        )
        lines = reg_export.splitlines()
        match_index = next(
            (
                i
                for i, line in enumerate(lines)
                if re.match(r'^"NewUserData_h\d+"=hex:', line)
            ),
            None,
        )
        self.assertIsNotNone(match_index)
        hex_blob = lines[match_index].split("=hex:", 1)[1]
        cursor = match_index + 1
        while hex_blob.rstrip().endswith("\\"):
            hex_blob = hex_blob.rstrip()[:-1] + lines[cursor].strip()
            cursor += 1
        hex_blob = hex_blob.replace(",", "").replace(" ", "").replace("\t", "")
        blob = bytes.fromhex(hex_blob)
        decoded = tool.decode_save_blob(blob)
        self.assertEqual(decoded["playerName"], "OBFUSCATED_playerName")
        self.assertEqual(
            decoded["lastDeviceIdentifier"],
            "OBFUSCATED_lastDeviceIdentifier",
        )
        self.assertEqual(decoded["resGold"], 123)
        self.assertEqual(decoded["prestigeUltimusTokens"], 10)
        # Web importers accept playerName only when it is a short string with
        # no angle brackets or control characters.
        name = decoded["playerName"]
        self.assertLessEqual(len(name), 32)
        self.assertNotRegex(name, r"[<>\x00-\x1f]")

    def test_no_obfuscate_explicit_opt_out_exports_raw(self):
        out = self.extract("--no-obfuscate")
        save_json = (out / "save_decoded.json").read_text(encoding="utf-8")
        readable = (out / "IdleHeroTD-key-readable.txt").read_text(
            encoding="utf-8"
        )
        decoded = json.loads(save_json)
        self.assertEqual(decoded["playerName"], "Nezor")
        self.assertEqual(decoded["lastDeviceIdentifier"], "deadbeef-device-id")
        self.assertIn("Nezor", readable)
        self.assertIn("secret-session-token", readable)

    def test_obfuscate_none_disables(self):
        out = self.extract("--obfuscate", "none")
        decoded = json.loads((out / "save_decoded.json").read_text(encoding="utf-8"))
        self.assertEqual(decoded["playerName"], "Nezor")

    def test_custom_obfuscate_fields(self):
        out = self.extract("--obfuscate", "resGold,lastDeviceIdentifier")
        decoded = json.loads((out / "save_decoded.json").read_text(encoding="utf-8"))
        self.assertEqual(decoded["resGold"], 0)
        self.assertIs(type(decoded["resGold"]), int)
        self.assertEqual(
            decoded["lastDeviceIdentifier"],
            "OBFUSCATED_lastDeviceIdentifier",
        )
        self.assertEqual(decoded["playerName"], "Nezor")

    def test_identity_preset_can_be_combined_with_fields(self):
        out = self.extract("--obfuscate", "identity,resGold")
        decoded = json.loads((out / "save_decoded.json").read_text(encoding="utf-8"))
        self.assertEqual(decoded["playerName"], "OBFUSCATED_playerName")
        self.assertEqual(decoded["resGold"], 0)
        self.assertIs(type(decoded["resGold"]), int)

    def test_player_name_suffixed_registry_entry_is_obfuscated(self):
        self.reg.write_text(
            make_reg_text(
                SAMPLE_SAVE,
                extra_entries=[f'"playerName_h12345"={hex_ascii("Nezor")}'],
            ),
            encoding="utf-8",
        )
        out = self.extract()
        readable = (out / "IdleHeroTD-key-readable.txt").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("Nezor", readable)
        self.assertIn("OBFUSCATED_playerName", readable)

    def test_unmatched_registry_entry_uuid_is_still_scrubbed(self):
        uuid = "deadbeef-1111-2222-3333-444455556666"
        self.reg.write_text(
            make_reg_text(
                SAMPLE_SAVE,
                extra_entries=[f'"{uuid}.other_h1"=dword:00000005'],
            ),
            encoding="utf-8",
        )
        out = self.extract()
        readable = (out / "IdleHeroTD-key-readable.txt").read_text(
            encoding="utf-8"
        )
        reg_export = read_reg_export(out / "IdleHeroTD-HKCU.reg")
        self.assertNotIn(uuid, readable)
        self.assertNotIn(uuid, reg_export)
        self.assertIn("OBFUSCATED-id.other_h1", reg_export)

    def test_multiline_other_values_are_preserved_and_obfuscated(self):
        self.reg.write_text(
            make_reg_text(
                SAMPLE_SAVE,
                extra_entries=[
                    '"Multiline"=hex(2):41,00,\\',
                    "  42,00",
                    '"SecretMultiline"=hex(2):53,00,\\',
                    "  45,00",
                ],
            ),
            encoding="utf-8",
        )
        raw_out = self.extract("--no-obfuscate")
        raw_readable = (
            raw_out / "IdleHeroTD-key-readable.txt"
        ).read_text(encoding="utf-8")
        self.assertIn("hex(2):41,00,42,00", raw_readable)
        self.assertIn("hex(2):53,00,45,00", raw_readable)

        out = self.root / "obf-out"
        rc = tool.main(
            [
                "extract",
                "--reg",
                str(self.reg),
                "--out",
                str(out),
                "--obfuscate",
                "SecretMultiline",
            ]
        )
        self.assertEqual(rc, 0)
        readable = (out / "IdleHeroTD-key-readable.txt").read_text(
            encoding="utf-8"
        )
        self.assertIn("hex(2):41,00,42,00", readable)
        self.assertNotIn("hex(2):53,00,45,00", readable)
        self.assertIn("OBFUSCATED_SecretMultiline", readable)

    def test_obfuscate_json_preserves_scalar_and_container_types(self):
        value = {
            "secretText": "abc",
            "secretInt": 12,
            "secretBool": True,
            "secretDict": {"n": 5, "s": "x"},
            "keep": 7,
        }
        result = tool.obfuscate_json(
            value,
            ["secretText", "secretInt", "secretBool", "secretDict"],
        )
        self.assertEqual(result["secretText"], "OBFUSCATED_secretText")
        self.assertEqual(result["secretInt"], 0)
        self.assertIs(type(result["secretInt"]), int)
        self.assertIs(result["secretBool"], False)
        self.assertEqual(result["secretDict"], {"n": 0, "s": "OBFUSCATED_s"})
        self.assertEqual(result["keep"], 7)

    def test_gameplay_token_fields_are_not_obfuscated_by_default(self):
        out = self.extract()
        decoded = json.loads((out / "save_decoded.json").read_text(encoding="utf-8"))
        self.assertEqual(decoded["prestigeUltimusTokens"], 10)


class DefaultCommandTests(FakeRegMixin, unittest.TestCase):
    def test_default_command_writes_default_obfuscated_exports(self):
        out = self.root / "default-out"
        from contextlib import redirect_stdout
        from io import StringIO

        buffer = StringIO()
        with redirect_stdout(buffer):
            rc = tool.main(
                ["default", "--reg", str(self.reg), "--out", str(out)]
            )
        self.assertEqual(rc, 0)
        self.assertTrue((out / "save_decoded.json").is_file())
        self.assertTrue((out / "IdleHeroTD-key-readable.txt").is_file())
        self.assertTrue((out / "IdleHeroTD-HKCU.reg").is_file())
        decoded = json.loads(
            (out / "save_decoded.json").read_text(encoding="utf-8")
        )
        self.assertEqual(decoded["playerName"], "OBFUSCATED_playerName")
        self.assertEqual(
            decoded["lastDeviceIdentifier"],
            "OBFUSCATED_lastDeviceIdentifier",
        )
        self.assertIn("Done!", buffer.getvalue())

    def test_no_command_defaults_to_default(self):
        out = self.root / "default-out"
        from contextlib import redirect_stdout
        from io import StringIO

        with mock.patch.object(
            sys, "argv", ["idlehero_save.py", "--reg", str(self.reg), "--out", str(out)]
        ):
            with redirect_stdout(StringIO()):
                rc = tool.main()
        self.assertEqual(rc, 0)
        self.assertTrue((out / "save_decoded.json").is_file())


    def test_implicit_default_rejects_obfuscation_opt_out_clearly(self):
        from contextlib import redirect_stderr
        from io import StringIO

        buffer = StringIO()
        with redirect_stderr(buffer):
            rc = tool.main(["--no-obfuscate"])
        self.assertEqual(rc, 2)
        self.assertIn("cannot be disabled in default mode", buffer.getvalue())


class ReadOnlyTests(FakeRegMixin, unittest.TestCase):
    def test_extract_and_info_do_not_modify_registry(self):
        before = self.reg.read_bytes()
        self.extract()
        with mock.patch("sys.stdout"):
            rc = tool.main(["info", "--reg", str(self.reg)])
        self.assertEqual(rc, 0)
        self.assertEqual(self.reg.read_bytes(), before)

    def test_no_write_commands_exist(self):
        parser = tool.build_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["apply", "save.json"])
        with self.assertRaises(SystemExit):
            parser.parse_args(["set", "HighestWave", "123"])


class DetectionTests(unittest.TestCase):
    def test_auto_detects_registry_from_libraryfolders_vdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "home"
            steam = home / ".local/share/Steam"
            library = root / "SteamLibrary"
            reg = library / "steamapps/compatdata/2897580/pfx/user.reg"
            reg.parent.mkdir(parents=True)
            reg.write_text(make_reg_text(SAMPLE_SAVE), encoding="utf-8")
            vdf = steam / "steamapps/libraryfolders.vdf"
            vdf.parent.mkdir(parents=True)
            vdf.write_text(
                '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(library)
                + '"\n\t}\n}\n',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"HOME": str(home)}):
                OS_HOME_PATCH = mock.patch.object(Path, "home", return_value=home)
                with OS_HOME_PATCH:
                    self.assertEqual(tool.find_user_reg(), reg.resolve())

    def test_info_command_obeys_default_obfuscation(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = Path(tmp) / "user.reg"
            reg.write_text(make_reg_text(SAMPLE_SAVE), encoding="utf-8")
            from io import StringIO
            from contextlib import redirect_stdout

            buffer = StringIO()
            with redirect_stdout(buffer):
                rc = tool.main(["info", "--reg", str(reg)])
            self.assertEqual(rc, 0)
            output = buffer.getvalue()
            self.assertIn("Idle Hero TD", output)
            self.assertIn("OBFUSCATED_playerName", output)
            self.assertNotIn("Nezor", output)


if __name__ == "__main__":
    unittest.main()
