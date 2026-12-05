"""Synthetic native sign-in handoff: no real OAuth, provider, browser or keyring."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import test_codex_agent as fixtures
from vocal_split import codex_agent, desktop
from vocal_split.capture import Capture
from vocal_split.codex_agent import CodexAgent, SECURITY_BLOCK
from vocal_split.domain import Invalid
from vocal_split.server import AppServer, Handler


class NativeLoginTests(fixtures.FixtureMixin, unittest.TestCase):
    def test_fixture_dispatch_matches_resolved_paths_and_reaps_real_child(self):
        root, home, workspace, binary = self.make_fixture(signed_in=False)
        # Equivalent spelling exercises the path normalization used for
        # Windows long/short temp aliases without requiring a real account.
        alias = workspace / ".." / binary.name
        process = subprocess.Popen([str(alias)], stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env={**fixtures.os.environ, "CODEX_HOME": str(home)})
        try:
            process.communicate(timeout=5)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=5)
        self.assertEqual(process.returncode, 0)
        self.assertIn(process, self.fixture_processes)
        self.assertEqual(len(self.records(home, "launch")), 1)
        self.assert_reaped(home)

    def agent_with_opener(self, opener=None, capture=None, **scenario):
        root, home, workspace, binary = self.make_fixture(signed_in=False, **scenario)
        agent = CodexAgent(binary, home, workspace, Mock(), capture=capture, auth_opener=opener)
        self.addCleanup(agent.close)
        return agent, home

    def test_fresh_browser_login_opens_once_not_on_duplicate_poll_or_status(self):
        opener = Mock(return_value=True)
        agent, home = self.agent_with_opener(opener)
        agent.status()
        agent.account()
        opener.assert_not_called()
        login = agent.login()["login"]
        self.assertIs(login["browser_opened"], True)
        self.assertEqual(login["browser_open_status"], "opened")
        opener.assert_called_once_with(login["auth_url"])
        self.assertEqual(agent.login("device")["login"], login)
        self.assertEqual(agent.account()["login"], login)
        agent.status()
        opener.assert_called_once()
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)
        self.assertFalse(agent.status()["chat_available"])
        self.assertFalse(agent.status()["verified"])
        self.assertEqual(agent.status()["account_request_timeout_ms"], 130_000)

    def test_device_login_keeps_visible_code_and_opens_only_once(self):
        opener = Mock(return_value=True)
        agent, _ = self.agent_with_opener(opener)
        login = agent.login("device")["login"]
        self.assertEqual(login["user_code"], "ABCD-EFGH")
        self.assertIs(login["browser_opened"], True)
        opener.assert_called_once_with(login["auth_url"])
        agent.account()
        agent.login("device")
        opener.assert_called_once()

    def test_no_native_opener_preserves_manual_link(self):
        agent, _ = self.agent_with_opener()
        login = agent.login()["login"]
        self.assertEqual(login["status"], "pending")
        self.assertTrue(login["auth_url"].startswith("https://auth.openai.com/"))
        self.assertNotIn("browser_opened", login)

    def test_false_or_raising_browser_preserves_manual_handoff_without_retry(self):
        for raises in (False, True):
            with self.subTest(raises=raises):
                opener = Mock(side_effect=RuntimeError("private-os-error-canary")) if raises else Mock(return_value=False)
                agent, home = self.agent_with_opener(opener)
                login = agent.login()["login"]
                self.assertIs(login["browser_opened"], False)
                self.assertEqual(login["browser_open_status"], "not_opened")
                self.assertEqual(login["status"], "pending")
                self.assertIn("auth_url", login)
                self.assertEqual(agent.account()["login"], login)
                self.assertEqual(agent.login()["login"], login)
                opener.assert_called_once()
                self.assertEqual(len(self.requests(home, "account/login/start")), 1)
                self.assertNotIn("private-os-error-canary", json.dumps(agent._snapshot()))

    def test_untrusted_url_never_reaches_browser_or_response(self):
        opener = Mock()
        agent, home = self.agent_with_opener(opener, auth_url="https://attacker.invalid/private-canary")
        with self.assertRaises(Invalid):
            agent.login()
        opener.assert_not_called()
        self.assertEqual(agent.status()["auth_phase"], "unknown")
        self.assertNotIn("private-canary", json.dumps(agent._snapshot()))
        with self.assertRaisesRegex(Invalid, "unconfirmed"):
            agent.login()
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)

    def test_missing_login_id_never_opens_even_official_url(self):
        opener = Mock()
        agent, _ = self.agent_with_opener(opener)
        with patch.object(agent, "_start"), patch.object(agent, "_rpc", return_value={
                "type": "chatgpt", "authUrl": "https://auth.openai.com/oauth/authorize"}):
            with self.assertRaises(Invalid):
                agent.login()
        opener.assert_not_called()

    def test_terminal_notification_before_handoff_suppresses_opener(self):
        for success in (True, False):
            with self.subTest(success=success):
                opener = Mock()
                agent, _ = self.agent_with_opener(opener)
                def rpc(method, params):
                    self.assertEqual(method, "account/login/start")
                    agent._notification("account/login/completed",
                                        {"loginId": "fixture", "success": success,
                                         "error": "private-provider-error-canary"})
                    return {"type": "chatgpt", "loginId": "fixture",
                            "authUrl": "https://auth.openai.com/oauth/authorize"}
                with patch.object(agent, "_start"), patch.object(agent, "_rpc", side_effect=rpc):
                    snapshot = agent.login()
                opener.assert_not_called()
                self.assertEqual(snapshot["login"]["status"], "completed" if success else "failed")
                self.assertNotIn("auth_url", snapshot["login"])
                self.assertNotIn("private-provider-error-canary", json.dumps(snapshot))

    def test_terminal_event_during_browser_open_cannot_resurrect_handoff(self):
        for success in (True, False):
            with self.subTest(success=success):
                entered, release = threading.Event(), threading.Event()
                def opener(url):
                    entered.set()
                    if not release.wait(3):
                        raise AssertionError("test did not release browser")
                    return True
                agent, _ = self.agent_with_opener(opener)
                with ThreadPoolExecutor(max_workers=1) as pool:
                    signing_in = pool.submit(agent.login)
                    try:
                        self.assertTrue(entered.wait(3))
                        # A notification takes _state on this different thread.
                        # This would block if browser OS code held that lock.
                        agent._notification("account/login/completed",
                                            {"loginId": "login-fixture", "success": success})
                    finally:
                        release.set()
                    snapshot = signing_in.result(timeout=5)
                self.assertEqual(snapshot["login"]["status"], "completed" if success else "failed")
                self.assertNotIn("auth_url", snapshot["login"])
                self.assertNotIn("browser_opened", snapshot["login"])

    def test_disconnect_or_close_before_installing_handoff_cannot_restore_pending(self):
        for closing in (False, True):
            with self.subTest(closing=closing):
                opener = Mock()
                agent, _ = self.agent_with_opener(opener)
                def rpc(method, params):
                    with agent._state:
                        if closing:
                            agent._closed = True
                        agent._fail("Synthetic transport failure.")
                    # A response can have completed just before the failure
                    # reaches the reader. Its handoff is no longer live.
                    return {"type": "chatgpt", "loginId": "fixture",
                            "authUrl": "https://auth.openai.com/oauth/authorize"}
                with patch.object(agent, "_start"), patch.object(agent, "_rpc", side_effect=rpc):
                    with self.assertRaises(Invalid):
                        agent.login()
                opener.assert_not_called()
                self.assertEqual(agent._snapshot()["login"]["status"], "unknown")
                self.assertNotIn("auth_url", agent._snapshot()["login"])

    def test_simultaneous_login_is_busy_without_second_rpc_or_opener(self):
        entered, release = threading.Event(), threading.Event()
        def open_browser(url):
            entered.set()
            return release.wait(3)
        opener = Mock(side_effect=open_browser)
        agent, home = self.agent_with_opener(opener)
        with ThreadPoolExecutor(max_workers=1) as pool:
            signing_in = pool.submit(agent.login)
            try:
                self.assertTrue(entered.wait(3))
                with self.assertRaisesRegex(Invalid, "still working"):
                    agent.login()
            finally:
                release.set()
            self.assertIs(signing_in.result(timeout=5)["login"]["browser_opened"], True)
        opener.assert_called_once()
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)

    def test_shutdown_during_dispatched_opener_does_not_revive_login_or_child(self):
        entered, release, closing = threading.Event(), threading.Event(), threading.Event()
        workers = []
        def opener(url):
            workers.append(threading.current_thread())
            entered.set()
            release.wait()
            return True
        agent, home = self.agent_with_opener(opener)
        original_fail = agent._fail
        def fail(detail):
            original_fail(detail)
            if agent._closed:
                closing.set()
        with patch.object(agent, "_fail", side_effect=fail), \
                patch.object(codex_agent, "AUTH_OPENER_TIMEOUT", .05), \
                ThreadPoolExecutor(max_workers=2) as pool:
            signing_in = pool.submit(agent.login)
            try:
                self.assertTrue(entered.wait(3))
                stopping = pool.submit(agent.close)
                self.assertTrue(closing.wait(3))
                self.assertEqual(agent.status()["auth_phase"], "unknown")
                snapshot = signing_in.result(timeout=1)
                stopping.result(timeout=3)
                self.assertFalse(release.is_set())
                self.assertTrue(workers[0].is_alive())
                self.assertTrue(workers[0].daemon)
                self.assertIsNone(agent.process)
                self.assert_reaped(home)
            finally:
                release.set()
                for worker in workers:
                    worker.join(timeout=3)
        self.assertEqual(snapshot["login"]["status"], "unknown")
        self.assertNotIn("auth_url", snapshot["login"])
        self.assertNotIn("browser_opened", snapshot["login"])
        self.assertIsNone(agent.process)
        self.assert_reaped(home)

    def test_blocked_opener_releases_account_controls_without_replay_or_late_updates(self):
        entered, release = threading.Event(), threading.Event()
        workers = []
        def open_browser(url):
            workers.append(threading.current_thread())
            entered.set()
            release.wait()
            return True
        opener = Mock(side_effect=open_browser)
        agent, home = self.agent_with_opener(opener)
        with patch.object(codex_agent, "AUTH_OPENER_TIMEOUT", .05), \
                ThreadPoolExecutor(max_workers=1) as pool:
            signing_in = pool.submit(agent.login)
            try:
                self.assertTrue(entered.wait(3))
                snapshot = signing_in.result(timeout=1)
                login = snapshot["login"]
                self.assertEqual(login["status"], "pending")
                self.assertIs(login["browser_opened"], False)
                self.assertEqual(login["browser_open_status"], "unknown")
                self.assertIn("auth_url", login)
                self.assertFalse(release.is_set())
                self.assertTrue(workers[0].is_alive())
                self.assertTrue(workers[0].daemon)
                self.assertEqual(agent.account()["login"], login)
                self.assertEqual(agent.login()["login"], login)
                self.assertEqual(agent.status()["auth_phase"], "awaiting_browser")
                opener.assert_called_once()
                self.assertEqual(len(self.requests(home, "account/login/start")), 1)
                cancelled = agent.cancel_login()
                self.assertEqual(cancelled["login"]["status"], "cancelled")
                self.assertNotIn("browser_open_status", cancelled["login"])
                agent.close()
                self.assertIsNone(agent.process)
                self.assert_reaped(home)
                self.assertFalse(release.is_set())
            finally:
                release.set()
                for worker in workers:
                    worker.join(timeout=3)
        self.assertEqual(agent._snapshot()["login"]["status"], "cancelled")
        self.assertNotIn("auth_url", agent._snapshot()["login"])
        self.assertNotIn("browser_open_status", agent._snapshot()["login"])

    def test_late_opener_cannot_mark_a_new_attempt_opened_even_with_reused_login_id(self):
        entered, release = threading.Event(), threading.Event()
        workers = []
        def open_browser(url):
            workers.append(threading.current_thread())
            entered.set()
            release.wait()
            return True
        opener = Mock(side_effect=open_browser)
        agent, home = self.agent_with_opener(opener)
        with patch.object(codex_agent, "AUTH_OPENER_TIMEOUT", .05):
            try:
                original = agent.login()["login"]
                self.assertTrue(entered.is_set())
                self.assertEqual(original["browser_open_status"], "unknown")
                self.assertEqual(agent.cancel_login()["login"]["status"], "cancelled")
                # The synthetic child deliberately reuses its login ID. Object
                # identity, not just the wire ID, must fence a later handoff.
                opener.side_effect = None
                opener.return_value = False
                current = agent.login("device")["login"]
                self.assertEqual(current["method"], "device")
                self.assertEqual(current["browser_open_status"], "not_opened")
                self.assertIs(current["browser_opened"], False)
                self.assertEqual(len(self.requests(home, "account/login/start")), 2)
                self.assertEqual(opener.call_count, 2)
            finally:
                release.set()
                for worker in workers:
                    worker.join(timeout=3)
        self.assertEqual(agent.account()["login"], current)
        self.assertEqual(original["browser_open_status"], "unknown")
        self.assertEqual(opener.call_count, 2)

    def test_closed_backend_never_opens(self):
        opener = Mock()
        agent, home = self.agent_with_opener(opener)
        agent.close()
        with self.assertRaises(Invalid):
            agent.login()
        opener.assert_not_called()
        self.assertEqual(self.records(home, "launch"), [])

    def test_native_browser_and_auth_payloads_never_enter_capture_or_status(self):
        root, home, workspace, binary = self.make_fixture(signed_in=False, opaque_events=True)
        capture = Capture(root / "capture.sqlite3")
        self.addCleanup(capture.close)
        opener = Mock(return_value=True)
        agent = CodexAgent(binary, home, workspace, Mock(), capture=capture, auth_opener=opener)
        self.addCleanup(agent.close)
        agent.login()
        agent.account()
        dump = json.dumps([capture.export(), agent.status()])
        for canary in ("private-state-canary", "login-fixture", "auth.openai.com",
                       "private-email-canary", "opaque-provider-canary", "private-reasoning-canary"):
            self.assertNotIn(canary, dump)
        self.assertEqual(capture.sessions(), [])
        with self.assertRaisesRegex(Invalid, "arrangement chat is disabled"):
            agent.chat("Do not start a model request", [])
        self.assertEqual(self.requests(home, "thread/start"), [])
        self.assertEqual(self.requests(home, "turn/start"), [])

    def test_safe_diagnostics_cover_cold_start_failure_and_cancellation(self):
        agent, home = self.agent_with_opener()
        self.assertEqual(agent.status()["auth_phase"], "idle")
        seen = []
        original = agent._rpc
        def rpc(method, params):
            seen.append((method, agent.status()["auth_phase"]))
            return original(method, params)
        with patch.object(agent, "_rpc", side_effect=rpc):
            checked = agent.account()
            pending = agent.login()
            cancelled = agent.cancel_login()
        self.assertIn(("initialize", "initialize"), seen)
        self.assertIn(("account/read", "account_check"), seen)
        self.assertIn(("account/login/start", "login_start"), seen)
        self.assertEqual(checked["auth_phase"], "complete")
        self.assertEqual(pending["auth_phase"], "awaiting_browser")
        self.assertEqual(cancelled["auth_phase"], "cancelled")
        self.assertEqual(cancelled["login"]["status"], "cancelled")
        self.assertIsNone(cancelled["auth_error"])
        agent.login()
        (home / "completion.json").write_text(json.dumps({"success": False}))
        failed = agent.account()
        self.assertEqual(failed["auth_phase"], "failed")
        self.assertEqual(failed["auth_error"], "login_failed")
        self.assertEqual(failed["login"]["status"], "failed")

    def test_account_check_failure_has_safe_diagnostics_and_no_login_or_opener(self):
        opener = Mock()
        agent, home = self.agent_with_opener(opener, bad_account=True)
        with self.assertRaises(Invalid):
            agent.account()
        self.assertEqual(agent.status()["auth_phase"], "failed")
        self.assertEqual(agent.status()["auth_error"], "account_check_failed")
        self.assertIn("Unable to check", agent.status()["detail"])
        self.assertEqual(self.requests(home, "account/login/start"), [])
        opener.assert_not_called()

    def test_initialize_failure_has_safe_diagnostics(self):
        agent, _ = self.agent_with_opener(user_agent="wrong-private-agent-canary")
        with self.assertRaises(Invalid):
            agent.account()
        self.assertEqual(agent.status()["auth_error"], "initialize_failed")
        self.assertNotIn("wrong-private-agent-canary", json.dumps(agent.status()))

    def test_rpc_uses_one_total_budget_for_write_and_response(self):
        agent, _ = self.agent_with_opener()
        future = Mock()
        future.result.return_value = {"fixture": True}
        with patch.object(codex_agent, "Future", return_value=future), \
                patch.object(codex_agent.time, "monotonic", side_effect=[100, 103, 109]), \
                patch.object(agent, "_send") as send:
            self.assertEqual(agent._rpc("account/read", {}), {"fixture": True})
        self.assertEqual(send.call_args.kwargs["timeout"], 27)
        future.result.assert_called_once_with(timeout=21)
        self.assertEqual(agent._pending, {})

    def test_expired_write_budget_cannot_enqueue_a_request(self):
        agent, _ = self.agent_with_opener()
        agent._outgoing = queue.Queue()
        with self.assertRaisesRegex(Invalid, "budget expired"):
            agent._send({"method": "initialized", "params": {}}, timeout=0)
        self.assertTrue(agent._outgoing.empty())


class NativeHTTPTests(fixtures.FixtureMixin, unittest.TestCase):
    api = fixtures.CodexServerTests.api
    stop_http = fixtures.CodexServerTests.stop_http

    def setUp(self):
        root, self.home, _, binary = self.make_fixture(signed_in=False)
        self.opener = Mock(return_value=True)
        self.server = AppServer(("127.0.0.1", 0), root / "data", root / "unused", root / "unused-home",
                                agent_backend="codex", codex_binary=binary, codex_home=self.home,
                                auth_opener=self.opener)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_http)
        self.port = self.server.server_address[1]
        self.origin = self.server.origin

    def test_valid_native_http_login_opens_once_and_poll_does_not(self):
        status, response = self.api("/api/agent/login", {"method": "browser"})
        self.assertEqual(status, 200)
        self.assertIs(response["login"]["browser_opened"], True)
        self.opener.assert_called_once_with(response["login"]["auth_url"])
        self.api("/api/agent/login", {"method": "browser"})
        self.api("/api/agent/account")
        self.api("/api/status")
        self.opener.assert_called_once()
        self.assertEqual(len(self.requests(self.home, "account/login/start")), 1)

    def test_http_body_cannot_supply_an_opener_or_url(self):
        status, _ = self.api("/api/agent/login", {"method": "browser", "auth_opener": True,
                                                 "auth_url": "https://attacker.invalid/"})
        self.assertEqual(status, 400)
        self.opener.assert_not_called()
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_http_access_host_and_origin_denials_have_no_browser_side_effect(self):
        for kwargs, expected in (({"auth": False}, 401), ({"origin": False}, 403),
                                 ({"origin": "https://attacker.invalid"}, 403),
                                 ({"host": "attacker.invalid"}, 403)):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.api("/api/agent/login", {"method": "browser"}, **kwargs)[0], expected)
        self.opener.assert_not_called()
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_remote_and_proxy_denials_with_native_capability_configured(self):
        handler = object.__new__(Handler)
        handler.server, handler.json = self.server, Mock()
        for remote, extra in (("192.0.2.1", {}), ("127.0.0.1", {"Forwarded": "for=192.0.2.1"}),
                              ("127.0.0.1", {"X-Forwarded-For": "192.0.2.1"})):
            handler.client_address = (remote, 12345)
            handler.headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin, **extra}
            self.assertFalse(handler.local_agent_auth(mutation=True))
            self.assertEqual(handler.json.call_args.args[1], 403)
        self.opener.assert_not_called()
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_blocked_http_chat_has_no_browser_model_capture_or_arrangement_effect(self):
        before = self.server.store.read()
        capture = self.server.capture.export()
        capture.pop("exported_at")
        status, response = self.api("/api/chat", {
            "message": "Do not call any provider", "selected_line_ids": [],
            "song_id": before["song_id"], "expected_revision": before["revision"]})
        self.assertEqual(status, 400)
        self.assertIn(SECURITY_BLOCK, response["error"])
        self.assertEqual(self.server.store.read(), before)
        observed = self.server.capture.export()
        observed.pop("exported_at")
        self.assertEqual(observed, capture)
        self.opener.assert_not_called()
        self.assertEqual(self.records(self.home, "launch"), [])


class NativeLauncherTests(unittest.TestCase):
    def test_unreleased_browser_worker_cannot_prevent_interpreter_exit(self):
        # A separate interpreter proves this is a daemon, not an executor
        # worker joined by Python shutdown. No browser or Codex process starts.
        source = """
