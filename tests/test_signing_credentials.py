"""Synthetic credential-bootstrap tests: no security, network or real secrets."""
import base64
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "test_credentials_helper", ROOT / "packaging/signing_credentials.py")
credentials = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(credentials)
IDENTITY = "Developer ID Application: Synthetic CI Developer (ABCDEFGHIJ)"
HASH = "AB" * 20
ORIGINAL = ["/synthetic/Library/Keychains/login.keychain-db",
            "/synthetic/Keychain With Spaces/unrelated.keychain-db"]
P12 = b"synthetic P12 bytes, not a credential"
P8 = "-----BEGIN " + "PRIVATE KEY-----\nsynthetic-not-a-key\n-----END " + "PRIVATE KEY-----\n"
PASSWORD = "synthetic-private-p12-password"


class BootstrapTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.temp = Path(folder.name).resolve()
        self.github_env = self.temp / "github-env"
        self.github_env.write_text("PREEXISTING=keep\n")
        self.root = self.temp / "vocal-split-signing"
        self.env = {
            "RUNNER_TEMP": str(self.temp),
            "GITHUB_ENV": str(self.github_env),
            "AMPLIFIER_CERTIFICATE_P12": base64.b64encode(P12).decode(),
            "AMPLIFIER_CERTIFICATE_PASSWORD": PASSWORD,
            "AMPLIFIER_SIGNING_IDENTITY": IDENTITY,
            "AMPLIFIER_NOTARY_KEY_P8": P8,
            "AMPLIFIER_NOTARY_KEY_ID": "SYNTHETIC1",
            "AMPLIFIER_NOTARY_ISSUER_ID": "11111111-2222-4333-8444-555555555555",
            "PATH": "/synthetic/bin",
        }
        self.calls = []
        self.failure = None
        self.hash = HASH
        self.normal_hash = HASH
        self.keychain = None
        self.run = patch.object(credentials.subprocess, "run", side_effect=self.runner).start()
        self.addCleanup(patch.stopall)
        patch.object(credentials.platform, "system", return_value="Darwin").start()

    def runner(self, args, **kwargs):
        self.calls.append(args)
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(kwargs["capture_output"])
        self.assertTrue(kwargs["text"])
        self.assertFalse(kwargs["check"])
        self.assertEqual(kwargs["timeout"], 120)
        for field in credentials.FIELDS:
            self.assertNotIn(field, kwargs["env"])
        stdout = ""
        if args[1] == "create-keychain":
            self.keychain = Path(args[-1])
            self.keychain.write_bytes(b"synthetic keychain")
        if self.failure is not None and self.failure(args):
            # Raw subprocess exceptions/output would expose all this if logged.
            self.failure = None
            raise subprocess.CalledProcessError(
                1, [PASSWORD, P8, IDENTITY], output=PASSWORD, stderr=P8)
        if args[1] == "list-keychains" and "-s" not in args:
            stdout = "\n".join(f'    "{p}"' for p in ORIGINAL)
        elif args[1] == "find-identity":
            digest = self.hash if len(args) == 6 else self.normal_hash
            stdout = f'  1) {digest} "{IDENTITY}"\n     1 valid identities found\n'
        elif args[1] == "import":
            source = Path(args[2])
            self.assertEqual(source.read_bytes(), P12)
            self.assertEqual(stat.S_IMODE(source.stat().st_mode), 0o600)
            self.assertEqual(args[args.index("-P") + 1], PASSWORD)
            self.assertNotIn("-A", args)
            self.assertEqual(args[args.index("-k") + 1], str(self.keychain))
            self.assertEqual(Path(args[2]).parent, self.keychain.parent)
        elif args[:3] == ["xcrun", "notarytool", "store-credentials"]:
            source = Path(args[args.index("--key") + 1])
            self.assertEqual(source.read_text(), P8)
            self.assertEqual(stat.S_IMODE(source.stat().st_mode), 0o600)
            self.assertEqual(args[args.index("--keychain") + 1], str(self.keychain))
            self.assertEqual(args[3], credentials.PROFILE)
            self.assertEqual(self.github_env.read_text(), "PREEXISTING=keep\n")
        elif args[1] == "delete-keychain":
            self.assertEqual(args[-1], str(self.keychain))
            self.keychain.unlink(missing_ok=True)
        return subprocess.CompletedProcess(args, 0, stdout, "synthetic private stderr")

    def assert_cleaned(self):
        self.assertFalse((self.root / credentials.STATE).exists())
        if self.root.exists():
            self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.calls[-1],
                         ["security", "list-keychains", "-d", "user", "-s", *ORIGINAL])
        self.assertEqual(self.github_env.read_text(), "PREEXISTING=keep\n")

    def test_success_private_state_only_two_exports_and_cleanup_without_secrets(self):
        result = credentials.setup(self.env)
        self.assertEqual(set(result), {"keychain", "profile"})
        self.assertEqual(result["profile"], "vocal-split-release")
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.keychain.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.keychain.stat().st_mode), 0o600)
        state = self.root / credentials.STATE
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o600)
        self.assertEqual(json.loads(state.read_text()), {
            "version": 1, "keychain": str(self.keychain), "search_list": ORIGINAL})
        for value in (PASSWORD, P8, IDENTITY, base64.b64encode(P12).decode()):
            self.assertNotIn(value, state.read_text())
            self.assertNotIn(value, self.github_env.read_text())
        self.assertEqual(set(p.name for p in self.keychain.parent.iterdir()),
                         {credentials.KEYCHAIN})
        self.assertEqual(self.github_env.read_text(),
                         f"PREEXISTING=keep\nAMPLIFIER_SIGNING_KEYCHAIN={self.keychain}\n"
                         "AMPLIFIER_NOTARY_PROFILE=vocal-split-release\n")
        self.assertFalse(any(c[1] in {"default-keychain", "login-keychain", "export",
                                     "dump-keychain", "find-generic-password"} for c in self.calls))
        unlock = next(c for c in self.calls if c[1] == "unlock-keychain")
        partition = next(c for c in self.calls if c[1] == "set-key-partition-list")
        create = next(c for c in self.calls if c[1] == "create-keychain")
        self.assertEqual(unlock[-1], str(self.keychain))
        self.assertNotEqual(create[3], PASSWORD)
        self.assertGreaterEqual(len(create[3]), 48)
        self.assertEqual(partition,
                         ["security", "set-key-partition-list", "-S", "apple-tool:,apple:",
                          "-s", "-k", create[3], str(self.keychain)])
        self.assertEqual(self.calls[-4][1], "find-identity")
        self.assertEqual(self.calls[-3],
                         ["security", "list-keychains", "-d", "user", "-s",
                          str(self.keychain), *ORIGINAL])
        credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertFalse(state.exists())
        self.assertFalse(self.keychain.parent.exists())
        self.assertEqual(self.calls[-1],
                         ["security", "list-keychains", "-d", "user", "-s", *ORIGINAL])
        before = len(self.calls)
        credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertEqual(len(self.calls), before)

    def test_platform_guard_precedes_any_effect_for_both_actions(self):
        for action in (credentials.setup, credentials.cleanup):
            with self.subTest(action=action.__name__), \
                    patch.object(credentials.platform, "system", return_value="Linux"):
                with self.assertRaisesRegex(credentials.BootstrapError, "native macOS"):
                    action(self.env)
        self.run.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_all_six_fields_required_before_any_tools_or_files(self):
        for name in credentials.FIELDS:
            for value in ("", "  ", "\0synthetic"):
                with self.subTest(name=name, value=repr(value)):
                    with self.assertRaises(credentials.BootstrapError):
                        credentials.setup({**self.env, name: value})
        self.run.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_installer_adhoc_incomplete_and_control_character_identities_rejected(self):
        for identity in ("Developer ID Installer: Synthetic (ABCDEFGHIJ)", "-",
                         "Apple Development: Synthetic", "Developer ID Application: ",
                         IDENTITY + "\n", IDENTITY + "\t"):
            with self.subTest(identity=identity):
                with self.assertRaises(credentials.BootstrapError):
                    credentials.setup({**self.env, "AMPLIFIER_SIGNING_IDENTITY": identity})
        self.run.assert_not_called()

    def test_invalid_base64_and_potential_argument_injection_rejected(self):
        for p12 in ("?not-base64", "a", "====", "ééé"):
            with self.subTest(p12=p12):
                with self.assertRaises(credentials.BootstrapError):
                    credentials.setup({**self.env, "AMPLIFIER_CERTIFICATE_P12": p12})
        for name in ("AMPLIFIER_NOTARY_KEY_ID", "AMPLIFIER_NOTARY_ISSUER_ID"):
            with self.assertRaises(credentials.BootstrapError):
                credentials.setup({**self.env, name: "--argument\ninjection"})
        self.run.assert_not_called()

    def test_line_wrapped_base64_remains_compatible(self):
        encoded = self.env["AMPLIFIER_CERTIFICATE_P12"]
        credentials.setup({**self.env, "AMPLIFIER_CERTIFICATE_P12": encoded[:8] + "\n" + encoded[8:]})
        credentials.cleanup(self.env)

    def test_failure_at_each_security_stage_restores_search_list_and_removes_sources(self):
        cases = ("create-keychain", "set-keychain-settings", "unlock-keychain",
                 "import", "set-key-partition-list", "find-identity", "notarytool")
        for operation in cases:
            with self.subTest(operation=operation):
                self.calls.clear()
                self.failure = lambda args: args[1] == operation
                with self.assertRaises(credentials.BootstrapError) as raised:
                    credentials.setup(self.env)
                for value in (PASSWORD, P8, IDENTITY):
                    self.assertNotIn(value, str(raised.exception))
                self.assert_cleaned()

    def test_failed_search_list_change_restores_original_after_deleting_partial_keychain(self):
        self.failure = lambda args: args[1] == "list-keychains" and "-s" in args
        with self.assertRaises(credentials.BootstrapError):
            credentials.setup(self.env)
        self.assertEqual(self.calls[-2][1], "delete-keychain")
        self.assert_cleaned()

    def test_missing_or_different_or_malformed_imported_identity_is_not_accepted(self):
        for digest in ("HASH", "A" * 39, "G" * 40):
            self.hash = digest
            with self.assertRaises(credentials.BootstrapError):
                credentials.setup(self.env)
            self.assert_cleaned()
        for output in (f'1) {HASH} "{IDENTITY} suffix"\n',
                       f'1) {HASH} "Developer ID Installer: Synthetic"\n',
                       f'1) {HASH} "{IDENTITY}"\n2) {HASH} "{IDENTITY}"'):
            with self.assertRaises(credentials.BootstrapError):
                credentials._identity_hash(output, IDENTITY)

    def test_normal_search_identity_must_match_full_hash_not_just_display_name(self):
        self.normal_hash = "CD" * 20
        with self.assertRaisesRegex(credentials.BootstrapError, "hash"):
            credentials.setup(self.env)
        self.assertFalse(any(c[:3] == ["xcrun", "notarytool", "store-credentials"]
                             for c in self.calls))
        self.assert_cleaned()

    def test_partial_create_and_failed_delete_still_restore_search_list_keep_recovery_state(self):
        credentials.setup(self.env)
        self.failure = lambda args: args[1] == "delete-keychain"
        with self.assertRaises(credentials.BootstrapError):
            credentials.cleanup(self.env)
        self.assertTrue((self.root / credentials.STATE).exists())
        self.assertTrue(self.keychain.exists())
        self.assertEqual(self.calls[-1],
                         ["security", "list-keychains", "-d", "user", "-s", *ORIGINAL])
        credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertFalse(self.keychain.exists())

    def test_failed_setup_and_cleanup_still_remove_both_temporary_credential_files(self):
        original_runner = self.runner

        def fail(args, **kwargs):
            if args[1] in {"import", "delete-keychain"}:
                raise subprocess.TimeoutExpired([PASSWORD], 1, output=P8)
            return original_runner(args, **kwargs)

        self.run.side_effect = fail
        with self.assertRaisesRegex(credentials.BootstrapError, "run cleanup"):
            credentials.setup(self.env)
        self.assertTrue((self.root / credentials.STATE).exists())
        self.assertFalse((self.keychain.parent / "certificate.p12").exists())
        self.assertFalse((self.keychain.parent / "notary.p8").exists())
        self.assertEqual(self.github_env.read_text(), "PREEXISTING=keep\n")
        self.run.side_effect = self.runner
        credentials.cleanup(self.env)

    def test_search_restore_failure_keeps_state_and_retry_needs_no_keychain_password(self):
        credentials.setup(self.env)
        self.failure = lambda args: args[1] == "list-keychains" and "-s" in args
        with self.assertRaises(credentials.BootstrapError):
            credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertFalse(self.keychain.exists())
        self.assertTrue((self.root / credentials.STATE).exists())
        credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertFalse((self.root / credentials.STATE).exists())

    def test_cleanup_recovers_when_directory_removed_but_state_not_yet_removed(self):
        credentials.setup(self.env)
        self.keychain.unlink()
        self.keychain.parent.rmdir()
        credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertFalse((self.root / credentials.STATE).exists())
        self.assertEqual(self.calls[-1],
                         ["security", "list-keychains", "-d", "user", "-s", *ORIGINAL])

    def test_second_setup_refuses_to_overwrite_active_state(self):
        credentials.setup(self.env)
        before = len(self.calls)
        record = (self.root / credentials.STATE).read_bytes()
        with self.assertRaisesRegex(credentials.BootstrapError, "already exists"):
            credentials.setup(self.env)
        self.assertEqual(len(self.calls), before)
        self.assertEqual((self.root / credentials.STATE).read_bytes(), record)
        credentials.cleanup(self.env)

    def test_fresh_setup_generates_unique_directory_and_password(self):
        credentials.setup(self.env)
        first_path = self.keychain
        first_password = next(c[3] for c in self.calls if c[1] == "create-keychain")
        credentials.cleanup(self.env)
        self.calls.clear()
        self.github_env.write_text("PREEXISTING=keep\n")
        credentials.setup(self.env)
        self.assertNotEqual(self.keychain, first_path)
        self.assertNotEqual(next(c[3] for c in self.calls if c[1] == "create-keychain"),
                            first_password)
        credentials.cleanup(self.env)

    def test_env_file_failure_before_setup_has_no_security_effects(self):
        for path in (self.temp / "missing-env", self.temp):
            with self.assertRaises(credentials.BootstrapError):
                credentials.setup({**self.env, "GITHUB_ENV": str(path)})
        self.run.assert_not_called()
        self.assertFalse(self.root.exists())

    def test_partial_env_publication_is_rolled_back_and_keychain_cleaned(self):
        real_write = os.write

        def partial(fd, data):
            return real_write(fd, data[:19])

        with patch.object(credentials.os, "write", side_effect=partial):
            with self.assertRaisesRegex(credentials.BootstrapError, "publication failed"):
                credentials.setup(self.env)
        self.assert_cleaned()

    def test_env_fsync_failure_rolls_back_after_write(self):
        real_fsync = os.fsync
        failed = False

        def sync(fd):
            nonlocal failed
            if os.fstat(fd).st_ino == self.github_env.stat().st_ino and not failed:
                failed = True
                raise OSError(PASSWORD)
            return real_fsync(fd)

        with patch.object(credentials.os, "fsync", side_effect=sync):
            with self.assertRaises(credentials.BootstrapError):
                credentials.setup(self.env)
        self.assert_cleaned()

    def test_state_write_failure_leaves_no_partial_state_or_keychain(self):
        with patch.object(credentials.os, "fsync", side_effect=OSError(PASSWORD)):
            with self.assertRaises(credentials.BootstrapError):
                credentials.setup(self.env)
        self.assertEqual(len(self.calls), 1)  # Search-list read only.
        self.assertEqual(list(self.root.iterdir()), [])

    def test_symlink_namespace_is_rejected_without_touching_target(self):
        outside = self.temp / "unrelated"
        outside.mkdir(mode=0o700)
        self.root.symlink_to(outside, target_is_directory=True)
        for action in (credentials.setup, credentials.cleanup):
            with self.assertRaises(credentials.BootstrapError):
                action(self.env)
        self.run.assert_not_called()
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlink_and_hardlink_env_file_rejected(self):
        for hardlink in (False, True):
            link = self.temp / "linked-env"
            if hardlink:
                os.link(self.github_env, link)
            else:
                link.symlink_to(self.github_env)
            with self.assertRaises(credentials.BootstrapError):
                credentials.setup({**self.env, "GITHUB_ENV": str(link)})
            link.unlink()
        self.run.assert_not_called()
        self.assertEqual(self.github_env.read_text(), "PREEXISTING=keep\n")

    def test_cleanup_symlink_state_or_keychain_or_directory_never_targets_other_files(self):
        credentials.setup(self.env)
        state = self.root / credentials.STATE
        saved = state.read_bytes()
        outside = self.temp / "unrelated-keep"
        outside.write_text("keep")
        for target in ("state", "keychain", "directory"):
            with self.subTest(target=target):
                before = len(self.calls)
                if target == "state":
                    state.unlink()
                    state.symlink_to(outside)
                elif target == "keychain":
                    self.keychain.unlink()
                    self.keychain.symlink_to(outside)
                else:
                    self.keychain.unlink()
                    self.keychain.parent.rmdir()
                    self.keychain.parent.symlink_to(self.temp, target_is_directory=True)
                with self.assertRaises(credentials.BootstrapError):
                    credentials.cleanup(self.env)
                self.assertEqual(len(self.calls), before)
                self.assertEqual(outside.read_text(), "keep")
                if target == "state":
                    state.unlink()
                    state.write_bytes(saved)
                    state.chmod(0o600)
                elif target == "keychain":
                    self.keychain.unlink()
                    self.keychain.write_text("synthetic")
                else:
                    self.keychain.parent.unlink()
                    self.keychain.parent.mkdir(mode=0o700)
                    self.keychain.write_text("synthetic")
        credentials.cleanup(self.env)

    def test_unsafe_state_permissions_and_forged_unknown_path_refused(self):
        credentials.setup(self.env)
        state = self.root / credentials.STATE
        saved = state.read_text()
        state.chmod(0o644)
        before = len(self.calls)
        with self.assertRaises(credentials.BootstrapError):
            credentials.cleanup(self.env)
        state.chmod(0o600)
        record = json.loads(saved)
        record["keychain"] = ORIGINAL[0]
        state.write_text(json.dumps(record))
        with self.assertRaises(credentials.BootstrapError):
            credentials.cleanup(self.env)
        self.assertEqual(len(self.calls), before)
        state.write_text(saved)
        credentials.cleanup(self.env)

    def test_private_owned_job_files_removed_but_root_siblings_preserved(self):
        credentials.setup(self.env)
        side_file = self.keychain.parent / "platform-dependent-side-file"
        side_file.write_text("synthetic")
        sibling = self.root / "unrelated-sibling"
        sibling.write_text("keep")
        directory = self.keychain.parent
        credentials.cleanup(self.env)
        self.assertFalse(directory.exists())
        self.assertEqual(sibling.read_text(), "keep")

    def test_cleanup_removes_only_owned_keychain_atomic_save_and_sqlite_sidecars(self):
        credentials.setup(self.env)
        names = [credentials.KEYCHAIN + suffix for suffix in
                 (".sb-ec4c4f11-ZpTmCH", "-wal", "-shm", "-journal")]
        for name in names:
            (self.keychain.parent / name).write_bytes(b"synthetic keychain sidecar")
        directory = self.keychain.parent
        credentials.cleanup({"RUNNER_TEMP": str(self.temp)})
        self.assertFalse(directory.exists())
        self.assertFalse((self.root / credentials.STATE).exists())
        self.assertEqual(self.calls[-1],
                         ["security", "list-keychains", "-d", "user", "-s", *ORIGINAL])

    def test_sidecar_symlink_or_nested_directory_is_not_removed(self):
        credentials.setup(self.env)
        outside = self.temp / "unrelated-keep"
        outside.write_text("keep")
        sidecar = self.keychain.parent / (credentials.KEYCHAIN + "-wal")
        sidecar.symlink_to(outside)
        with self.assertRaises(credentials.BootstrapError):
            credentials.cleanup(self.env)
        self.assertEqual(outside.read_text(), "keep")
        sidecar.unlink()
        nested = self.keychain.parent / "unexpected-directory"
        nested.mkdir()
        with self.assertRaises(credentials.BootstrapError):
            credentials.cleanup(self.env)
        self.assertTrue(nested.is_dir())
        nested.rmdir()
        credentials.cleanup(self.env)

    def test_public_cli_never_prints_raw_exception_identity_commands_or_environment(self):
        output = io.StringIO()
        with patch.object(credentials, "setup",
                          side_effect=OSError(f"{PASSWORD} {P8} {IDENTITY}")), \
                redirect_stdout(output), redirect_stderr(output):
            code = credentials.main(["setup"])
        self.assertEqual(code, 1)
        self.assertNotIn("Traceback", output.getvalue())
        for private in (PASSWORD, P8, IDENTITY):
            self.assertNotIn(private, output.getvalue())
        output = io.StringIO()
        with patch.object(credentials, "cleanup"), \
                redirect_stdout(output), redirect_stderr(output):
            self.assertEqual(credentials.main(["cleanup"]), 0)
        self.assertEqual(output.getvalue(), "Signing credential cleanup completed.\n")

    def test_raw_operation_failure_sanitized_for_nonzero_timeout_and_oserror(self):
        for outcome in (
                subprocess.CompletedProcess([PASSWORD], 1, P8, IDENTITY),
                subprocess.TimeoutExpired([PASSWORD], 1, output=P8, stderr=IDENTITY),
                OSError(PASSWORD)):
            with self.subTest(kind=type(outcome).__name__):
                if isinstance(outcome, BaseException):
                    self.run.side_effect = outcome
                else:
                    self.run.side_effect = None
                    self.run.return_value = outcome
                with self.assertRaises(credentials.BootstrapError) as raised:
                    credentials._run(["security", PASSWORD], self.env)
                for private in (PASSWORD, P8, IDENTITY):
                    self.assertNotIn(private, str(raised.exception))
                self.assertTrue(raised.exception.__suppress_context__)


if __name__ == "__main__":
    unittest.main()
