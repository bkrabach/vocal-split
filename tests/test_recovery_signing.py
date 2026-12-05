"""Recovery must query saved Apple IDs only; all inputs here are synthetic."""
import hashlib
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import types
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
RECOVERY = runpy.run_path(str(ROOT / "packaging/recover_signing.py"))
ID = "11111111-2222-4333-8444-555555555555"


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RecoveryTests(unittest.TestCase):
    def test_either_recovery_input_selects_recovery_never_a_fresh_build(self):
        workflow = (ROOT / ".github/workflows/macos-signed.yml").read_text()
        self.assertIn("if: inputs.recovery_run_id == '' && inputs.recovery_source == ''", workflow)
        self.assertIn("if: inputs.recovery_run_id != '' || inputs.recovery_source != ''", workflow)

    def test_paths_refuse_absolute_parent_and_windows_escape(self):
        for path in ("/tmp/file", "../../file", "dir/../file", "dir\\file", ""):
            with self.subTest(path=path), self.assertRaises(RuntimeError):
                RECOVERY["safe_path"](path)
        self.assertEqual(RECOVERY["safe_path"]("native-tests/self-test.json"),
                         Path("native-tests/self-test.json"))

    def test_original_checksum_manifest_must_cover_exact_unchanged_payload(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            payload = root / "original.dmg"
            payload.write_bytes(b"original signed and stapled bytes")
            (root / "SHA256SUMS").write_text(f"{digest(payload)}  original.dmg\n")
            RECOVERY["verify_checksums"](root, digest)
            extra = root / "unlisted"
            extra.touch()
            with self.assertRaisesRegex(RuntimeError, "unlisted"):
                RECOVERY["verify_checksums"](root, digest)
            extra.unlink()
            payload.write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
                RECOVERY["verify_checksums"](root, digest)

    def test_recovery_only_queries_exact_saved_accepted_id_and_never_rewrites_receipt(self):
        with tempfile.TemporaryDirectory() as folder:
            receipt = Path(folder) / "receipt.json"
            receipt.write_text(json.dumps({"submission_id": ID, "state": "accepted", "status": "Accepted"}))
            before = receipt.read_bytes()
            call = Mock(return_value=(0, ID, "Accepted"))
            signing = types.SimpleNamespace(_submission_id=lambda s: s if s == ID else None,
                                             _notary_call=call)
            config = types.SimpleNamespace(profile="synthetic-profile", notary_keychain="/synthetic/keychain")
            RECOVERY["accepted_receipt"](receipt, signing, config)
            command = call.call_args.args[0]
            self.assertEqual(command[:4], ["xcrun", "notarytool", "info", ID])
            self.assertEqual(command[command.index("--keychain") + 1], config.notary_keychain)
            self.assertNotIn("submit", command)
            self.assertEqual(receipt.read_bytes(), before)
            for response in ((0, ID, "In Progress"), (1, ID, "Accepted"), (0, "different", "Accepted")):
                call.return_value = response
                with self.assertRaisesRegex(RuntimeError, "do not resubmit"):
                    RECOVERY["accepted_receipt"](receipt, signing, config)
                self.assertEqual(receipt.read_bytes(), before)
            call.side_effect = subprocess.TimeoutExpired(["synthetic-private-profile"], 120)
            with self.assertRaisesRegex(RuntimeError, "do not resubmit") as raised:
                RECOVERY["accepted_receipt"](receipt, signing, config)
            self.assertNotIn("synthetic-private-profile", str(raised.exception))
            self.assertTrue(raised.exception.__suppress_context__)
            self.assertEqual(receipt.read_bytes(), before)

    def test_nonaccepted_or_missing_submission_is_never_queried_or_submitted(self):
        with tempfile.TemporaryDirectory() as folder:
            receipt = Path(folder) / "receipt.json"
            signing = types.SimpleNamespace(_submission_id=lambda s: None, _notary_call=Mock())
            receipt.write_text(json.dumps({"state": "unknown"}))
            with self.assertRaisesRegex(RuntimeError, "never resubmit"):
                RECOVERY["accepted_receipt"](receipt, signing, Mock())
            signing._notary_call.assert_not_called()

    def test_invalid_recovery_inputs_fail_before_any_native_tools_or_download(self):
        for env in ({}, {"RECOVERY_RUN_ID": "--flag", "RECOVERY_SOURCE": "f" * 40},
                    {"RECOVERY_RUN_ID": "123", "RECOVERY_SOURCE": "main"},
                    {"RECOVERY_RUN_ID": "123", "RECOVERY_SOURCE": "f" * 40,
                     "RECOVERY_TARGET": "windows-x86_64"}):
            with self.subTest(env=env), self.assertRaises(RuntimeError):
                RECOVERY["recover"](Path("never-created"), env)
        self.assertFalse(Path("never-created").exists())


if __name__ == "__main__":
    unittest.main()