import tempfile
import threading
from pathlib import Path
from vocal_split.codex_agent import CodexAgent, AUTH_OPENER_TIMEOUT
entered = threading.Event()
never_release = threading.Event()
def opener(url):
    assert threading.current_thread().daemon
    entered.set()
    never_release.wait()
with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    agent = CodexAgent(root / "unused", root / "home", root / "workspace",
                       lambda *args: None, auth_opener=opener)
    agent._start = lambda: None
    agent._rpc = lambda *args: {"type": "chatgpt", "loginId": "synthetic",
                               "authUrl": "https://auth.openai.com/oauth/authorize"}
    assert AUTH_OPENER_TIMEOUT == 2
    snapshot = agent.login()
    assert entered.is_set()
    assert snapshot["login"]["browser_open_status"] == "unknown"
    assert not never_release.is_set()
    agent.close()
    assert agent.process is None
print("bounded-login-and-exit")
"""
        result = subprocess.run([sys.executable, "-c", source],
                                cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, text=True, timeout=6)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "bounded-login-and-exit")

    def test_native_opener_uses_system_browser_for_official_urls_only(self):
        with patch.object(desktop.webbrowser, "open", return_value=True) as opened:
            self.assertTrue(desktop.DesktopSession.open_auth("https://auth.openai.com/oauth/authorize"))
            opened.assert_called_once_with("https://auth.openai.com/oauth/authorize", new=2)
            with self.assertRaises(Invalid):
                desktop.DesktopSession.open_auth("https://attacker.invalid/")
            opened.assert_called_once()

    def test_desktop_injects_opener_without_opening_auth_at_start(self):
        server = Mock(origin="http://127.0.0.1:1", access="synthetic-access")
        factory = Mock(return_value=server)
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(desktop, "build_opener") as build_http, \
                patch.object(desktop.webbrowser, "open") as browser:
            build_http.return_value.open.return_value.__enter__.return_value.read.return_value = (
                b'{"app":"vocal-split","status":"ok"}')
            session = desktop.DesktopSession(folder, factory)
            try:
                session.start()
                injected = factory.call_args.kwargs["auth_opener"]
                self.assertIs(injected, session.open_auth)
                browser.assert_not_called()
                injected("https://chatgpt.com/auth/login")
                browser.assert_called_once_with("https://chatgpt.com/auth/login", new=2)
            finally:
                session.close()


class DesktopHTTPIntegrationTests(fixtures.FixtureMixin, unittest.TestCase):
    api = fixtures.CodexServerTests.api

    def test_native_launcher_http_jsonl_to_browser_stub_and_logout(self):
        root, _, _, binary = self.make_fixture()
        data = root / "desktop-data"
        home = data / "codex"
        home.mkdir(parents=True)
        (home / "scenario.json").write_text(json.dumps({"signed_in": False}))
        with patch.object(desktop, "codex_binary", return_value=binary), \
                patch.object(desktop.webbrowser, "open", return_value=True) as browser:
            session = desktop.DesktopSession(data)
            try:
                session.start()
                self.server = session.server
                self.port = self.server.server_address[1]
                self.origin = self.server.origin
                browser.assert_not_called()
                self.assertEqual(self.api("/api/agent/account")[0], 200)
                browser.assert_not_called()
                status, snapshot = self.api("/api/agent/login", {"method": "browser"})
                self.assertEqual(status, 200)
                self.assertIs(snapshot["login"]["browser_opened"], True)
                browser.assert_called_once_with(snapshot["login"]["auth_url"], new=2)
                self.api("/api/agent/login", {"method": "browser"})
                (home / "completion.json").write_text(json.dumps({"success": True}))
                status, completed = self.api("/api/agent/account")
                self.assertEqual(status, 200)
                self.assertTrue(completed["signed_in"])
                self.assertEqual(completed["login"]["status"], "completed")
                self.assertNotIn("auth_url", completed["login"])
                self.assertFalse(completed["chat_available"])
                self.assertFalse(completed["verified"])
                self.assertEqual(self.api("/api/agent/logout", {})[0], 200)
                self.assertFalse(self.server.agent.status()["signed_in"])
                browser.assert_called_once()
            finally:
                session.close()
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)
        self.assert_reaped(home)


if __name__ == "__main__":
    unittest.main()