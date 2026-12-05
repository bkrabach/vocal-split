"""Synthetic signing/notary checks. No Mac, accounts, credentials, or network."""
import importlib.util
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("test_signing_helper",
                                            ROOT / "packaging/macos_signing.py")
signing = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signing)
ID = "11111111-2222-4333-8444-555555555555"
OTHER_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
IDENTITY = "Developer ID Application: Synthetic Developer (ABCDEFGHIJ)"
CONFIG = signing.SigningConfig(IDENTITY, "synthetic-private-profile", "/private/keychain")
ENV = {"AMPLIFIER_SIGNING_IDENTITY": IDENTITY,
       "AMPLIFIER_NOTARY_PROFILE": CONFIG.profile,
       "AMPLIFIER_SIGNING_KEYCHAIN": CONFIG.keychain}


def response(status="Accepted", *, ident=ID, code=0):
    return subprocess.CompletedProcess([], code, json.dumps({
        "id": ident, "status": status, "message": "private-account@example.invalid",
        "developerName": "private developer", "logFileUrl": "https://private.invalid"}),
        "private stderr")


class ConfigurationTests(unittest.TestCase):
    def test_fail_closed_before_tools_on_non_mac_or_missing_configuration(self):
        with patch.object(signing, "_run") as run:
            with self.assertRaisesRegex(RuntimeError, "native macOS"):
                signing.configuration(ENV, "Linux")
            for key in ("AMPLIFIER_SIGNING_IDENTITY", "AMPLIFIER_NOTARY_PROFILE"):
                env = dict(ENV)
                del env[key]
                with self.assertRaisesRegex(RuntimeError, key):
                    signing.configuration(env, "Darwin")
            for value in ("-", "Apple Development: Synthetic", "Developer ID Application: ",
                          IDENTITY + "\n"):
                with self.assertRaises(RuntimeError):
                    signing.configuration({**ENV, "AMPLIFIER_SIGNING_IDENTITY": value}, "Darwin")
            run.assert_not_called()

    def test_explicit_identity_keychain_and_tools_checked_without_reading_secrets(self):
        with patch.object(signing.shutil, "which", return_value="/synthetic/tool"), \
                patch.object(signing, "_run", return_value=Mock(stdout=f'1) HASH "{IDENTITY}"')) as run:
            config = signing.configuration(ENV, "Darwin")
        self.assertEqual(config.identity, IDENTITY)
        self.assertEqual(config.profile, CONFIG.profile)
        self.assertEqual(run.call_args_list[2].args[0],
                         ["security", "find-identity", "-v", "-p", "codesigning", CONFIG.keychain])
        self.assertEqual(run.call_args_list[3].args[0],
                         ["security", "find-identity", "-v", "-p", "codesigning"])

    def test_missing_tool_or_private_key_fails(self):
        with patch.object(signing.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "missing"):
                signing.configuration(ENV, "Darwin")
        with patch.object(signing.shutil, "which", return_value="/synthetic/tool"), \
                patch.object(signing, "_run", return_value=Mock(stdout="0 valid identities found")):
            with self.assertRaisesRegex(RuntimeError, "private-key identity"):
                signing.configuration(ENV, "Darwin")

    def test_pyinstaller_must_also_find_identity_on_normal_search_list(self):
        results = [Mock(stdout=""), Mock(stdout=""),
                   Mock(stdout=f'1) HASH "{IDENTITY}"'), Mock(stdout="0 valid identities found")]
        with patch.object(signing.shutil, "which", return_value="/synthetic/tool"), \
                patch.object(signing, "_run", side_effect=results):
            with self.assertRaisesRegex(RuntimeError, "normal Keychain search list"):
                signing.configuration(ENV, "Darwin")

    def test_environment_never_implicitly_enables_signing(self):
        env = {**ENV, "VOCAL_SPLIT_SIGN_MACOS": "1",
               "PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR": "1", "UNCHANGED": "yes"}
        unsigned = signing.pyinstaller_environment(env=env)
        self.assertNotIn("VOCAL_SPLIT_SIGN_MACOS", unsigned)
        self.assertNotIn("PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR", unsigned)
        self.assertEqual(unsigned["UNCHANGED"], "yes")
        signed = signing.pyinstaller_environment(CONFIG, env)
        self.assertEqual(signed["VOCAL_SPLIT_SIGN_MACOS"], "1")
        self.assertEqual(signed["PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR"], "1")
        self.assertEqual(signed["AMPLIFIER_SIGNING_IDENTITY"], IDENTITY)
        self.assertEqual(env["VOCAL_SPLIT_SIGN_MACOS"], "1")

    def test_command_failure_does_not_expose_arguments_or_raw_output(self):
        with patch.object(signing.subprocess, "run", return_value=response(code=1)):
            with self.assertRaises(RuntimeError) as raised:
                signing._run(["xcrun", CONFIG.profile, CONFIG.keychain])
        self.assertNotIn(CONFIG.profile, str(raised.exception))
        self.assertNotIn(CONFIG.keychain, str(raised.exception))
        self.assertNotIn("private", str(raised.exception))

    def test_requirement_is_literal_source_not_a_filename(self):
        # codesign -R treats a plain string as a path; "=" selects source text.
        self.assertTrue(signing.DEVELOPER_ID_REQUIREMENT.startswith("=anchor apple generic"))

    def test_public_codesign_failure_reason_never_includes_raw_identity_or_path(self):
        result = subprocess.CompletedProcess([], 2, "",
            f"{CONFIG.keychain}: no such file or directory\n{IDENTITY}\nprivate-account@example.invalid")
        with patch.object(signing.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "exit 2") as raised:
                signing._run(["codesign", "--verify", CONFIG.keychain])
        message = str(raised.exception)
        self.assertIn("no such file or directory", message)
        self.assertNotIn(CONFIG.keychain, message)
        self.assertNotIn(IDENTITY, message)
        self.assertNotIn("private-account", message)


