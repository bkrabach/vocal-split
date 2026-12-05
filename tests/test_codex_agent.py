"""Offline Codex account JSONL, blocked inference, and local HTTP tests.

The executable below is a synthetic child, not a Codex installation. It never
uses a provider, a browser, the network, or state outside the test's temp root.
Wire shapes were checked against these public rust-v0.174.0 sources:
  codex-rs/app-server-protocol/src/protocol/v2/{account,item}.rs
at https://github.com/openai/codex/tree/rust-v0.174.0 .
Stock Codex cannot enforce this application's tool-only policy. No fixture
implements inference: every chat must fail before any subprocess or RPC.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from vocal_split import codex_agent
from vocal_split.capture import Capture
from vocal_split.codex_agent import CodexAgent, SECURITY_BLOCK, safe_auth_url
from vocal_split.domain import Conflict, Invalid
from vocal_split.server import AppServer, Handler


# No test-only environment variable is needed: all scenarios, transcript
# receipts, and completion signals live in the application-owned CODEX_HOME.
CHILD = r'''
import json
import os
from pathlib import Path
import signal
import sys
import time

home = Path(os.environ["CODEX_HOME"])
scenario = json.loads((home / "scenario.json").read_text())
trace = home / "fixture.jsonl"

def record(kind, value):
    with trace.open("a") as f:
        f.write(json.dumps({"kind": kind, "value": value}) + "\n")

record("launch", {"pid": os.getpid(), "argv": sys.argv[1:],
                  "home": str(home), "cwd": os.getcwd(),
                  "provider_keys": [k for k in ("OPENAI_API_KEY", "CODEX_API_KEY")
                                    if k in os.environ]})
if scenario.get("ignore_term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)

def send(value):
    record("sent", value)
    print(json.dumps(value), flush=True)

def reply(request, result):
    send({"id": request["id"], "result": result})

def notify(method, params):
    send({"method": method, "params": params})

signed = scenario.get("signed_in", True)
login_id = None

def account_value():
    if "account" in scenario:
        return scenario["account"]
    if not signed:
        return None
    return {"type": "chatgpt", "email": "private-email-canary@example.invalid",
            "planType": scenario.get("plan", "plus"), "workspaceName": None}

def complete_login():
    global signed, login_id
    signal_file = home / "completion.json"
    if login_id is None or not signal_file.exists():
        return
    outcome = json.loads(signal_file.read_text())
    signal_file.unlink()
    completed_id = outcome.get("loginId", login_id)
    ok = outcome.get("success", True)
    notify("account/login/completed", {"loginId": completed_id, "success": ok,
                                      "error": None if ok else "Login was declined."})
    if completed_id == login_id:
        signed = ok
        login_id = None
        notify("account/updated", {"authMode": "chatgpt" if ok else None,
                                  "planType": "plus" if ok else None})

def inject_requests():
    # Inject unsolicited requests into an auth-only connection. No thread or
    # turn exists, even when the request claims otherwise.
    for index, call in enumerate(scenario.get("calls", [])):
        params = {"threadId": "thread-fixture", "turnId": "turn-fixture",
                  "callId": call.get("callId", "call-" + str(index)),
                  "namespace": None, "tool": call.get("tool", "get_arrangement"),
                  "arguments": call.get("arguments", {})}
        params.update(call.get("params", {}))
        rid = "server-call-" + str(index)
        send({"id": rid, "method": call.get("method", "item/tool/call"),
              "params": params})
        answer = json.loads(sys.stdin.readline())
        record("received", answer)
        assert answer.get("id") == rid, answer

for line in sys.stdin:
    # Deliberately do not support Content-Length framing or extra transports.
    request = json.loads(line)
    record("received", request)
    method = request.get("method")
    params = request.get("params") or {}
    if method is not None and method == scenario.get("hang_rpc"):
        continue
    if method == "initialize":
        reply(request, {"userAgent": scenario.get("user_agent",
                            "vocal_split/0.174.0 (fixture)"),
                        "codexHome": scenario.get("reported_home", str(home)),
                        "platformFamily": "unix", "platformOs": "linux"})
    elif method == "initialized":
        pass
    elif method == "account/read":
        if scenario.get("bad_account"):
            reply(request, {})
            continue
        if scenario.get("malformed"):
            print("not-json-private-canary", flush=True)
            continue
        if scenario.get("oversize"):
            print("x" * 2_000_001, flush=True)
            continue
        gate = home / "hold-account"
        if gate.exists():
            (home / "account-entered").write_text("ready")
            while gate.exists():
                time.sleep(.01)
        if scenario.get("opaque_events"):
            notify("account/futureSecret", {"value": "unknown-auth-canary"})
            notify("item/reasoning/textDelta", {"delta": "private-reasoning-canary"})
            notify("codex/event/raw_response", {"payload": "opaque-provider-canary"})
        inject_requests()
        complete_login()
        reply(request, {"account": account_value(), "requiresOpenaiAuth": True,
                        "userId": "private-user-id-canary"})
    elif method == "account/login/start":
        if scenario.get("login_rpc_error"):
            send({"id": request["id"], "error": {"code": -32000,
                                                "message": "Login unavailable."}})
            continue
        login_id = "login-fixture"
        if params["type"] == "chatgpt":
            reply(request, {"type": "chatgpt", "loginId": login_id,
                            "authUrl": scenario.get("auth_url",
                                "https://auth.openai.com/oauth/authorize?state=private-state-canary")})
        elif params["type"] == "chatgptDeviceCode":
            reply(request, {"type": "chatgptDeviceCode", "loginId": login_id,
                            "verificationUrl": scenario.get("auth_url",
                                "https://auth.openai.com/codex/device"),
                            "userCode": "ABCD-EFGH"})
        else:
            raise AssertionError("Unsupported auth method sent by client")
        if scenario.get("immediate_completion"):
            notify("account/login/completed", {"loginId": login_id, "success": True})
            signed = True
            login_id = None
            notify("account/updated", {"authMode": "chatgpt", "planType": "plus"})
    elif method == "account/login/cancel":
        assert params == {"loginId": login_id}, params
        login_id = None
        reply(request, {"status": "canceled"})
    elif method == "account/logout":
        signed = False
        login_id = None
        reply(request, {})
        notify("account/updated", {"authMode": None, "planType": None})
    elif method is not None and "id" in request:
        send({"id": request["id"], "error": {"code": -32601,
                                            "message": "Fixture method not supported"}})
'''


def tool_call(tool="get_arrangement", arguments=None, **extra):
    return {"tool": tool, "arguments": arguments or {}, **extra}


class FixtureMixin:
    def make_fixture(self, **scenario):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        # Windows temp paths can use an 8.3 alias while CodexAgent resolves the
        # full path. Keep the fixture dispatch independent of that spelling.
        root = Path(temp.name).resolve()
        home, workspace = root / "codex-home", root / "workspace"
        home.mkdir()
        workspace.mkdir()
        (home / "scenario.json").write_text(json.dumps(scenario))
        binary = root / "codex-fixture"
        binary.write_text("#!" + sys.executable + "\n" + CHILD)
        binary.chmod(0o700)
        # POSIX can execute a shebang fixture directly. Windows needs an actual
        # executable: substitute the test Python interpreter for THIS fixture
        # path only, keeping real pipes/child behavior and never invoking a shell.
        original_popen = subprocess.Popen
        if not hasattr(self, "fixture_processes"):
            self.fixture_processes = []
        def fixture_popen(command, *args, **kwargs):
            fixture = Path(command[0]).resolve() == binary.resolve()
            if fixture and os.name == "nt":
                command = [sys.executable, str(binary), *command[1:]]
            process = original_popen(command, *args, **kwargs)
            if fixture:
                self.fixture_processes.append(process)
            return process
        patcher = patch("subprocess.Popen", side_effect=fixture_popen)
        patcher.start()
        self.addCleanup(patcher.stop)
        return root, home, workspace, binary

    def make_agent(self, *, execute=None, capture=None, **scenario):
        root, home, workspace, binary = self.make_fixture(**scenario)
        effects = []
        if execute is None:
            def execute(name, arguments):
                effects.append((name, arguments))
                return {"song_id": "song-fixture", "revision": 1, "title": "Saved"}
        agent = CodexAgent(binary, home, workspace, execute, capture=capture)
        self.addCleanup(agent.close)
        return agent, home, effects

    def records(self, home, kind="received"):
        path = home / "fixture.jsonl"
        if not path.exists():
            return []
        return [r["value"] for r in map(json.loads, path.read_text().splitlines())
                if r["kind"] == kind]

    def requests(self, home, method):
        return [r for r in self.records(home) if r.get("method") == method]

    def responses(self, home):
        return [r for r in self.records(home)
                if "id" in r and "method" not in r]

    def assert_status(self, snapshot):
        self.assertEqual(snapshot["backend"], "codex")
        self.assertIs(type(snapshot["signed_in"]), bool)
        self.assertTrue(snapshot["available"], "available means the bundled executable is installed")
        self.assertFalse(snapshot["verified"])
        self.assertFalse(snapshot["chat_available"])
        self.assertIn(SECURITY_BLOCK, snapshot["detail"])

    def assert_snapshot(self, snapshot):
        self.assert_status(snapshot)
        self.assertIn("plan", snapshot)
        self.assertIsInstance(snapshot["detail"], str)
        self.assertIsInstance(snapshot["login"], dict)
        self.assertIn("status", snapshot["login"])
        self.assertIn("method", snapshot["login"])

    def assert_reaped(self, home):
        pids = {launch["pid"] for launch in self.records(home, "launch")}
        for process in self.fixture_processes:
            if process.pid in pids:
                self.assertIsNotNone(process.returncode, "Owned child was not waited/reaped")
        if os.name != "nt":
            for pid in pids:
                with self.assertRaises(ProcessLookupError, msg="Owned child was not reaped"):
                    os.kill(pid, 0)


class CodexAccountTests(FixtureMixin, unittest.TestCase):
    def test_status_is_passive_even_with_existing_auth_file(self):
        agent, home, _ = self.make_agent()
        # A JSON canary is synthetic. status must not inspect shared or owned
        # credentials, or start even a version-check child.
        (home / "auth.json").write_text('{"opaque":"credential-file-canary"}')
        with patch("subprocess.Popen", side_effect=AssertionError("passive status launched")), \
             patch("asyncio.create_subprocess_exec", side_effect=AssertionError("passive status launched")):
            for _ in range(2):
                snapshot = agent.status()
                self.assert_status(snapshot)
        self.assertFalse(snapshot["signed_in"])
        self.assertEqual(self.records(home, "launch"), [])
        self.assertNotIn("credential-file-canary", json.dumps(snapshot))

    def test_account_initializes_explicitly_and_never_refreshes_tokens(self):
        agent, home, _ = self.make_agent()
        with patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-openai-canary",
                                     "CODEX_API_KEY": "synthetic-codex-canary"}):
            snapshot = agent.account()
        self.assert_snapshot(snapshot)
        self.assertTrue(snapshot["signed_in"])
        self.assertEqual(snapshot["plan"], "plus")
        self.assertFalse(snapshot["verified"], "An account read is not live inference")
        self.assertEqual(len(self.requests(home, "initialize")), 1)
        self.assertEqual(self.requests(home, "account/read")[-1]["params"], {"refreshToken": False})
        self.assertEqual(self.records(home, "launch")[0]["provider_keys"], [])
        self.assertEqual(len(self.records(home, "launch")), 1)
        self.assertNotIn("--version", self.records(home, "launch")[0]["argv"])
        self.assertNotIn("private-email-canary", json.dumps(snapshot))
        self.assertNotIn("private-user-id-canary", json.dumps(snapshot))
        before = len(self.records(home))
        agent.status()
        self.assertEqual(len(self.records(home)), before)

    def test_missing_binary_status_is_passive_and_unavailable(self):
        root, home, workspace, _ = self.make_fixture()
        agent = CodexAgent(root / "missing-binary", home, workspace, Mock())
        self.addCleanup(agent.close)
        status = agent.status()
        self.assertFalse(status["available"])
        self.assertFalse(status["chat_available"])
        self.assertIn(SECURITY_BLOCK, status["detail"])
        self.assertEqual(self.records(home, "launch"), [])

    def test_initialize_rejects_wrong_version_or_private_home_before_account_read(self):
        scenarios = [
            {"user_agent": "vocal_split/0.174.1 (client 0.174.0)"},
            {"user_agent": "untrusted/0.174.0 (fixture)"},
            {"user_agent": "vocal_split/0.174.0-evil (fixture)"},
            {"reported_home": "/synthetic/wrong-codex-home"},
        ]
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                agent, home, _ = self.make_agent(**scenario)
                with self.assertRaises(Invalid):
                    agent.account()
                self.assertEqual(len(self.requests(home, "initialize")), 1)
                self.assertEqual(self.requests(home, "account/read"), [])
                self.assert_reaped(home)

    def test_login_rpc_failure_is_unknown_not_retried_and_retains_security_detail(self):
        agent, home, _ = self.make_agent(signed_in=False, login_rpc_error=True)
        with self.assertRaises(Invalid):
            agent.login("browser")
        self.assert_reaped(home)
        self.assert_status(agent.status())
        self.assertIn("not confirmed", agent.status()["detail"].lower())
        for _ in range(2):
            with self.assertRaisesRegex(Invalid, "unconfirmed"):
                agent.login("browser")
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)
        self.assertEqual(len(self.records(home, "launch")), 1)

    def test_unknown_auth_and_api_key_are_not_chatgpt_login_or_raw_evidence(self):
        for account in ({"type": "futureAuth", "value": "unknown-auth-canary",
                         "planType": "private-plan-canary"},
                        {"type": "apiKey", "value": "unknown-auth-canary"}):
            with self.subTest(account_type=account["type"]):
                root, home, workspace, binary = self.make_fixture(account=account)
                capture = Capture(root / "review.sqlite3")
                self.addCleanup(capture.close)
                agent = CodexAgent(binary, home, workspace, Mock(), capture=capture)
                self.addCleanup(agent.close)
                snapshot = agent.account()
                self.assertFalse(snapshot["signed_in"])
                dump = json.dumps([snapshot, agent.status(), capture.export()])
                for canary in ("unknown-auth-canary", "private-plan-canary"):
                    self.assertNotIn(canary, dump)

    def test_bad_protocol_is_reaped_and_never_leaks_or_submits_inference(self):
        for scenario in ({"bad_account": True}, {"malformed": True}, {"oversize": True}):
            with self.subTest(scenario=scenario):
                agent, home, effects = self.make_agent(**scenario)
                with self.assertRaises(Invalid) as caught:
                    agent.account()
                self.assertNotIn("private-canary", str(caught.exception))
                self.assertEqual(effects, [])
                self.assertEqual(len(self.requests(home, "account/read")), 1)
                self.assertEqual(self.requests(home, "turn/start"), [])
                self.assert_reaped(home)

    def test_immediate_login_completion_is_not_lost(self):
        agent, home, _ = self.make_agent(signed_in=False, immediate_completion=True)
        agent.login("browser")
        completed = agent.account()
        self.assertTrue(completed["signed_in"])
        self.assertEqual(completed["login"]["status"], "completed")
        self.assertNotIn("auth_url", completed["login"])
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)

    def test_pending_login_disconnect_clears_handoff_and_requires_reconciliation(self):
        agent, home, _ = self.make_agent(signed_in=False)
        self.assertEqual(agent.login("browser")["login"]["status"], "pending")
        process = agent.process
        process.terminate()
        process.wait(timeout=3)
        agent._reader.join(timeout=3)
        snapshot = agent._snapshot()
        self.assertEqual(snapshot["login"]["status"], "unknown")
        self.assertNotIn("auth_url", snapshot["login"])
        with self.assertRaisesRegex(Invalid, "unconfirmed"):
            agent.login("browser")
        self.assertEqual(agent.account()["login"]["status"], "idle")
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)

    def test_close_racing_with_start_cannot_leave_a_child_behind(self):
        agent, home, _ = self.make_agent()
        entered, release, close_started = threading.Event(), threading.Event(), threading.Event()
        original = agent._start
        original_fail = agent._fail
        def delayed_start():
            entered.set()
            if not release.wait(3):
                raise RuntimeError("test did not release start")
            return original()
        def closing_fail(detail):
            original_fail(detail)
            close_started.set()
        with patch.object(agent, "_start", side_effect=delayed_start), \
             patch.object(agent, "_fail", side_effect=closing_fail):
            with ThreadPoolExecutor(max_workers=2) as pool:
                checking = pool.submit(agent.account)
                self.assertTrue(entered.wait(3))
                closing = pool.submit(agent.close)
                try:
                    self.assertTrue(close_started.wait(3))
                    self.assertTrue(agent._closed)
                finally:
                    release.set()
                with self.assertRaises(Invalid):
                    checking.result(timeout=5)
                closing.result(timeout=5)
        self.assertIsNone(agent.process)
        self.assert_reaped(home)

    def test_unknown_auth_mutation_requires_read_and_never_replays(self):
        agent, home, _ = self.make_agent(signed_in=False, login_rpc_error=True)
        with self.assertRaises(Invalid):
            agent.login("device")
        self.assertTrue(agent._auth_unknown)
        checked = agent.account()
        self.assertFalse(checked["signed_in"])
        self.assertFalse(agent._auth_unknown)
        self.assertEqual(checked["login"]["status"], "idle")
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)
        self.assertEqual(len(self.requests(home, "account/read")), 1)

    def test_browser_and_device_login_complete_only_after_matching_notification(self):
        for method, wire_type in (("browser", "chatgpt"), ("device", "chatgptDeviceCode")):
            with self.subTest(method=method):
                agent, home, _ = self.make_agent(signed_in=False)
                snapshot = agent.login(method)
                self.assert_snapshot(snapshot)
                self.assertFalse(snapshot["signed_in"])
                self.assertEqual(snapshot["login"]["method"], method)
                self.assertTrue(snapshot["login"].get("auth_url", "").startswith("https://auth.openai.com/"))
                if method == "device":
                    self.assertEqual(snapshot["login"]["user_code"], "ABCD-EFGH")
                self.assertEqual(self.requests(home, "account/login/start")[0]["params"]["type"], wire_type)
                (home / "completion.json").write_text(json.dumps({"loginId": "unrelated-login", "success": True}))
                self.assertFalse(agent.account()["signed_in"])
                (home / "completion.json").write_text(json.dumps({"success": True}))
                completed = agent.account()
                self.assertTrue(completed["signed_in"])
                self.assertEqual(completed["plan"], "plus")
                self.assertNotIn("auth_url", completed["login"])
                self.assertNotIn("user_code", completed["login"])

    def test_failed_browser_and_device_login_are_explicit_and_not_retried(self):
        for method in ("browser", "device"):
            with self.subTest(method=method):
                agent, home, _ = self.make_agent(signed_in=False)
                agent.login(method)
                (home / "completion.json").write_text(json.dumps({"success": False}))
                snapshot = agent.account()
                self.assertFalse(snapshot["signed_in"])
                self.assertEqual(snapshot["login"]["status"], "failed")
                self.assertTrue(snapshot["login"].get("error") or snapshot["detail"])
                self.assertNotIn("auth_url", snapshot["login"])
                self.assertNotIn("user_code", snapshot["login"])
                self.assertEqual(len(self.requests(home, "account/login/start")), 1)

    def test_cancel_and_logout_are_idempotent_and_clear_handoffs(self):
        for method in ("browser", "device"):
            with self.subTest(method=method):
                agent, home, _ = self.make_agent(signed_in=False)
                agent.login(method)
                for _ in range(2):
                    canceled = agent.cancel_login()
                    self.assert_snapshot(canceled)
                    self.assertFalse(canceled["signed_in"])
                    self.assertNotIn("auth_url", canceled["login"])
                    self.assertNotIn("user_code", canceled["login"])
                self.assertEqual(len(self.requests(home, "account/login/cancel")), 1)
                for _ in range(2):
                    snapshot = agent.logout()
                    self.assert_snapshot(snapshot)
                    self.assertFalse(snapshot["signed_in"])
                    self.assertNotIn("auth_url", snapshot["login"])
                    self.assertNotIn("user_code", snapshot["login"])

    def test_logout_clears_a_previously_read_account(self):
        agent, _, _ = self.make_agent()
        self.assertTrue(agent.account()["signed_in"])
        self.assertFalse(agent.logout()["signed_in"])
        self.assertFalse(agent.status()["signed_in"])

    def test_invalid_login_method_never_launches(self):
        agent, home, _ = self.make_agent()
        for method in ("apiKey", "chatgpt", "", None, {}, True):
            with self.subTest(method=method), self.assertRaises(Invalid):
                agent.login(method)
        self.assertEqual(self.records(home, "launch"), [])

    def test_unsafe_handoff_is_not_exposed_or_opened(self):
        agent, _, _ = self.make_agent(signed_in=False, auth_url="https://attacker.invalid/steal?state=canary")
        try:
            snapshot = agent.login("browser")
        except Invalid:
            snapshot = agent.status()
        self.assertNotIn("attacker.invalid", json.dumps(snapshot))
        self.assertFalse(snapshot["signed_in"])

    def test_auth_url_allowlist_checks_scheme_authority_and_controls(self):
        for value in ("https://auth.openai.com/oauth/authorize?state=synthetic",
                      "https://auth.openai.com/codex/device",
                      "https://chatgpt.com/auth/login", "https://auth.openai.com:443/"):
            with self.subTest(url=value):
                self.assertEqual(safe_auth_url(value), value)
        for value in ("http://auth.openai.com/oauth/authorize",
                      "javascript:alert(1)", "//auth.openai.com/oauth/authorize",
                      "https://auth.openai.com.attacker.invalid/",
                      "https://auth.openai.com@attacker.invalid/",
                      "https://attacker@auth.openai.com/",
                      "https://auth.openai.com:444/",
                      "https://auth.openai.com/#fragment",
                      "https://127.0.0.1/authorize",
                      "https://auth.openai.com\\@attacker.invalid/",
                      "https://auth.openai.com/\nHeader: injected", "", None):
            with self.subTest(url=value):
                try:
                    result = safe_auth_url(value)
                except (Invalid, ValueError, TypeError):
                    continue
                self.assertFalse(result, "Unsafe handoff URL was accepted")


class CodexBlockedInferenceTests(FixtureMixin, unittest.TestCase):
    def test_chat_is_blocked_before_start_rpc_subprocess_capture_or_tool_effect(self):
        capture = Mock()
        capture.record.side_effect = OSError("synthetic broken capture")
        capture.new_session.side_effect = OSError("synthetic broken capture")
        effects = Mock()
        agent, home, _ = self.make_agent(execute=effects, capture=capture)
        with patch.object(agent, "_start", side_effect=AssertionError("chat started auth")), \
             patch.object(agent, "_rpc", side_effect=AssertionError("chat submitted RPC")), \
             patch("subprocess.Popen", side_effect=AssertionError("chat spawned child")):
            for _ in range(2):
                with self.assertRaises(Invalid) as caught:
                    agent.chat("Assign these lines.", ["line-fixture"],
                               review_session_id="review-fixture", correlation_id="corr-fixture",
                               expected_song_id="song-fixture", browser_id=str(uuid.uuid4()))
                self.assertEqual(str(caught.exception), SECURITY_BLOCK)
        effects.assert_not_called()
        self.assertEqual(capture.mock_calls, [])
        self.assertEqual(self.records(home, "launch"), [])

    def test_signed_in_account_cannot_enable_chat_or_tool_effects(self):
        capture = Mock()
        capture.record.side_effect = OSError("synthetic broken capture")
        capture.new_session.side_effect = OSError("synthetic broken capture")
        agent, home, effects = self.make_agent(capture=capture)
        self.assertTrue(agent.account()["signed_in"])
        before = self.records(home)
        with patch.object(agent, "_start", side_effect=AssertionError("chat started")), \
             patch.object(agent, "_rpc", side_effect=AssertionError("chat submitted")):
            with self.assertRaises(Invalid) as caught:
                agent.chat("Read the sheet.", [])
        self.assertEqual(str(caught.exception), SECURITY_BLOCK)
        self.assertEqual(effects, [])
        self.assertEqual(capture.mock_calls, [])
        self.assertEqual(self.records(home), before)
        self.assert_status(agent.status())
        agent.close()
        self.assert_reaped(home)

    def test_all_unsolicited_dynamic_tool_requests_are_denied_during_auth(self):
        calls = [
            tool_call(),
            tool_call("edit_arrangement", params={"threadId": "other-thread"}),
            tool_call("edit_arrangement", params={"turnId": "other-turn"}),
            tool_call("edit_arrangement", params={"namespace": "untrusted"}),
            tool_call("shell", {"command": "never executed"}),
            tool_call(callId="same-call"), tool_call(callId="same-call"),
        ]
        agent, home, effects = self.make_agent(calls=calls)
        self.assertTrue(agent.account()["signed_in"])
        self.assertEqual(effects, [])
        responses = self.responses(home)
        self.assertEqual(len(responses), len(calls))
        for response in responses:
            self.assertIs(response["result"]["success"], False)
            self.assertEqual(response["result"]["contentItems"][0]["type"], "inputText")
        self.assertFalse(any(r.get("method", "").startswith(("thread/", "turn/"))
                             for r in self.records(home)))

    def test_builtin_approval_and_unknown_requests_are_denied_during_auth(self):
        calls = [
            {"method": "item/commandExecution/requestApproval",
             "params": {"itemId": "cmd", "command": "secret-command-canary"}},
            {"method": "item/fileChange/requestApproval",
             "params": {"itemId": "file", "reason": "opaque-file-canary"}},
            {"method": "future/privilegedAction", "params": {"raw": "unknown-request-canary"}},
        ]
        agent, home, effects = self.make_agent(calls=calls)
        agent.account()
        self.assertEqual(effects, [])
        responses = self.responses(home)
        self.assertEqual(len(responses), 3)
        self.assertEqual([r["result"]["decision"] for r in responses[:2]], ["decline", "decline"])
        self.assertEqual(responses[2]["error"]["code"], -32601)

    def test_auth_and_opaque_events_never_enter_capture_or_public_status(self):
        root, home, workspace, binary = self.make_fixture(opaque_events=True, signed_in=False)
        capture = Capture(root / "review.sqlite3")
        self.addCleanup(capture.close)
        agent = CodexAgent(binary, home, workspace, Mock(), capture=capture)
        self.addCleanup(agent.close)
        agent.login("device")
        agent.account()
        dump = json.dumps([capture.export(), agent.status()])
        for secret in ("unknown-auth-canary", "opaque-provider-canary",
                       "private-reasoning-canary", "private-email-canary",
                       "private-user-id-canary", "ABCD-EFGH", "auth.openai.com",
                       "login-fixture", "private-state-canary"):
            self.assertNotIn(secret, dump)
        self.assertEqual(capture.sessions(), [])

    def test_rpc_timeout_is_not_automatically_retried(self):
        agent, home, _ = self.make_agent(hang_rpc="account/read", ignore_term=True)
        with patch.object(codex_agent, "RPC_TIMEOUT", .3), \
             patch.object(codex_agent, "TERM_TIMEOUT", .2):
            with self.assertRaises(Invalid):
                agent.account()
        self.assertEqual(len(self.requests(home, "account/read")), 1)
        self.assert_reaped(home)

    def test_login_timeout_is_unconfirmed_and_cannot_replay_account_mutations(self):
        agent, home, _ = self.make_agent(hang_rpc="account/login/start", ignore_term=True)
        with patch.object(codex_agent, "RPC_TIMEOUT", .3), \
             patch.object(codex_agent, "TERM_TIMEOUT", .2):
            with self.assertRaises(Invalid):
                agent.login("device")
        self.assert_reaped(home)
        for operation in (lambda: agent.login("device"), agent.cancel_login, agent.logout):
            with self.assertRaisesRegex(Invalid, "unconfirmed"):
                operation()
        self.assertEqual(len(self.records(home, "launch")), 1)
        self.assertEqual(len(self.requests(home, "account/login/start")), 1)
        self.assertEqual(self.requests(home, "account/logout"), [])

    def test_busy_account_denies_chat_and_other_account_operations(self):
        agent, home, effects = self.make_agent()
        gate = home / "hold-account"
        gate.write_text("wait")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(agent.account)
            try:
                deadline = time.monotonic() + 3
                while not (home / "account-entered").exists() and time.monotonic() < deadline:
                    time.sleep(.01)
                self.assertTrue((home / "account-entered").exists())
                for operation in (lambda: agent.chat("Second request.", []),
                                  lambda: agent.login("browser"), agent.logout,
                                  agent.cancel_login, agent.account):
                    with self.assertRaisesRegex(Invalid, "still working"):
                        operation()
            finally:
                gate.unlink(missing_ok=True)
            self.assertTrue(future.result(timeout=5)["signed_in"])
        self.assertEqual(effects, [])
        self.assertEqual(len(self.requests(home, "account/read")), 1)
        self.assertEqual(self.requests(home, "turn/start"), [])
        self.assertEqual(self.requests(home, "account/login/start"), [])
        self.assertEqual(self.requests(home, "account/logout"), [])

    def test_input_validation_happens_before_launch(self):
        agent, home, _ = self.make_agent()
        for message, selected, kwargs in (
            ("", [], {}), ("x" * 10001, [], {}), ("hello", "bad", {}),
            ("hello", [1], {}), ("hello", [], {"browser_id": "not-a-uuid"}),
        ):
            with self.subTest(message=message[:20]), self.assertRaises(Invalid):
                agent.chat(message, selected, **kwargs)
        self.assertEqual(self.records(home, "launch"), [])


class CodexServerTests(FixtureMixin, unittest.TestCase):
    def setUp(self):
        root, self.home, workspace, binary = self.make_fixture()
        self.server = AppServer(("127.0.0.1", 0), root / "data",
                                root / "unused-runtime", root / "unused-acp",
                                agent_backend="codex", codex_binary=binary,
                                codex_home=self.home)
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_http)
        self.port = self.server.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"

    def stop_http(self):
        self.server.shutdown()
        self.thread.join(timeout=3)

    def api(self, path, body=None, *, auth=True, origin=True, host=None,
            content_type="application/json", raw=None):
        headers = {"Host": host or f"127.0.0.1:{self.port}"}
        if auth:
            headers["Authorization"] = "Bearer " + self.server.access
        if origin is not False:
            headers["Origin"] = self.origin if origin is True else origin
        method = "GET" if body is None and raw is None else "POST"
        if method == "POST":
            headers["Content-Type"] = content_type
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request(method, path, data, headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def test_codex_selection_and_status_are_passive(self):
        self.assertIsInstance(self.server.agent, CodexAgent)
        status, response = self.api("/api/status")
        self.assertEqual(status, 200)
        self.assert_status(response["agent"])
        self.assertFalse(response["voice"]["live"]["available"])
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_codex_live_call_is_rejected_before_live_client_call(self):
        with patch.object(self.server.live, "create", side_effect=AssertionError("Live client must not start")) as create:
            status, response = self.api("/api/live/calls", {
                "browser_id": str(uuid.uuid4()), "offer_sdp": "synthetic-only"})
            self.assertIn(status, (400, 409, 503))
            self.assertIn(SECURITY_BLOCK, response["error"])
            create.assert_not_called()
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_current_http_chat_is_explicitly_blocked_without_effects(self):
        before = self.server.store.read()
        status, response = self.api("/api/chat", {
            "message": "Assign the chorus.", "selected_line_ids": [],
            "song_id": before["song_id"], "expected_revision": before["revision"]})
        self.assertEqual(status, 400)
        self.assertIn(SECURITY_BLOCK, response["error"])
        self.assertEqual(self.server.store.read(), before)
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_common_dispatcher_read_edit_conflict_and_song_fence(self):
        server = self.server
        before = server.execute_agent_tool("get_arrangement", {})
        self.assertEqual(before, server.store.read())
        server.agent.request_song_id = before["song_id"]
        edited = server.execute_agent_tool("edit_arrangement", {
            "action": "update_song", "args": {"title": "Shared dispatcher"},
            "expected_revision": before["revision"]})
        self.assertEqual(server.store.read()["title"], "Shared dispatcher")
        self.assertEqual(edited, server.store.read())
        with self.assertRaises(Conflict):
            server.execute_agent_tool("edit_arrangement", {
                "action": "update_song", "args": {"title": "Stale"},
                "expected_revision": before["revision"]})
        new = server.store.act("new_song", {"title": "Manual switch"}, edited["revision"])
        with self.assertRaisesRegex(Conflict, "song changed"):
            server.execute_agent_tool("edit_arrangement", {
                "action": "update_song", "args": {"title": "Wrong song"},
                "expected_revision": new["revision"]})
        self.assertEqual(server.store.read(), new)
        with self.assertRaises(Invalid):
            server.execute_agent_tool("shell", {"command": "never"})

    def test_explicit_agent_song_switch_advances_its_fence(self):
        server = self.server
        before = server.store.read()
        server.agent.request_song_id = before["song_id"]
        switched = server.execute_agent_tool("edit_arrangement", {
            "action": "new_song", "args": {"title": "Requested switch"},
            "expected_revision": before["revision"]})
        self.assertNotEqual(switched["song_id"], before["song_id"])
        self.assertEqual(server.agent.request_song_id, switched["song_id"])
        edited = server.execute_agent_tool("edit_arrangement", {
            "action": "update_song", "args": {"artist": "Fixture singers"},
            "expected_revision": switched["revision"]})
        self.assertEqual(edited["artist"], "Fixture singers")

    def test_feedback_uses_current_review_without_an_arrangement_edit(self):
        server = self.server
        before = server.store.read()
        live = server.capture.new_session("live")
        server.agent.review_session_id = live
        saved = server.execute_agent_tool("report_feedback", {
            "text": "Please make the controls bigger.", "category": "idea"})
        self.assertTrue(saved["saved"])
        self.assertEqual(server.store.read(), before)
        events = server.capture.events(live)["events"]
        self.assertTrue(any(e["event_type"] == "feedback" for e in events))

    def test_performance_dispatch_requires_original_browser_and_current_song(self):
        server = self.server
        before = server.store.read()
        browser, other = str(uuid.uuid4()), str(uuid.uuid4())
        server.agent.request_song_id = before["song_id"]
        for client in (browser, other):
            server.performance.poll(client, before["song_id"], "performance", True)
        with self.assertRaisesRegex(Invalid, "initiating browser"):
            server.execute_agent_tool("control_performance", {"command": "top"})
        server.agent.request_browser_id = browser
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(server.execute_agent_tool, "control_performance", {"command": "top"})
            with server.performance.condition:
                self.assertTrue(server.performance.condition.wait_for(
                    lambda: server.performance.clients[browser]["pending"] is not None, timeout=3))
            item = server.performance.poll(browser, before["song_id"], "performance", True)["commands"][0]
            self.assertFalse(future.done())
            self.assertEqual(server.performance.poll(other, before["song_id"], "performance", True)["commands"], [])
            with self.assertRaises(Invalid):
                server.performance.ack(other, item["id"], True, "wrong browser")
            server.performance.ack(browser, item["id"], True, "done")
            self.assertTrue(future.result(timeout=3)["performed"])
        newer = server.store.act("new_song", {"title": "New open song"}, before["revision"])
        with self.assertRaisesRegex(Invalid, "song changed"):
            server.execute_agent_tool("control_performance", {"command": "top"})
        self.assertEqual(server.store.read(), newer)

    def test_account_http_requires_access_and_exact_local_host(self):
        for path in ("/api/agent/account",):
            self.assertEqual(self.api(path, auth=False)[0], 401)
            self.assertEqual(self.api(path, host="attacker.invalid")[0], 403)
        self.assertEqual(self.records(self.home, "launch"), [])
        status, snapshot = self.api("/api/agent/account")
        self.assertEqual(status, 200)
        self.assert_snapshot(snapshot)

    def test_account_mutations_require_exact_origin_auth_and_json_object(self):
        for path, body in (("/api/agent/login", {"method": "browser"}),
                           ("/api/agent/login/cancel", {}), ("/api/agent/logout", {})):
            with self.subTest(path=path):
                self.assertEqual(self.api(path, body, auth=False)[0], 401)
                self.assertEqual(self.api(path, body, origin=False)[0], 403)
                self.assertEqual(self.api(path, body, origin="https://attacker.invalid")[0], 403)
                self.assertEqual(self.api(path, body, host="attacker.invalid")[0], 403)
                self.assertEqual(self.api(path, body, content_type="text/plain")[0], 415)
                self.assertEqual(self.api(path, raw=b"[]")[0], 400)
                self.assertEqual(self.api(path, raw=b"{broken")[0], 400)
        for body in ({}, {"method": "browser", "extra": True}, {"method": "apiKey"}):
            self.assertEqual(self.api("/api/agent/login", body)[0], 400)
        for path in ("/api/agent/login/cancel", "/api/agent/logout"):
            self.assertEqual(self.api(path, {"extra": True})[0], 400)
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_forwarded_or_nonloopback_account_controls_are_rejected(self):
        # A genuine loopback listener cannot create a nonloopback source in
        # this test. Exercise the same handler guard with explicit synthetic
        # remote peer and Host values; no account call is made.
        for remote in ("192.0.2.1", "198.51.100.2", "not-an-ip"):
            handler = object.__new__(Handler)
            handler.server = self.server
            handler.client_address = (remote, 12345)
            handler.headers = {"Host": f"127.0.0.1:{self.port}", "Origin": self.origin}
            handler.json = Mock()
            self.assertFalse(handler.local_agent_auth(mutation=True))
            self.assertEqual(handler.json.call_args.args[1], 403)
        self.server.allowed_hosts.add("shared.example.invalid")
        self.assertEqual(self.api("/api/agent/account", host="shared.example.invalid")[0], 403)
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_public_proxy_cannot_use_local_host_and_stripped_forwarding_headers(self):
        # A public-origin deployment cannot distinguish a remote request whose
        # proxy rewrites Host and strips forwarding metadata. Disable account
        # controls for the entire deployment instead of trusting those headers.
        root, home, _, binary = self.make_fixture()
        server = AppServer(("127.0.0.1", 0), root / "public-data", "/missing", "/missing",
                           public_origin="https://shared.example.invalid",
                           agent_backend="codex", codex_binary=binary, codex_home=home)
        self.addCleanup(server.server_close)
        handler = object.__new__(Handler)
        handler.server = server
        handler.client_address = ("127.0.0.1", 12345)
        handler.headers = {"Host": f"127.0.0.1:{server.server_address[1]}",
                           "Origin": f"http://127.0.0.1:{server.server_address[1]}"}
        handler.json = Mock()
        for mutation in (False, True):
            self.assertFalse(handler.local_agent_auth(mutation=mutation))
            self.assertEqual(handler.json.call_args.args[1], 403)
        self.assertEqual(self.records(home, "launch"), [])

    def test_forwarded_headers_and_cross_origin_account_reads_fail_closed(self):
        handler = object.__new__(Handler)
        handler.server = self.server
        handler.client_address = ("127.0.0.1", 12345)
        handler.json = Mock()
        for name in ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP"):
            handler.headers = {"Host": f"127.0.0.1:{self.port}", name: "synthetic"}
            self.assertFalse(handler.local_agent_auth())
            self.assertEqual(handler.json.call_args.args[1], 403)
        self.assertEqual(self.api("/api/agent/account", origin="https://attacker.invalid")[0], 403)
        self.assertEqual(self.records(self.home, "launch"), [])

    def test_valid_account_http_mutations_dispatch_to_the_selected_backend(self):
        with patch.object(self.server.agent, "login", return_value={"fixture": "login"}) as login, \
             patch.object(self.server.agent, "cancel_login", return_value={"fixture": "cancel"}) as cancel, \
             patch.object(self.server.agent, "logout", return_value={"fixture": "logout"}) as logout:
            self.assertEqual(self.api("/api/agent/login", {"method": "device"}), (200, {"fixture": "login"}))
            self.assertEqual(self.api("/api/agent/login/cancel", {}), (200, {"fixture": "cancel"}))
            self.assertEqual(self.api("/api/agent/logout", {}), (200, {"fixture": "logout"}))
            login.assert_called_once_with("device")
            cancel.assert_called_once_with()
            logout.assert_called_once_with()

    def test_stale_http_chat_is_rejected_before_any_agent_process(self):
        before = self.server.store.read()
        newer = self.server.store.act("new_song", {"title": "Current"}, before["revision"])
        status, _ = self.api("/api/chat", {
            "message": "Edit", "selected_line_ids": [],
            "song_id": before["song_id"], "expected_revision": before["revision"]})
        self.assertEqual(status, 409)
        self.assertEqual(self.server.store.read(), newer)
        self.assertEqual(self.records(self.home, "launch"), [])


if __name__ == "__main__":
    unittest.main()