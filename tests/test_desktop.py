"""Launcher tests are synthetic: no browser, account, provider, or private home."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from vocal_split import desktop


class PathsTests(unittest.TestCase):
    def test_native_data_paths(self):
        self.assertEqual(desktop.data_directory("darwin", {}, "/users/test"),
                         Path("/users/test/Library/Application Support/Vocal Split"))
        self.assertEqual(desktop.data_directory("win32", {"LOCALAPPDATA": "/users/test/local"}, "/unused"),
                         Path("/users/test/local/VocalSplit"))
        absolute_data = str(Path(tempfile.gettempdir()).resolve() / "synthetic-data")
        self.assertEqual(desktop.data_directory("linux", {"XDG_DATA_HOME": absolute_data}, "/unused"),
                         Path(absolute_data) / "vocal-split")
        self.assertEqual(desktop.data_directory("linux", {"XDG_DATA_HOME": "relative"}, "/users/test"),
                         Path("/users/test/.local/share/vocal-split"))

    def test_codex_is_package_relative_not_cwd(self):
        self.assertEqual(desktop.codex_binary().parent, Path(desktop.__file__).resolve().parent / "vendor")


class LockTests(unittest.TestCase):
    def test_exclusive_and_reusable_after_release(self):
        with tempfile.TemporaryDirectory() as folder:
            a, b = desktop.InstanceLock(folder), desktop.InstanceLock(folder)
            a.acquire()
            try:
                with self.assertRaises(desktop.AlreadyRunning):
                    b.acquire()
            finally:
                a.release()
            b.acquire()
            b.release()
            b.release()
            self.assertTrue((Path(folder) / "desktop.lock").exists())

    def test_lock_released_on_process_exit(self):
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, "-c",
                            "from vocal_split.desktop import InstanceLock;"
                            "import sys; lock=InstanceLock(sys.argv[1]); lock.acquire()",
                            folder], check=True, timeout=10)
            lock = desktop.InstanceLock(folder)
            lock.acquire()
            lock.release()


class SessionTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "Windows DACL boundary")
    def test_windows_capture_has_only_current_user_protected_acl(self):
        import csv
        from vocal_split.capture import Capture
        with tempfile.TemporaryDirectory() as folder:
            parent = Path(folder) / "review"
            path = parent / "review.sqlite3"
            with Capture(path) as capture:
                capture.new_session("test")
            # Inspect effective security descriptors, not chmod's DOS flags.
            output = subprocess.check_output(["whoami", "/user", "/fo", "csv", "/nh"],
                                             text=True, timeout=10)
            sid = next(csv.reader(output.strip().splitlines()))[-1]
            for index, target in enumerate((parent, path)):
                receipt = Path(folder) / f"acl-{index}.txt"
                subprocess.run(["icacls", str(target), "/save", str(receipt), "/q"],
                               check=True, stdout=subprocess.DEVNULL, timeout=10)
                descriptor = receipt.read_bytes().decode("utf-16-le").lstrip("\ufeff")
                self.assertIn("D:P", descriptor)
                self.assertEqual(descriptor.count("(A;"), 1, descriptor)
                # SDDL serializes the machine's RID-500 account as LA, even
                # when the ACL was set and checked with its full token SID.
                trustee = "LA" if sid.endswith("-500") else sid
                self.assertIn(f";FA;;;{trustee})", descriptor)

    def test_backend_binding_and_owned_cleanup(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"app":"vocal-split","status":"ok"}')

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.origin = f"http://127.0.0.1:{server.server_address[1]}"
        server.access = "synthetic-capability"
        factory = Mock(return_value=server)
        with tempfile.TemporaryDirectory() as folder:
            session = desktop.DesktopSession(folder, factory)
            try:
                session.start()
                thread = session.thread
                args, kwargs = factory.call_args
                self.assertEqual(args[0], ("127.0.0.1", 0))
                self.assertEqual(kwargs["agent_backend"], "codex")
                self.assertEqual(kwargs["codex_home"], Path(folder).resolve() / "codex")
                self.assertEqual(kwargs["codex_binary"], desktop.codex_binary())
                with patch.object(desktop.webbrowser, "open", return_value=True) as opened:
                    self.assertTrue(session.open_workspace())
                    self.assertIn("access=synthetic-capability", opened.call_args.args[0])
            finally:
                session.close()
            session.close()
            self.assertFalse(thread.is_alive())
            self.assertTrue(server.socket.fileno() < 0)
            lock = desktop.InstanceLock(folder)
            lock.acquire()
            lock.release()

    def test_startup_failure_releases_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            session = desktop.DesktopSession(folder, Mock(side_effect=RuntimeError("synthetic")))
            with self.assertRaises(RuntimeError):
                session.start()
            lock = desktop.InstanceLock(folder)
            lock.acquire()
            lock.release()

    def test_bootstrap_url_encodes_capability(self):
        session = desktop.DesktopSession("/unused")
        session.server = Mock(origin="http://127.0.0.1:1", access="a+b/?")
        self.assertEqual(session.workspace_url, "http://127.0.0.1:1/?access=a%2Bb%2F%3F")

    def test_windowed_result_and_failure_do_not_leak_exception(self):
        with tempfile.TemporaryDirectory() as folder:
            result = Path(folder) / "result.json"
            with patch.object(desktop, "self_test", side_effect=RuntimeError("private-token")), \
                    patch.object(desktop.sys, "stdout", None):
                self.assertEqual(desktop.main(["--self-test", "--result", str(result)]), 1)
            observed = result.read_text()
            self.assertNotIn("private-token", observed)
            self.assertEqual(json.loads(observed)["error_type"], "RuntimeError")

    def test_offline_self_test_with_real_http_static_and_manual_tools(self):
        from vocal_split.server import AppServer

        def synthetic_backend_factory(*args, **kwargs):
            # Exercise the actual packaged web server, but use its existing
            # offline backend on the pre-integration source revision. No
            # server/auth implementation is changed by this test adapter.
            self.assertEqual(kwargs["agent_backend"], "codex")
            from vocal_split.domain import Invalid
            server = AppServer(*args)
            server.agent.process = None
            server.agent.status = Mock(return_value={"available": False, "chat_available": False})
            server.agent.chat = Mock(side_effect=Invalid("Synthetic offline chat block"))
            return server

        result = desktop.self_test(synthetic_backend_factory)
        self.assertTrue(result["manual_edit"])
        self.assertTrue(result["auth_boundary"])
        self.assertFalse(result["chatgpt_login_tested"])
        self.assertTrue(result["chat_blocked_before_process"])


class PackagingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import runpy
        cls.builder = runpy.run_path(str(Path(__file__).resolve().parents[1] / "packaging/build.py"))

    def test_target_rejects_cross_build_and_unknown_arch(self):
        select = self.builder["native_target"]
        self.assertEqual(select("Windows", "AMD64"), "windows-x86_64")
        self.assertEqual(select("Darwin", "arm64"), "macos-aarch64")
        self.assertEqual(select("Darwin", "x86_64"), "macos-x86_64")
        for pair in (("Linux", "aarch64"), ("Windows", "arm64"), ("Darwin", "mips")):
            with self.assertRaises(RuntimeError):
                select(*pair)

    def test_windows_layout_adaptation_keeps_binary_bytes_and_notices(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bin").mkdir()
            (root / "codex-resources/voice").mkdir(parents=True)
            for name in ("codex.exe", "codex-code-mode-host.exe"):
                (root / "bin" / name).write_bytes(b"synthetic binary")
            for name in ("codex-command-runner.exe", "codex-windows-sandbox-setup.exe"):
                (root / "codex-resources" / name).write_bytes(b"synthetic helper")
            (root / "codex-package.json").write_text(json.dumps(
                {"entrypoint": "bin/codex.exe", "layoutVersion": 1}))
            (root / "codex-resources/voice/manifest.json").write_text(json.dumps(
                {"sha256": {"bin/codex.exe": "synthetic-hash"}}))
            self.builder["adapt_entrypoint"](root, "windows-x86_64")
            self.assertEqual((root / "codex.exe").read_bytes(), (root / "bin/codex.exe").read_bytes())
            self.assertEqual(json.loads((root / "codex-package.json").read_text())["entrypoint"],
                             "codex.exe")
            self.assertEqual(json.loads((root / "codex-resources/voice/manifest.json").read_text())[
                "sha256"]["codex.exe"], "synthetic-hash")

    @unittest.skipIf(sys.platform == "win32", "Windows symlinks need extra privileges")
    def test_mac_layout_alias_resolves_to_supported_bin_layout(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "bin").mkdir()
            (root / "bin/codex").write_bytes(b"synthetic")
            self.builder["adapt_entrypoint"](root, "macos-aarch64")
            self.assertTrue((root / "codex").is_symlink())
            self.assertEqual((root / "codex").resolve(), (root / "bin/codex").resolve())

    def test_binary_architecture_rejects_mismatch(self):
        import struct
        with tempfile.TemporaryDirectory() as folder:
            binary = Path(folder) / "synthetic-mach-o"
            header = b"\xcf\xfa\xed\xfe" + struct.pack("<I", 0x0100000C) + bytes(56)
            binary.write_bytes(header)
            self.builder["verify_binary_arch"](binary, "macos-aarch64")
            with self.assertRaises(RuntimeError):
                self.builder["verify_binary_arch"](binary, "macos-x86_64")

    def test_archive_traversal_refused_before_extract(self):
        import io
        import tarfile
        with tempfile.TemporaryDirectory() as folder:
            archive_path = Path(folder) / "synthetic.tar.gz"
            with tarfile.open(archive_path, "w:gz") as archive:
                member = tarfile.TarInfo("../escaped")
                member.size = 1
                archive.addfile(member, io.BytesIO(b"x"))
            with self.assertRaises(RuntimeError):
                self.builder["extract_codex"](archive_path, Path(folder) / "output", "macos-aarch64")
            self.assertFalse((Path(folder) / "escaped").exists())

    def test_pinned_assets_have_strong_hashes(self):
        manifest = json.loads((Path(__file__).resolve().parents[1] /
                               "packaging/codex-assets.json").read_text())
        self.assertEqual(set(manifest["assets"]), {"windows-x86_64", "macos-aarch64", "macos-x86_64"})
        for asset in manifest["assets"].values():
            self.assertRegex(asset["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(asset["url"].startswith(
                "https://github.com/openai/codex/releases/download/rust-v0.174.0/"))


if __name__ == "__main__":
    unittest.main()