class SpecTests(unittest.TestCase):
    def execute_spec(self, env, platform="darwin"):
        hooks = types.ModuleType("PyInstaller.utils.hooks")
        hooks.collect_all = lambda _: ([], [], [])
        hooks.collect_submodules = lambda _: []
        exe = Mock()
        globals_ = {"SPECPATH": "/synthetic/stage", "Analysis": Mock(return_value=Mock(
            pure=[], scripts=[], binaries=[], datas=[])), "PYZ": Mock(), "EXE": exe,
            "COLLECT": Mock(), "BUNDLE": Mock()}
        with patch.dict(sys.modules, {"PyInstaller": types.ModuleType("PyInstaller"),
                                     "PyInstaller.utils": types.ModuleType("PyInstaller.utils"),
                                     "PyInstaller.utils.hooks": hooks}), \
                patch.dict("os.environ", env, clear=True), patch.object(sys, "platform", platform):
            exec(compile((ROOT / "packaging/vocal-split.spec").read_text(),
                         "vocal-split.spec", "exec"), globals_)
        return exe

    def test_unsigned_spec_ignores_ambient_identity(self):
        exe = self.execute_spec(ENV)
        self.assertIsNone(exe.call_args.kwargs["codesign_identity"])
        self.assertIsNone(exe.call_args.kwargs["entitlements_file"])

    def test_explicit_signed_spec_signs_python_payload_without_extra_entitlements(self):
        exe = self.execute_spec(signing.pyinstaller_environment(CONFIG, {}))
        self.assertEqual(exe.call_args.kwargs["codesign_identity"], IDENTITY)
        self.assertIsNone(exe.call_args.kwargs["entitlements_file"])

    def test_spec_rejects_invalid_signing_mode(self):
        for env, platform in (({"VOCAL_SPLIT_SIGN_MACOS": "1"}, "darwin"),
                              (signing.pyinstaller_environment(CONFIG, {}), "win32"),
                              ({**ENV, "VOCAL_SPLIT_SIGN_MACOS": "1"}, "darwin")):
            with self.assertRaises(RuntimeError):
                self.execute_spec(env, platform)


class NotarizationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.artifact = self.root / "public-app.zip"
        self.artifact.write_bytes(b"synthetic signed artifact")
        self.receipt = self.root / "public-notary.json"

    def saved(self):
        return json.loads(self.receipt.read_text())

    def test_submit_intent_and_id_durable_before_wait_then_only_public_receipt_fields(self):
        commands = []

        def runner(args, **kwargs):
            commands.append(args)
            record = self.saved()
            if args[2] == "submit":
                self.assertEqual(record["state"], "submitting")
                self.assertNotIn("submission_id", record)
                self.assertNotIn("--wait", args)
                return response("In Progress")
            self.assertEqual(record["submission_id"], ID)
            self.assertEqual(args[3], ID)
            return response("In Progress" if len(commands) == 2 else "Accepted")

        with patch.object(signing.subprocess, "run", side_effect=runner):
            result = signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.assertEqual([c[2] for c in commands], ["submit", "info", "wait", "info"])
        for command in commands:
            self.assertEqual(command[command.index("--keychain") + 1], CONFIG.keychain)
        self.assertEqual(result["state"], "accepted")
        self.assertEqual(result["submitted_sha256"], signing._sha256(self.artifact))
        self.assertEqual(set(result), {"file", "submitted_sha256", "created_at", "updated_at",
                                       "state", "submission_id", "status"})
        self.assertNotIn("private", self.receipt.read_text())
        self.assertEqual(result["file"], self.artifact.name)

    def test_wait_timeout_reconciles_same_id_without_resubmission(self):
        with patch.object(signing.subprocess, "run", side_effect=[
                response("In Progress"), response("In Progress"),
                subprocess.TimeoutExpired(["private"], 1)]):
            with self.assertRaisesRegex(RuntimeError, ID):
                signing.notarize_file(self.artifact, self.receipt, CONFIG, wait_seconds=1)
        self.assertEqual(self.saved()["state"], "unknown")
        with patch.object(signing.subprocess, "run", return_value=response()) as run:
            signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][2:4], ["info", ID])
        self.assertEqual(run.call_args.args[0][run.call_args.args[0].index("--keychain") + 1], CONFIG.keychain)

    def test_explicit_notary_keychain_and_default_profile(self):
        for chain in (None, "/private/separate-notary.keychain-db"):
            self.receipt.unlink(missing_ok=True)
            config = signing.SigningConfig(IDENTITY, CONFIG.profile, notary_keychain=chain)
            with patch.object(signing.subprocess, "run", side_effect=[response(), response()]) as run:
                signing.notarize_file(self.artifact, self.receipt, config)
            for call in run.call_args_list:
                command = call.args[0]
                if chain is None:
                    self.assertNotIn("--keychain", command)
                else:
                    self.assertEqual(command[command.index("--keychain") + 1], chain)

    def test_submit_response_needs_only_public_id_before_authoritative_info(self):
        initial = subprocess.CompletedProcess([], 0, json.dumps({
            "id": ID, "message": "Submission accepted for upload", "path": "/private/file"}), "")
        with patch.object(signing.subprocess, "run", side_effect=[initial, response()]) as run:
            signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.assertEqual([call.args[0][2] for call in run.call_args_list], ["submit", "info"])
        self.assertEqual(self.saved()["state"], "accepted")
        with patch.object(signing.subprocess, "run", return_value=response()) as run:
            signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][2], "info")

    def test_unknown_submit_without_id_never_replayed(self):
        for outcome in (subprocess.TimeoutExpired(["private"], 1),
                        subprocess.CompletedProcess([], 0, "invalid JSON private account", ""),
                        subprocess.CompletedProcess([], 0, '{"status": []}', "")):
            self.receipt.unlink(missing_ok=True)
            with patch.object(signing.subprocess, "run", side_effect=[outcome]) as run:
                with self.assertRaisesRegex(RuntimeError, "do not resubmit"):
                    signing.notarize_file(self.artifact, self.receipt, CONFIG)
                self.assertEqual(run.call_count, 1)
            self.assertEqual(self.saved()["state"], "unknown")
            with patch.object(signing.subprocess, "run") as run:
                with self.assertRaisesRegex(RuntimeError, "No submission ID"):
                    signing.notarize_file(self.artifact, self.receipt, CONFIG)
                run.assert_not_called()

    def test_nonzero_submit_with_id_preserves_id_for_reconciliation(self):
        with patch.object(signing.subprocess, "run", return_value=response(code=1)):
            with self.assertRaisesRegex(RuntimeError, ID):
                signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.assertEqual(self.saved()["submission_id"], ID)
        with patch.object(signing.subprocess, "run", return_value=response()) as run:
            signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.assertEqual(run.call_args.args[0][2], "info")

    def test_malformed_or_mismatched_info_is_unknown(self):
        for second in (response(ident=OTHER_ID),
                       subprocess.CompletedProcess([], 0, "not json", "")):
            self.receipt.unlink(missing_ok=True)
            with patch.object(signing.subprocess, "run", side_effect=[response(), second]):
                with self.assertRaisesRegex(RuntimeError, "unknown"):
                    signing.notarize_file(self.artifact, self.receipt, CONFIG)
            self.assertEqual(self.saved()["submission_id"], ID)
            self.assertEqual(self.saved()["state"], "unknown")

    def test_rejection_is_terminal_and_sanitized_even_on_nonzero_exit(self):
        for code in (0, 1):
            self.receipt.unlink(missing_ok=True)
            with patch.object(signing.subprocess, "run", side_effect=[
                    response("In Progress"), response("Invalid", code=code)]):
                with self.assertRaisesRegex(RuntimeError, "rejected") as raised:
                    signing.notarize_file(self.artifact, self.receipt, CONFIG)
            self.assertNotIn("private", str(raised.exception))
            self.assertEqual(self.saved()["state"], "rejected")
            with patch.object(signing.subprocess, "run") as run:
                with self.assertRaisesRegex(RuntimeError, "rejected"):
                    signing.notarize_file(self.artifact, self.receipt, CONFIG)
                run.assert_not_called()

    def test_exact_file_hash_required_for_reconciliation(self):
        with patch.object(signing.subprocess, "run", return_value=response()):
            signing.notarize_file(self.artifact, self.receipt, CONFIG)
        self.artifact.write_bytes(b"changed")
        with patch.object(signing.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "exact artifact"):
                signing.notarize_file(self.artifact, self.receipt, CONFIG)
            run.assert_not_called()

    def test_corrupt_receipt_never_resubmits(self):
        self.receipt.write_text("{")
        with patch.object(signing.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "Unreadable"):
                signing.notarize_file(self.artifact, self.receipt, CONFIG)
            run.assert_not_called()

    def test_preexisting_intent_without_id_never_submits(self):
        signing._save(self.receipt, {"file": self.artifact.name,
                                    "submitted_sha256": signing._sha256(self.artifact),
                                    "state": "submitting"}, exclusive=True)
        with patch.object(signing.subprocess, "run") as run:
            with self.assertRaisesRegex(RuntimeError, "No submission ID"):
                signing.notarize_file(self.artifact, self.receipt, CONFIG)
            run.assert_not_called()


