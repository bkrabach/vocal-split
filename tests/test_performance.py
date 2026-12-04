"""Browser command acknowledgment boundaries. Temp SQLite/HTTP only; no providers."""
import json
import tempfile
import threading
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from vocal_split.agent import Agent, TRUSTED_TOOLS
from vocal_split.app_tools import EXTRA_TOOLS, execute_app_tool
from vocal_split.domain import Invalid, Store
from vocal_split.live import LiveCalls
from vocal_split.performance import Performance, browser_uuid
from vocal_split.server import AppServer


def uid():
    return str(uuid.uuid4())


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.song = uid()
        self.browser, self.other = uid(), uid()
        self.broker = Performance(lambda: self.song, ttl=0.5)
        self.pool = ThreadPoolExecutor(max_workers=2)
        self.addCleanup(self.pool.shutdown)
        self.addCleanup(self.broker.shutdown)
        self.poll()

    def poll(self, **kwargs):
        return self.broker.poll(kwargs.get("client", self.browser), kwargs.get("song", self.song),
                                kwargs.get("mode", "performance"), kwargs.get("visible", True))

    def begin(self, command="start"):
        future = self.pool.submit(self.broker.issue, self.browser, self.song, command)
        with self.broker.condition:
            self.assertTrue(self.broker.condition.wait_for(
                lambda: self.broker.clients[self.browser]["pending"] is not None, timeout=2))
        item = self.poll()["commands"][0]
        return future, item

    def ack(self, item, **kwargs):
        return self.broker.ack(self.browser, item["id"], kwargs.get("ok", True),
                               kwargs.get("detail", "done"), kwargs.get("state"))

    def test_waits_for_ack_and_targets_exact_browser(self):
        self.poll(client=self.other)
        future, item = self.begin()
        self.assertFalse(future.done())
        self.assertEqual(self.poll(client=self.other), {"commands": []})
        with self.assertRaises(Invalid):
            self.broker.ack(self.other, item["id"], True, "done")
        self.assertEqual(self.poll()["commands"], [item], "Delivery may repeat; browser deduplicates IDs")
        self.assertLessEqual(item["expires_at"], int(time.time() * 1000) + 500)
        self.ack(item, state={"scrolling": True, "top": 12.5})
        result = future.result(timeout=2)
        self.assertTrue(result["performed"])
        self.assertEqual(result["state"], {"scrolling": True, "top": 12.5})
        self.assertEqual(self.poll(), {"commands": []})

    def test_expiry_and_restart_do_not_replay(self):
        self.broker.ttl = 0.03
        future, item = self.begin("top")
        with self.assertRaisesRegex(Invalid, "not confirmed.*automatically replayed"):
            future.result(timeout=2)
        self.assertEqual(self.poll(), {"commands": []})
        with self.assertRaisesRegex(Invalid, "expired"):
            self.ack(item)
        restarted = Performance(lambda: self.song)
        self.addCleanup(restarted.shutdown)
        self.assertEqual(restarted.poll(self.browser, self.song, "performance", True), {"commands": []})
        with self.assertRaises(Invalid):
            restarted.ack(self.browser, item["id"], True, "done")

    def test_slow_song_read_cannot_diverge_deadlines_or_deliver_expired(self):
        self.broker.ttl = 0.15
        def slow_song():
            time.sleep(0.08)
            return self.song
        self.broker.current_song = slow_song
        future = self.pool.submit(self.broker.issue, self.browser, self.song, "top")
        with self.broker.condition:
            self.assertTrue(self.broker.condition.wait_for(
                lambda: self.broker.clients[self.browser]["pending"] is not None, timeout=2))
            pending = self.broker.clients[self.browser]["pending"]
            monotonic_remaining = pending["deadline"] - time.monotonic()
            wall_remaining = pending["expires_at"] / 1000 - time.time()
            self.assertLess(abs(monotonic_remaining - wall_remaining), 0.025)
        # This poll's song check crosses the pending deadline.
        def slower_song():
            time.sleep(0.18)
            return self.song
        self.broker.current_song = slower_song
        self.assertEqual(self.poll(), {"commands": []})
        with self.assertRaisesRegex(Invalid, "not confirmed"):
            future.result(timeout=2)

    def test_one_pending_and_duplicate_ack_exact_outcome(self):
        future, item = self.begin("pause")
        with self.assertRaisesRegex(Invalid, "still awaiting"):
            self.broker.issue(self.browser, self.song, "top")
        receipt = self.ack(item)
        self.assertEqual(receipt, self.ack(item))
        with self.assertRaisesRegex(Invalid, "different acknowledgment"):
            self.ack(item, detail="different")
        with self.assertRaises(Invalid):
            self.ack(item, ok=False)
        self.assertTrue(future.result(timeout=2)["performed"])

    def test_failure_ack_is_not_tool_success_or_replayed(self):
        future, item = self.begin()
        self.ack(item, ok=False, detail="blocking modal")
        self.assertFalse(self.ack(item, ok=False, detail="blocking modal")["ok"])
        with self.assertRaisesRegex(Invalid, "did not perform"):
            future.result(timeout=2)
        self.assertEqual(self.poll(), {"commands": []})

    def test_stale_song_rejected_at_issue_and_ack(self):
        with self.assertRaisesRegex(Invalid, "song changed"):
            self.broker.issue(self.browser, uid(), "top")
        future, item = self.begin()
        self.song = uid()
        with self.assertRaisesRegex(Invalid, "context changed"):
            self.ack(item)
        with self.assertRaisesRegex(Invalid, "not confirmed"):
            future.result(timeout=2)
        self.assertEqual(self.poll(), {"commands": []})

    def test_navigation_or_hidden_heartbeat_cancels_pending(self):
        for kwargs in ({"visible": False}, {"song": uid()}, {"mode": "assignment"}):
            self.poll()
            future, item = self.begin()
            try:
                self.poll(**kwargs)
            except Invalid:
                pass
            with self.assertRaisesRegex(Invalid, "not confirmed"):
                future.result(timeout=2)
            with self.assertRaises(Invalid):
                self.ack(item)

    def test_assignment_start_rejected_pause_and_top_allowed(self):
        self.poll(mode="assignment")
        with self.assertRaisesRegex(Invalid, "Open Performance mode"):
            self.broker.issue(self.browser, self.song, "start")
        for command in ("pause", "top"):
            # Do not use begin(): keep the assignment heartbeat.
            future = self.pool.submit(self.broker.issue, self.browser, self.song, command)
            with self.broker.condition:
                self.assertTrue(self.broker.condition.wait_for(
                    lambda: self.broker.clients[self.browser]["pending"] is not None, timeout=2))
            item = self.poll(mode="assignment")["commands"][0]
            self.ack(item)
            self.assertTrue(future.result(timeout=2)["performed"])

    def test_disconnected_stale_hidden_and_missing_browser(self):
        for client in (None, uid()):
            with self.assertRaises(Invalid):
                self.broker.issue(client, self.song, "top")
        self.poll(visible=False)
        with self.assertRaisesRegex(Invalid, "visible"):
            self.broker.issue(self.browser, self.song, "pause")
        self.poll()
        self.broker.clients[self.browser]["heartbeat"] -= 11
        with self.assertRaisesRegex(Invalid, "not active"):
            self.broker.issue(self.browser, self.song, "top")
        self.assertNotIn(self.browser, self.broker.clients)

    def test_capacity_and_stale_registry_reaping(self):
        self.broker.max_clients = 2
        self.poll(client=self.other)
        with self.assertRaisesRegex(Invalid, "Too many"):
            self.poll(client=uid())
        self.broker.clients[self.other]["heartbeat"] -= 11
        self.poll(client=uid())
        self.assertEqual(len(self.broker.clients), 2)

    def test_uuid_and_ack_shape_validation(self):
        for bad in (None, "x", uid().upper(), 12, "f" * 10000):
            with self.assertRaises(Invalid):
                browser_uuid(bad)
        self.assertIsNone(browser_uuid(None, optional=True))
        self.assertEqual(browser_uuid(self.browser), self.browser)
        for args in ((self.browser, self.song, "performance", "true"),
                     ("bad", self.song, "performance", True),
                     (self.browser, "", "performance", True)):
            with self.assertRaises(Invalid):
                self.broker.poll(*args)
        future, item = self.begin()
        for state in ({"scrolling": True, "top": float("nan")}, {"scrolling": True, "top": -1},
                      {"scrolling": 1, "top": 0}, {"scrolling": True, "top": 0, "lyrics": "no"}):
            with self.assertRaisesRegex(Invalid, "scroll state"):
                self.ack(item, state=state)
        self.ack(item)
        future.result(timeout=2)

    def test_shutdown_wakes_waiters_and_closes_admission(self):
        future, item = self.begin()
        self.broker.shutdown()
        with self.assertRaisesRegex(Invalid, "not confirmed"):
            future.result(timeout=1)
        for operation in (lambda: self.poll(), lambda: self.ack(item),
                          lambda: self.broker.issue(self.browser, self.song, "top")):
            with self.assertRaisesRegex(Invalid, "shutting down"):
                operation()


class PerformanceHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.server = AppServer(("127.0.0.1", 0), root / "data", root / "missing-runtime", root / "home")
        self.server.performance.ttl = 0.4
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.browser, self.other = uid(), uid()
        self.song = self.server.store.read()["song_id"]
        self.pool = ThreadPoolExecutor(max_workers=2)

    def tearDown(self):
        self.server.performance.shutdown()
        self.pool.shutdown()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.temp.cleanup()

    def api(self, path, body=None, mcp=False, headers=None):
        token = self.server.mcp_token if mcp else self.server.access
        h = {"Authorization": "Bearer " + token, "Origin": self.base}
        if body is not None:
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        request = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, headers=h)
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def poll(self, client=None):
        return self.api("/api/performance?" + urlencode({"client_id": client or self.browser, "song_id": self.song,
                                                        "mode": "performance", "visible": "true"}))

    def mcp(self, args=None):
        return self.api("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "control_performance", "arguments": args or {"command": "top"}}}, mcp=True)

    def bind_agent_request(self):
        self.server.agent.request_browser_id = self.browser
        self.server.agent.request_song_id = self.song

    def test_real_mcp_waits_for_target_ack_and_keeps_sqlite_unchanged(self):
        before = self.server.store.read()
        self.assertEqual(self.poll()[0], 200)
        self.poll(self.other)
        self.bind_agent_request()
        future = self.pool.submit(self.mcp)
        broker = self.server.performance
        with broker.condition:
            self.assertTrue(broker.condition.wait_for(lambda: broker.clients[self.browser]["pending"] is not None, timeout=2))
        command = self.poll()[1]["commands"][0]
        self.assertEqual(self.poll(self.other)[1], {"commands": []})
        self.assertFalse(future.done())
        body = {"client_id": self.browser, "id": command["id"], "ok": True, "detail": "Executed in browser",
                "state": {"scrolling": False, "top": 0}}
        self.assertEqual(self.api("/api/performance/ack", body)[0], 200)
        status, response = future.result(timeout=2)
        self.assertEqual(status, 200)
        self.assertFalse(response["result"]["isError"])
        result = json.loads(response["result"]["content"][0]["text"])
        self.assertTrue(result["performed"])
        self.assertEqual(result["state"]["top"], 0)
        self.assertEqual(self.api("/api/performance/ack", body)[0], 200)
        self.assertEqual(self.api("/api/performance/ack", {**body, "ok": False})[0], 409)
        self.assertEqual(self.server.store.read(), before)
        self.assertEqual(Store(self.server.store.path).read(), before)
        events = self.server.capture.export()["events"]
        types = [e["event_type"] for e in events]
        self.assertIn("performance.requested", types)
        self.assertIn("performance.completed", types)
        self.assertNotIn("Executed in browser", json.dumps(events))

    def test_real_mcp_unacked_failure_no_late_delivery_or_target_override(self):
        self.server.performance.ttl = 0.03
        self.poll()
        self.bind_agent_request()
        status, response = self.mcp()
        self.assertEqual(status, 200)
        self.assertTrue(response["result"]["isError"])
        self.assertIn("not confirmed", response["result"]["content"][0]["text"])
        self.assertEqual(self.poll()[1], {"commands": []})
        self.assertTrue(self.mcp({"command": "start", "client_id": self.other})[1]["result"]["isError"])
        self.server.agent.request_browser_id = None
        self.assertTrue(self.mcp()[1]["result"]["isError"])
        self.assertIn("performance.not_confirmed", [e["event_type"] for e in self.server.capture.export()["events"]])

    def test_http_auth_origin_and_admission_validation(self):
        self.assertEqual(self.api("/api/performance?client_id=x")[0], 400)
        query = "/api/performance?" + urlencode({"client_id": self.browser, "song_id": self.song,
                                              "mode": "performance", "visible": "true"})
        self.assertEqual(self.api(query, headers={"Authorization": "Bearer wrong"})[0], 401)
        body = {"client_id": self.browser, "id": uid(), "ok": True, "detail": "done"}
        self.assertEqual(self.api("/api/performance/ack", body, headers={"Origin": "https://untrusted.invalid"})[0], 403)
        self.assertEqual(self.api("/api/performance/ack", body, headers={"Authorization": "Bearer wrong"})[0], 401)
        self.assertEqual(self.api("/api/chat", {"browser_id": "not-a-uuid"})[0], 400)
        self.assertEqual(self.api("/api/live/calls", {"browser_id": "not-a-uuid"})[0], 400)
        self.assertEqual(len(self.server.performance.clients), 0)

    def test_chat_binds_optional_browser_from_http_not_model(self):
        doc = self.server.store.read()
        with patch.object(self.server.agent, "chat", return_value="no provider") as chat:
            status, _ = self.api("/api/chat", {"message": "top please", "song_id": self.song,
                                             "expected_revision": doc["revision"], "browser_id": self.browser})
            self.assertEqual(status, 200)
            self.assertEqual(chat.call_args.kwargs["browser_id"], self.browser)


class AgentRoutingTests(unittest.TestCase):
    def test_agent_request_target_is_bound_under_lock_and_restored(self):
        with tempfile.TemporaryDirectory() as root:
            agent = Agent(Path(root) / "runtime", Path(root) / "home", root, "http://unused/mcp", "test")
            browser, song, old = uid(), uid(), uid()
            agent.request_browser_id = old
            async def fake_chat(message, selection):
                self.assertTrue(agent.lock.locked())
                self.assertEqual(agent.request_browser_id, browser)
                self.assertEqual(agent.request_song_id, song)
                return "ack"
            agent._chat = fake_chat
            try:
                self.assertEqual(agent.chat("top", [], browser_id=browser, expected_song_id=song), "ack")
                self.assertEqual(agent.request_browser_id, old)
                self.assertIsNone(agent.request_song_id)
                async def failed(message, selection):
                    raise RuntimeError("no provider")
                agent._chat = failed
                with self.assertRaises(Invalid):
                    agent.chat("pause", [], browser_id=browser, expected_song_id=song)
                self.assertEqual(agent.request_browser_id, old)
            finally:
                agent.close()
        self.assertIn("control_performance", TRUSTED_TOOLS)
        tool = next(t for t in EXTRA_TOOLS if t["name"] == "control_performance")
        self.assertFalse(tool["annotations"]["readOnlyHint"])
        self.assertEqual(set(tool["inputSchema"]["properties"]), {"command"})

    def test_live_delegation_uses_frozen_create_browser_not_provider_event(self):
        with tempfile.TemporaryDirectory() as root:
            store = Store(Path(root) / "state.db")
            captured = []
            def chat(message, selection, **kwargs):
                captured.append(kwargs)
                return "Browser confirmed scrolling."
            agent = SimpleNamespace(chat=chat, status=lambda: {"available": True})
            live = LiveCalls(store, agent, client_factory=lambda: self.fail("No provider calls"))
            live._send = lambda *args: None
            call = {"status": "connected", "browser_id": uid(), "id": uid()}
            try:
                live._delegate(call, "delegation", [], [{"role": "user", "text": "top", "input_sequence": 1,
                                                        "browser_id": uid()}], 0, 1, store.read()["song_id"])
                self.assertEqual(captured[0]["browser_id"], call["browser_id"])
                self.assertEqual(captured[0]["expected_song_id"], store.read()["song_id"])
                with self.assertRaisesRegex(Invalid, "UUID"):
                    live.create({"browser_id": "not-valid"})
            finally:
                live.shutdown()

    def test_control_tool_rejects_extra_targets_and_captures_before_issue(self):
        broker = SimpleNamespace(issue=lambda *args: self.fail("Must not send a command"))
        with self.assertRaises(Invalid):
            execute_app_tool(None, None, None, "control_performance", {"command": "top", "client_id": uid()}, performance=broker)
        capture = SimpleNamespace(record=lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("capture failed")))
        with self.assertRaisesRegex(RuntimeError, "capture failed"):
            execute_app_tool(None, capture, "review", "control_performance", {"command": "top"}, performance=broker)


if __name__ == "__main__":
    unittest.main()
