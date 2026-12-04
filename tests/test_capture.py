"""Offline evidence/storage and official-ACP callback integration checks."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from acp.schema import (AgentMessageChunk, AgentThoughtChunk, PermissionOption,
                        TextContentBlock, ToolCallProgress, ToolCallStart, ToolCallUpdate)

from vocal_split.agent import Agent, INSTRUCTIONS
from vocal_split.capture import Capture, MAX_PAYLOAD_BYTES, MAX_TEXT_BYTES, sanitize
from vocal_split.domain import Invalid


class CaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "private" / "review.sqlite3"
        self.capture = Capture(self.path)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.capture.close)

    def test_durable_private_feedback_and_correlations(self):
        session = self.capture.new_session("live", {"song_id": "song-1", "revision": 4})
        event_id = self.capture.record(session, "tool.completed",
            {"role": "tool", "success": True, "tool_id": "tool-1", "delegation_id": "del-1",
             "song_id": "song-1", "revision": 5}, source="Constellation", correlation_id="req-1")
        self.capture.feedback(session, "The lyric text needs to be larger", {"actor": "human"})
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.path.parent).st_mode & 0o777, 0o700)
        self.capture.close()
        self.capture = Capture(self.path)
        self.addCleanup(self.capture.close)
        sessions = self.capture.sessions()
        self.assertEqual((sessions[0]["event_count"], sessions[0]["feedback_count"]), (2, 1))
        self.assertEqual(sessions[0]["metadata"]["song_id"], "song-1")
        events = self.capture.events(session)["events"]
        self.assertEqual(events[0]["id"], event_id)
        self.assertEqual(events[0]["source"], "Constellation")
        self.assertEqual(events[0]["correlation_id"], "req-1")
        self.assertIn("+00:00", events[0]["timestamp"])
        self.assertTrue(events[1]["payload"]["feedback"])
        exported = self.capture.export(session)
        self.assertFalse(exported["incomplete"])
        self.assertEqual(exported["total_events"], 2)
        self.assertIn("privacy", exported)
        json.dumps(exported)

    def test_nested_secrets_text_audio_thoughts_and_opaque_objects_never_persist(self):
        session = self.capture.new_session("chat", {"api_key": "metadata-canary"})
        payload = {"text": "feedback: api_key=plain-canary Bearer bearer-canary\nCookie: cookie-canary\n"
                           "<think>private-canary</think> make buttons bigger sk-realistic-canary",
                   "nested": [{"OPENAI_API_KEY": "nested-canary", "Authorization": "auth-canary",
                               "audio": "audio-canary", "sdp": "sdp-canary",
                               "private_thoughts": "thought-canary", "env": {"X": "env-canary"},
                               "provider_payload": {"raw": "opaque-canary"}}],
                   "binary": b"binary-canary", "sdp_text": "v=0\nm=audio 9 UDP/TLS\nsdp-inline-canary",
                   "blocks": [{"type": "audio", "data": "typed-audio-canary"},
                              {"type": "agent_thought_chunk", "content": "typed-thought-canary"},
                              {"name": "Authorization", "value": "header-canary"}],
                   "header_text": "Authorization: Basic basic-canary"}
        self.capture.record(session, "test", payload)
        self.capture.close()
        raw = self.path.read_bytes()
        for secret in ("metadata-canary", "plain-canary", "bearer-canary", "cookie-canary",
                       "private-canary", "sk-realistic-canary", "nested-canary", "auth-canary",
                       "audio-canary", "sdp-canary", "thought-canary", "env-canary",
                       "opaque-canary", "binary-canary", "sdp-inline-canary", "typed-audio-canary",
                       "typed-thought-canary", "header-canary", "basic-canary"):
            self.assertNotIn(secret.encode(), raw)
        self.assertIn(b"make buttons bigger", raw)

    def test_text_array_object_and_total_bounds_are_explicit(self):
        text = "a" * (MAX_TEXT_BYTES + 1)
        truncated = sanitize({"text": text})["text"]
        self.assertTrue(truncated["_truncated"])
        digest = hashlib.sha256(json.dumps(text, ensure_ascii=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(truncated["sha256"], digest)
        self.assertEqual(len(truncated["text"]), MAX_TEXT_BYTES)
        for value in ([1] * 201, {str(i): i for i in range(201)}):
            self.assertTrue(sanitize(value)["_truncated"])
        huge = sanitize({"text" + str(i): "x" * 16_000 for i in range(100)})
        self.assertTrue(huge["_truncated"])
        self.assertEqual(huge["reason"], "payload_bytes")
        self.assertLess(len(json.dumps(huge).encode()), MAX_PAYLOAD_BYTES)

    def test_common_secret_keys_and_json_encoded_tool_text_are_redacted(self):
        value = {"secret_key": "one-canary", "AWS_SECRET_ACCESS_KEY": "two-canary",
                 "api_token": "three-canary", "public": "kept",
                 "result": json.dumps({"token": "four-canary", "environment": {"X": "five-canary"},
                                      "content": [{"type": "audio", "data": "six-canary"}]})}
        dump = json.dumps(sanitize(value))
        self.assertNotIn("canary", dump)
        self.assertIn("kept", dump)

    def test_paging_export_caps_and_invalid_queries(self):
        session = self.capture.new_session("chat")
        other = self.capture.new_session("live")
        for i in range(5):
            self.capture.record(session, "message", {"text": str(i)})
            self.capture.record(other, "message", {"text": "other"})
        first = self.capture.events(session, limit=2)
        second = self.capture.events(session, limit=2, after=first["next_after"])
        third = self.capture.events(session, after=second["next_after"])
        self.assertTrue(first["has_more"])
        self.assertFalse(third["has_more"])
        self.assertEqual([e["payload"]["text"] for page in (first, second, third) for e in page["events"]],
                         ["0", "1", "2", "3", "4"])
        self.assertEqual(len(self.capture.sessions(limit=1, offset=1)), 1)
        with patch("vocal_split.capture.MAX_EXPORT_EVENTS", 2):
            exported = self.capture.export(session)
        self.assertTrue(exported["incomplete"])
        self.assertEqual(len(exported["events"]), 2)
        self.assertEqual(exported["total_events"], 5)
        with patch("vocal_split.capture.MAX_EXPORT_BYTES", 1):
            self.assertTrue(self.capture.export()["incomplete"])
        for f in (lambda: self.capture.events("missing"), lambda: self.capture.export("missing"),
                  lambda: self.capture.events(session, after=-1),
                  lambda: self.capture.sessions(limit=True),
                  lambda: self.capture.record("missing", "event", {})):
            with self.assertRaises((ValueError, sqlite3.IntegrityError)):
                f()

    def test_concurrent_instances_and_threads(self):
        session = self.capture.new_session("chat")
        with Capture(self.path) as second:
            with ThreadPoolExecutor(max_workers=8) as pool:
                ids = list(pool.map(
                    lambda i: (self.capture if i % 2 else second).record(session, "event", {"n": i}),
                    range(100)))
        self.assertEqual(len(set(ids)), 100)
        events = self.capture.events(session, limit=500)["events"]
        self.assertEqual(len(events), 100)
        self.assertEqual(len({e["seq"] for e in events}), 100)
        self.capture.close()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            self.capture.new_session("chat")

    def test_reject_symlink_and_fix_existing_permissions(self):
        self.path.chmod(0o644)
        self.path.parent.chmod(0o755)
        with Capture(self.path):
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        link = Path(self.tmp.name) / "link"
        link.symlink_to(self.path)
        with self.assertRaises(ValueError):
            Capture(link)


class FakeConnection:
    def __init__(self, agent, *, fail_after_effect=False, capture_failure=False):
        self.agent = agent
        self.prompts = 0
        self.closed = False
        self.fail_after_effect = fail_after_effect
        self.capture_failure = capture_failure

    async def prompt(self, **kwargs):
        self.prompts += 1
        if self.fail_after_effect:
            raise RuntimeError("provider disconnected after possible edit")
        await self.agent.client.session_update("acp-test", AgentMessageChunk(content=TextContentBlock(text="Noted.")))
        if self.capture_failure:
            # Simulate an ACP dispatcher swallowing a failed notification.
            self.agent.capture.close()
            try:
                await self.agent.client.session_update("acp-test", AgentMessageChunk(content=TextContentBlock(text="after")))
            except RuntimeError:
                pass
        return SimpleNamespace(stop_reason="end_turn")

    async def close(self):
        self.closed = True


class AgentCaptureTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.capture = Capture(Path(self.tmp.name) / "review" / "review.sqlite3")
        self.agent = Agent("/not-started", self.tmp.name, self.tmp.name, "http://not-used", "never-log-token",
                           capture=self.capture)
        self.connection = FakeConnection(self.agent)
        async def start():
            self.agent.conn = self.connection
            self.agent.session = "acp-test"
        self.agent._start = start
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self.capture.close)
        self.addCleanup(self.agent.close)

    def test_chat_records_public_transcript_reuses_session_and_unique_requests(self):
        self.assertEqual(self.agent.chat("Please use larger text.", ["line-1"]), "Noted.")
        self.assertEqual(self.agent.chat("Thanks", []), "Noted.")
        sessions = self.capture.sessions()
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["metadata"]["protocol"], "ACP")
        events = self.capture.events(sessions[0]["id"])["events"]
        self.assertEqual(len({e["correlation_id"] for e in events}), 2)
        user = next(e for e in events if e["event_type"] == "chat.user")
        self.assertEqual(user["payload"]["selected_line_ids"], ["line-1"])
        self.assertEqual(user["source"], "human")
        self.assertIn("chat.assistant", [e["event_type"] for e in events])
        self.assertNotIn("never-log-token", json.dumps(self.capture.export()))
        self.assertIn("Never interpret feedback as a lyric edit", INSTRUCTIONS)

    def test_failed_capture_blocks_effect_and_is_sticky(self):
        self.capture.close()
        with self.assertRaisesRegex(Invalid, "not submitted"):
            self.agent.chat("Edit", [])
        with self.assertRaises(Invalid):
            self.agent.chat("Edit", [])
        self.assertEqual(self.connection.prompts, 0)
        self.assertIsNone(self.agent.thread)

    def test_post_effect_failure_is_unknown_and_not_replayed(self):
        self.connection.fail_after_effect = True
        with self.assertRaisesRegex(Invalid, "outcome is unknown; review the saved sheet"):
            self.agent.chat("Edit", [])
        self.assertEqual(self.connection.prompts, 1)
        error = self.capture.events(self.agent.review_session_id)["events"][-1]
        self.assertEqual(error["event_type"], "chat.error")
        self.assertEqual(error["payload"]["outcome"], "unknown")

    def test_capture_failure_swallowed_by_notification_dispatch_is_not_success(self):
        self.connection.capture_failure = True
        with self.assertRaisesRegex(Invalid, "unknown after submission"):
            self.agent.chat("Edit", [])
        self.assertEqual(self.connection.prompts, 1)

    def test_passed_session_groups_voice_delegation_and_chat_without_new_session(self):
        session = self.capture.new_session("live", {"live_session_id": "live-1"})
        self.agent.review_session_id = session
        self.agent.chat("Voice text", [])
        self.assertEqual(len(self.capture.sessions()), 1)
        self.assertEqual(self.capture.events(session)["events"][0]["event_type"], "chat.user")

    def test_per_request_live_context_restores_typed_session_and_keeps_correlation(self):
        self.agent.chat("Typed", [])
        typed = self.agent.review_session_id
        live = self.capture.new_session("live")
        self.agent.chat("Voice", [], review_session_id=live, correlation_id="live-delegation-1")
        self.assertEqual(self.agent.review_session_id, typed)
        self.assertTrue(all(e["correlation_id"] == "live-delegation-1"
                            for e in self.capture.events(live)["events"]))
        self.agent.chat("Typed again", [])
        self.assertEqual(self.capture.sessions()[1]["id"], typed)

    def test_request_song_context_is_visible_during_prompt_and_restored_on_failure(self):
        seen = []
        async def prompt(**kwargs):
            seen.append(self.agent.request_song_id)
            raise RuntimeError("disconnected")
        self.connection.prompt = prompt
        self.agent.request_song_id = "previous"
        with self.assertRaises(Invalid):
            self.agent.chat("Edit song", [], expected_song_id="admitted-song")
        self.assertEqual(seen, ["admitted-song"])
        self.assertEqual(self.agent.request_song_id, "previous")
        user = self.capture.events(self.agent.review_session_id)["events"][0]
        self.assertEqual(user["payload"]["song_id"], "admitted-song")

    def test_timeout_and_concurrent_cleanup_reap_terminate_ignoring_child(self):
        class Process:
            returncode = None
            terminated = 0
            killed = 0
            def __init__(self):
                self.exited = None
            def terminate(self):
                self.terminated += 1
            def kill(self):
                self.killed += 1
                self.returncode = -9
                self.exited.set()
            async def wait(self):
                if self.exited is None:
                    self.exited = asyncio.Event()
                await self.exited.wait()
                return self.returncode
        process = Process()
        self.agent.process = process
        async def prompt(**kwargs):
            await asyncio.Event().wait()
        self.connection.prompt = prompt
        with patch("vocal_split.agent.CHAT_TIMEOUT", .03), patch("vocal_split.agent.TERM_TIMEOUT", .03):
            with self.assertRaisesRegex(Invalid, "unknown"):
                self.agent.chat("Edit", [])
        self.assertEqual((process.terminated, process.killed), (1, 1))
        self.assertEqual(process.returncode, -9)
        self.assertIsNone(self.agent.process)
        self.assertTrue(self.agent._cleanup_task.done())
        self.assertTrue(self.connection.closed)

    def test_split_stream_secrets_are_redacted_in_joined_reply_and_partial_failure(self):
        async def prompt(**kwargs):
            for chunk in ("api_key=", "split-sensitive-canary"):
                await self.agent.client.session_update("acp-test", AgentMessageChunk(
                    content=TextContentBlock(text=chunk)))
            return SimpleNamespace(stop_reason="end_turn")
        self.connection.prompt = prompt
        self.agent.chat("Hello", [])
        self.assertNotIn("split-sensitive-canary", json.dumps(self.capture.export()))
        async def failing_prompt(**kwargs):
            for chunk in ("api_key=", "partial-sensitive-canary"):
                await self.agent.client.session_update("acp-test", AgentMessageChunk(
                    content=TextContentBlock(text=chunk)))
            raise RuntimeError("connection lost")
        self.connection.prompt = failing_prompt
        with self.assertRaisesRegex(Invalid, "unknown"):
            self.agent.chat("Hello again", [])
        exported = self.capture.export()
        self.assertNotIn("partial-sensitive-canary", json.dumps(exported))
        partial = next(e for e in exported["events"] if e["event_type"] == "chat.assistant_partial")
        self.assertEqual(partial["payload"]["outcome"], "incomplete")


class ACPCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.capture = Capture(Path(self.tmp.name) / "review.sqlite3")
        self.agent = Agent("/not-started", self.tmp.name, self.tmp.name, "not-used", "never-log-token", capture=self.capture)
        self.agent.session = "acp-test"
        self.agent.review_correlation_id = "request-1"
        self.agent.client.chunks = []
        self.identity = {"version": 1, "kind": "mcp", "server": "vocal_split", "name": "report_feedback"}
        self.call = {"toolCallId": "tool-1", "title": "Feedback",
                     "_meta": {"com.microsoft.amplifier.tool": self.identity}}
        self.options = [PermissionOption(option_id="yes", name="Allow", kind="allow_once")]

    async def asyncTearDown(self):
        self.agent.close()
        self.capture.close()
        self.tmp.cleanup()

    async def test_public_tool_announcement_args_results_and_resolved_permissions(self):
        client = self.agent.client
        denied = await client.request_permission("acp-test", ToolCallUpdate.model_validate(self.call), self.options)
        self.assertEqual(denied.outcome.outcome, "cancelled")
        await client.session_update("acp-test", ToolCallStart.model_validate({
            **self.call, "rawInput": {"text": "Bigger lyric font", "api_key": "secret-canary"}}))
        allowed = await client.request_permission("acp-test", ToolCallUpdate.model_validate(self.call), self.options)
        self.assertEqual(allowed.outcome.outcome, "selected")
        await client.session_update("acp-test", ToolCallProgress.model_validate({
            "toolCallId": "tool-1", "status": "completed",
            "rawOutput": {"success": True, "content": [{"type": "audio", "data": "raw-audio-canary"}]},
            "content": [{"type": "content", "content": {"type": "text", "text": "Feedback saved"}},
                        {"type": "content", "content": {"type": "audio", "data": "audio-canary", "mimeType": "audio/wav"}}]}))
        wrong_session = await client.request_permission("other", ToolCallUpdate.model_validate(self.call), self.options)
        self.assertEqual(wrong_session.outcome.outcome, "cancelled")
        events = self.capture.events(self.agent.review_session_id)["events"]
        self.assertEqual([e["payload"]["allowed"] for e in events if e["event_type"] == "acp.permission"],
                         [False, True, False])
        completed = next(e for e in events if e["event_type"] == "acp.tool_call_update")
        self.assertTrue(completed["payload"]["rawOutput"]["success"])
        self.assertEqual(completed["payload"]["toolCallId"], "tool-1")
        dump = json.dumps(self.capture.export())
        self.assertNotIn("audio-canary", dump)
        self.assertNotIn("secret-canary", dump)

    async def test_private_and_unknown_updates_are_not_dumped(self):
        await self.agent.client.session_update("acp-test", AgentThoughtChunk(content=TextContentBlock(text="private-canary")))
        class Unknown:
            def model_dump(self, **kwargs):
                raise AssertionError("Unknown opaque updates must not be serialized")
        await self.agent.client.session_update("acp-test", Unknown())
        await self.agent.client.session_update("other", AgentMessageChunk(content=TextContentBlock(text="other-canary")))
        self.assertEqual(self.capture.sessions(), [])

    async def test_untrusted_details_ignored_and_failed_capture_never_allows(self):
        call = {**self.call, "_meta": {"com.microsoft.amplifier.tool": {
            "version": 1, "kind": "builtin", "name": "shell"}}}
        await self.agent.client.session_update("acp-test", ToolCallStart.model_validate({
            **call, "rawInput": {"opaque": "private-canary"}}))
        self.assertNotIn("private-canary", json.dumps(self.capture.export()))
        self.capture.close()
        with self.assertRaises(RuntimeError):
            await self.agent.client.request_permission("acp-test", ToolCallUpdate.model_validate(call), self.options)

    async def test_close_terminates_owned_process_before_transport(self):
        order = []
        class Process:
            returncode = None
            def terminate(self):
                order.append("terminate")
                self.returncode = 0
            async def wait(self):
                order.append("wait")
        class Connection:
            async def close(self):
                order.append("transport")
                self.assertion = order[0] == "terminate"
        self.agent.process, self.agent.conn = Process(), Connection()
        await self.agent._close()
        self.assertEqual(order, ["terminate", "wait", "transport"])
        self.assertIsNone(self.agent.process)
        self.assertIsNone(self.agent.conn)

    async def test_stuck_transport_has_bounded_close(self):
        class Connection:
            async def close(self):
                await asyncio.Event().wait()
        self.agent.conn = Connection()
        with self.assertRaisesRegex(Invalid, "transport close timed out"):
            await asyncio.wait_for(self.agent._close(), timeout=3)

    async def test_failed_reap_retains_process_ownership(self):
        class Process:
            returncode = None
            def terminate(self):
                pass
            def kill(self):
                pass
            async def wait(self):
                await asyncio.Event().wait()
        process = self.agent.process = Process()
        with patch("vocal_split.agent.TERM_TIMEOUT", .01), patch("vocal_split.agent.KILL_TIMEOUT", .01):
            with self.assertRaises(asyncio.TimeoutError):
                await self.agent._close()
        self.assertIs(self.agent.process, process)
        self.assertIsNone(self.agent.session)


if __name__ == "__main__":
    unittest.main()