class CommandOrderingTests(unittest.TestCase):
    def test_outer_app_sign_does_not_rewrite_vendor_or_add_entitlements(self):
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder) / "Vocal Split.app"
            vendor = app / "Contents/Frameworks/vocal_split/vendor/bin"
            vendor.mkdir(parents=True)
            binary = vendor / "codex"
            binary.write_bytes(b"upstream signed bytes and JIT entitlements")
            before = signing._sha256(binary)
            with patch.object(signing, "_run") as run:
                signing.sign_app(app, CONFIG)
            commands = [call.args[0] for call in run.call_args_list]
            self.assertEqual(len(commands), 2)
            self.assertIn("--timestamp", commands[0])
            self.assertLess(commands[0].index("--sign"), commands[0].index("--options"))
            self.assertEqual(commands[0][commands[0].index("--options") + 1], "runtime")
            self.assertEqual(commands[0][-1], str(app))
            self.assertNotIn("--deep", commands[0])
            self.assertNotIn("--entitlements", commands[0])
            self.assertEqual(commands[0][commands[0].index("--keychain") + 1], CONFIG.keychain)
            self.assertIn("--deep", commands[1])
            self.assertIn("--strict", commands[1])
            self.assertIn(signing.DEVELOPER_ID_REQUIREMENT, commands[1])
            self.assertEqual(signing._sha256(binary), before)

    def test_app_archive_acceptance_precedes_staple_and_gatekeeper(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            events = []
            with patch.object(signing, "_run", side_effect=lambda cmd, **kw: events.append(cmd)), \
                    patch.object(signing, "notarize_file",
                                 side_effect=lambda *args: events.append(["accepted", str(args[0])])):
                signing.notarize_app(root / "Vocal Split.app", root, CONFIG)
            self.assertEqual(events[0][:5], ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent"])
            self.assertEqual(events[1][0], "accepted")
            self.assertEqual(events[2][:3], ["xcrun", "stapler", "staple"])
            self.assertEqual(events[3][:4], ["codesign", "--verify", "--deep", "--strict"])
            self.assertEqual(events[4][:3], ["xcrun", "stapler", "validate"])
            self.assertEqual(events[5][:5], ["spctl", "--assess", "--type", "execute",
                                           str(root / "Vocal Split.app")])

    def test_no_stapling_after_rejected_notarization(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(signing, "_run") as run, \
                patch.object(signing, "notarize_file", side_effect=RuntimeError("rejected")):
            with self.assertRaisesRegex(RuntimeError, "rejected"):
                signing.notarize_app(Path(folder) / "app", folder, CONFIG)
            self.assertEqual(run.call_count, 1)  # ditto only

    def test_dmg_sign_acceptance_stapling_and_primary_signature_assessment(self):
        events = []
        with patch.object(signing, "_run", side_effect=lambda cmd, **kw: events.append(cmd)), \
                patch.object(signing, "notarize_file",
                             side_effect=lambda *args: events.append(["accepted", str(args[0])])):
            signing.sign_and_notarize_dmg(Path("/public/app.dmg"), Path("/public"), CONFIG)
        self.assertEqual(events[0][0], "codesign")
        self.assertIn("--sign", events[0])
        self.assertNotIn("--deep", events[0])
        self.assertEqual(events[1][:3], ["codesign", "--verify", "--strict"])
        self.assertEqual(events[2][0], "accepted")
        self.assertEqual(events[3][:3], ["xcrun", "stapler", "staple"])
        self.assertEqual(events[4][:3], ["xcrun", "stapler", "validate"])
        self.assertEqual(events[5], ["spctl", "--assess", "--type", "open", "--context",
                                    "context:primary-signature", "/public/app.dmg"])


class BuildIntegrationTests(unittest.TestCase):
    """Run builder orchestration with fake inputs/processes, not a native build."""

    def setUp(self):
        self.builder = runpy.run_path(str(ROOT / "packaging/build.py"))
        self.globals = self.builder["build"].__globals__
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.output = Path(self.folder.name) / "output"
        self.events = []

    def synthetic_build(self, *, signed=True, mutate_vendor=False, reject_dmg=False):
        target = "macos-aarch64"
        asset = json.loads((ROOT / "packaging/codex-assets.json").read_text())["assets"][target]
        self.stage = None
        self.pyinstaller_env = None

        def source(stage):
            self.stage = stage
            (stage / "vocal_split").mkdir()
            return {"synthetic-source.py": "synthetic-hash"}

        def download(url, sha, destination, **kwargs):
            # Sparse synthetic input meets the manifest's stat check; no download.
            with Path(destination).open("xb") as stream:
                stream.truncate(asset["size"] if Path(destination).name == "codex-download" else 1)

        def extract(archive, vendor, target):
            (vendor / "bin").mkdir()
            (vendor / "bin/codex").write_bytes(b"upstream signed executable")
            (vendor / "codex").symlink_to("bin/codex")
            return vendor / "codex"

        def sign_app(app, config):
            self.events.append("sign-app")
            if mutate_vendor:
                (app / "Contents/Frameworks/vocal_split/vendor/bin/codex").write_bytes(b"modified")

        def notarize_dmg(*args):
            self.events.append("notarize-dmg")
            if reject_dmg:
                raise RuntimeError("synthetic Apple rejection")

        helper = types.SimpleNamespace(
            configuration=Mock(return_value=CONFIG),
            pyinstaller_environment=signing.pyinstaller_environment,
            sign_app=Mock(side_effect=sign_app),
            notarize_app=Mock(side_effect=lambda *args: self.events.append("notarize-app")),
            sign_and_notarize_dmg=Mock(side_effect=notarize_dmg),
            verify_installed_app=Mock(side_effect=lambda *args: self.events.append("verify-installed")),
        )

        def runner(args, **kwargs):
            if "PyInstaller" in args:
                self.events.append("pyinstaller")
                self.pyinstaller_env = kwargs["env"]
                app = self.stage / "dist/Vocal Split.app"
                (app / "Contents/Frameworks/vocal_split").mkdir(parents=True)
                (app / "Contents/MacOS").mkdir()
                (app / "Contents/MacOS/Vocal Split").write_bytes(b"synthetic launcher")
            elif args[:2] == ["hdiutil", "create"]:
                self.events.append("create-dmg")
                Path(args[-1]).write_bytes(b"synthetic DMG")
            elif args[:2] == ["hdiutil", "attach"]:
                self.events.append("attach-dmg")
                mounted = Path(args[args.index("-mountpoint") + 1])
                shutil.copytree(self.stage / "dmg-payload/Vocal Split.app",
                                mounted / "Vocal Split.app", symlinks=True)
            elif args[:2] == ["hdiutil", "detach"]:
                self.events.append("detach-dmg")
            elif "check_native.py" in str(args[1]):
                self.events.append("installed-test" if "installed-native-tests" in str(args[-1])
                                   else "native-test")
            elif args[:3] == ["codesign", "--force", "--sign"]:
                self.events.append("ad-hoc-sign")
            return subprocess.CompletedProcess(args, 0)

        replacements = {"signing_support": Mock(return_value=helper),
                        "native_target": Mock(return_value=target),
                        "stage_source": source, "download": download, "extract_codex": extract,
                        "third_party_notices": Mock(), "smoke_codex": Mock(return_value="0.174.0")}
        with patch.dict(self.globals, replacements), \
                patch.object(subprocess, "run", side_effect=runner), \
                patch.object(subprocess, "check_output", return_value="a" * 40), \
                patch.object(self.globals["metadata"], "version", return_value="6.22.3"), \
                patch.dict("os.environ", {**ENV, "VOCAL_SPLIT_SIGN_MACOS": "1"}, clear=True):
            self.builder["build"](self.output, sign_macos=signed)
        return helper

    def test_signed_build_orders_verified_stapled_app_before_dmg_and_tests_final_installed_payload(self):
        self.synthetic_build()
        self.assertEqual(self.events, [
            "pyinstaller", "sign-app", "notarize-app", "native-test", "create-dmg",
            "notarize-dmg", "attach-dmg", "verify-installed", "installed-test", "detach-dmg"])
        manifest = json.loads((self.output / "build-manifest.json").read_text())
        self.assertEqual(manifest["signing"], "developer-id")
        self.assertTrue(manifest["notarized"])
        self.assertFalse(manifest["account_or_provider_tested"])
        self.assertEqual(self.pyinstaller_env["VOCAL_SPLIT_SIGN_MACOS"], "1")
        self.assertEqual(self.pyinstaller_env["PYINSTALLER_STRICT_BUNDLE_CODESIGN_ERROR"], "1")
        build_info = (self.output / "BUILD-INFO.txt").read_text()
        self.assertIn("notarization requested", build_info)
        self.assertNotIn("Unsigned development build", build_info)

    def test_unsigned_build_keeps_ad_hoc_checks_and_never_uses_ambient_identity(self):
        helper = self.synthetic_build(signed=False)
        helper.configuration.assert_not_called()
        helper.sign_app.assert_not_called()
        helper.notarize_app.assert_not_called()
        helper.sign_and_notarize_dmg.assert_not_called()
        self.assertIn("ad-hoc-sign", self.events)
        self.assertIn("installed-test", self.events)
        self.assertNotIn("VOCAL_SPLIT_SIGN_MACOS", self.pyinstaller_env)
        manifest = json.loads((self.output / "build-manifest.json").read_text())
        self.assertEqual(manifest["signing"], "ad-hoc")
        self.assertFalse(manifest["notarized"])

    def test_vendor_mutation_during_signing_fails_before_native_test_or_dmg(self):
        with self.assertRaisesRegex(RuntimeError, "modified upstream Codex"):
            self.synthetic_build(mutate_vendor=True)
        self.assertNotIn("notarize-app", self.events)
        self.assertNotIn("native-test", self.events)
        self.assertNotIn("create-dmg", self.events)
        self.assertFalse((self.output / "build-manifest.json").exists())

    def test_rejected_dmg_never_writes_success_manifest_or_installs(self):
        with self.assertRaisesRegex(RuntimeError, "Apple rejection"):
            self.synthetic_build(reject_dmg=True)
        self.assertNotIn("attach-dmg", self.events)
        self.assertFalse((self.output / "build-manifest.json").exists())

    def test_configuration_failure_precedes_output_creation_and_download(self):
        helper = Mock()
        helper.configuration.side_effect = RuntimeError("missing explicit notary profile")
        download = Mock()
        with patch.dict(self.globals, {"signing_support": Mock(return_value=helper),
                                      "download": download}):
            with self.assertRaisesRegex(RuntimeError, "notary profile"):
                self.builder["build"](self.output, sign_macos=True)
        download.assert_not_called()
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()