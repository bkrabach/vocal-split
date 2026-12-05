"""Deterministic Live boundary tests. No provider calls or microphone access."""
import json
import queue
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from vocal_split.domain import Invalid, Store
from vocal_split.live import LiveCalls, MODEL, session_config


class Event:
    def __init__(self, body): self.body = body
    def model_dump(self, **kwargs): return self.body


class Connection:
    def __init__(self):
        self.events, self.sent = queue.Queue(), []
    def __iter__(self):
        while True:
            event = self.events.get()
            if event is None: return
            yield Event(event)
    def send(self, event):
        self.sent.append(event)
        if event["type"] == "session.close":
            self.events.put({"type": "session.closed", "event_id": "closed", "usage": {"seconds": 4}})
    def close(self): self.events.put(None)


class FakeClient:
    def __init__(self, fail=None):
        self.connection = Connection()
        self.count = 0
        self.fail = fail
        self.live = SimpleNamespace(create=self.create, sideband=SimpleNamespace(connect=self.connect))
        self.kwargs = None
    def create(self, **kwargs):
        self.count += 1
        self.kwargs = kwargs
        if self.fail: raise self.fail
        return SimpleNamespace(session=SimpleNamespace(id="live_test_opaque"), transport=SimpleNamespace(sdp="v=0\r\nanswer"))
    def connect(self, **kwargs):
        if kwargs["max_retries"] != 0: raise AssertionError("No auto retry")
        return SimpleNamespace(__enter__=lambda: self.connection)
    def close(self): pass


class FakeAgent:
    def __init__(self): self.calls = []; self.done = threading.Event()
    def status(self): return {"available": True}
    def chat(self, message, selection, **kwargs):
        self.calls.append((message, selection))
        self.done.set()
        return "Saved both chorus sections to both singers."


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / "state.db")
        self.agent, self.client = FakeAgent(), FakeClient()
        self.env = patch.dict("os.environ", {"OPENAI_API_KEY": "test-only-no-network"})
        self.env.start()
        self.live = LiveCalls(self.store, self.agent, client_factory=lambda: self.client)
        self.services = [self.live]
        self.request = {"request_id": str(uuid.uuid4()), "sdp": "v=0\r\no=test\r\n", "selected_line_ids": []}
        self.request.update(song_id=self.store.read()["song_id"], expected_revision=self.store.read()["revision"])

    def tearDown(self):
        for service in self.services: service.shutdown()
        self.env.stop()
        self.temp.cleanup()

    def wait(self, condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline: time.sleep(0.01)
        self.assertTrue(condition())

    def test_exact_model_and_server_only_tools(self):
        config = session_config()
        self.assertEqual(config["model"], "gpt-live-1.1")
        self.assertEqual(config["delegation"]["type"], "client")
        self.assertEqual(config["client"]["data_channel"]["allowed_client_events"], ["session.close"])
        self.assertFalse(config["store"])
        result = self.live.create(self.request)
        self.assertEqual(result["session"]["id"], "live_test_opaque")
        self.assertEqual(self.client.kwargs["session"]["model"], MODEL)
        self.assertEqual(self.client.kwargs["transport"]["sdp"], self.request["sdp"], "SDP bytes and final CRLF must not be stripped")
        self.assertNotIn("test-only-no-network", json.dumps(result))

    def test_chatgpt_sign_in_is_not_api_voice_access(self):
        self.agent.status = lambda: {"backend": "codex", "available": True, "signed_in": False}
        self.assertFalse(self.live.status()["available"], "An installed Codex binary is not a signed-in agent")
        self.agent.status = lambda: {"backend": "codex", "available": True, "signed_in": True}
        self.assertFalse(self.live.status()["available"], "Sign-in is not permission for inference")
        self.agent.status = lambda: {"backend": "codex", "available": True, "signed_in": True, "chat_available": False}
        self.assertFalse(self.live.status()["available"], "Fail-closed Codex cannot back a voice session")
        self.agent.status = lambda: {"backend": "codex", "available": True, "signed_in": True, "chat_available": True}
        self.assertTrue(self.live.status()["available"], "Explicitly ready agent plus separate API key can use Live")
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}):
            result = self.live.status()
            self.assertFalse(result["available"], "ChatGPT subscription credentials must never enable API voice")
            self.assertIn("ChatGPT sign-in alone", result["detail"])

    def test_capture_saves_transcripts_without_sdp_or_audio(self):
        class Recorder:
            def __init__(self): self.entries = []
            def new_session(self, kind, metadata): return "review-live"
            def record(self, session_id, event_type, payload, **kwargs):
                self.entries.append((event_type, payload))
        recorder = Recorder()
        self.live.capture = recorder
        result = self.live.create(self.request)
        call = self.live.calls[result["id"]]
        self.live._event(call, {"type": "session.input_transcript.delta", "event_id": "transcript", "delta": "Feedback: make this easier to read.", "start_ms": 0, "end_ms": 500})
        self.live._event(call, {"type": "session.input_audio.append", "audio": "must-not-be-captured"})
        self.live._record_transcripts(call)
        saved = json.dumps(recorder.entries)
        self.assertIn("Feedback: make this easier to read.", saved)
        self.assertNotIn("must-not-be-captured", saved)
        self.assertNotIn("v=0", saved)

    def test_duplicate_creation_returns_same_call_not_second_paid_effect(self):
        first = self.live.create(self.request)
        again = self.live.create(self.request)
        self.assertEqual(first["session"], again["session"])
        self.assertEqual(self.client.count, 1)
        with self.assertRaises(Invalid):
            self.live.create({**self.request, "sdp": "v=0 changed"})
        with self.assertRaises(Invalid):
            self.live.create({**self.request, "request_id": str(uuid.uuid4())})

    def test_unknown_creation_is_saved_and_not_retried(self):
        self.client.fail = TimeoutError("network uncertainty")
        with self.assertRaises(Invalid): self.live.create(self.request)
        self.assertEqual(self.live.get(self.request["request_id"])["status"], "unconfirmed")
        with self.assertRaises(Invalid): self.live.create(self.request)
        self.assertEqual(self.client.count, 1)

    def test_authoritative_delegation_passes_transcripts_and_snapshot_selection_once(self):
        result = self.live.create(self.request)
        call = self.live.calls[result["id"]]
        line = self.store.read()["sections"][0]["lines"][0]["id"]
        self.live.context({"id": result["id"], "song_id": self.request["song_id"], "selected_line_ids": [line], "sequence": 2})
        self.live.context({"id": result["id"], "song_id": self.request["song_id"], "selected_line_ids": [], "sequence": 1})
        events = [
            {"type": "session.input_transcript.delta", "event_id": "speech", "delta": "Assign these lines to You.", "start_ms": 0, "end_ms": 900},
            {"type": "session.delegation.created", "event_id": "delegate", "delegation": {"target": "client", "id": "delegation-1"}}]
        for event in events + events: self.live._event(call, event)
        self.assertTrue(self.agent.done.wait(3))
        self.wait(lambda: any(x["type"] == "session.commentary.append" for x in self.client.connection.sent))
        self.assertEqual(len(self.agent.calls), 1)
        message, selection = self.agent.calls[0]
        self.assertIn("Assign these lines to You.", message)
        self.assertEqual(selection, [line])
        self.live._event(call, {"type": "session.delegation.created", "event_id": "delegate-2", "delegation": {"target": "client", "id": "delegation-2"}})
        self.wait(lambda: len([x for x in self.client.connection.sent if x["type"] == "session.commentary.append"]) == 2)
        self.assertEqual(len(self.agent.calls), 1, "No new speech must not repeat an edit")

    def test_stop_no_new_work_and_final_usage_confirmed(self):
        result = self.live.create(self.request)
        self.live.close_call({"id": result["id"]})
        self.wait(lambda: self.live.get(result["id"])["finalized"])
        state = self.live.get(result["id"])
        self.assertEqual(state["usage"]["seconds"], 4)
        self.assertEqual(state["status"], "closed")
        self.assertEqual(self.agent.calls, [])
        with self.assertRaises(Invalid): self.live.close_call({"id": "arbitrary-provider-session"})

    def test_connection_eof_is_not_finalized(self):
        result = self.live.create(self.request)
        self.client.connection.close()
        self.wait(lambda: self.live.get(result["id"])["status"] == "unconfirmed")
        self.assertFalse(self.live.get(result["id"])["finalized"])

    def test_close_can_reattach_owned_session_after_sideband_loss(self):
        result = self.live.create(self.request)
        self.client.connection.close()
        self.wait(lambda: self.live.get(result["id"])["status"] == "unconfirmed" and not self.live.calls[result["id"]].get("connection"))
        replacement = FakeClient()
        self.live.client_factory = lambda: replacement
        self.live.close_call({"id": result["id"]})
        self.wait(lambda: self.live.get(result["id"])["finalized"])
        self.assertEqual(replacement.count, 0, "Close-only reattachment must never create a paid session")

    def test_server_error_preserves_uncertain_creation(self):
        from openai import APIStatusError
        import httpx2
        self.client.fail = APIStatusError("gateway", response=httpx2.Response(502, request=httpx2.Request("POST", "https://api.openai.com/v1/live/sessions")), body={"error": {"code": "gateway_error"}})
        with self.assertRaises(Invalid): self.live.create(self.request)
        self.assertEqual(self.live.get(self.request["request_id"])["status"], "unconfirmed")
        with self.assertRaises(Invalid): self.live.create({**self.request, "request_id": str(uuid.uuid4())})
        self.assertEqual(self.client.count, 1)

    def test_end_during_initial_attachment_does_not_resurrect_call(self):
        entered, release = threading.Event(), threading.Event()
        original = self.client.connect
        def delayed_connect(**kwargs):
            original_manager = original(**kwargs)
            def attach():
                entered.set()
                release.wait(3)
                return original_manager.__enter__()
            return SimpleNamespace(__enter__=attach)
        self.client.live.sideband.connect = delayed_connect
        outcome = []
        creator = threading.Thread(target=lambda: outcome.append(self.live.create(self.request)))
        creator.start()
        self.assertTrue(entered.wait(3))
        closing = self.live.close_call({"id": self.request["request_id"]})
        self.assertEqual(closing["status"], "creating")
        release.set()
        creator.join(3)
        self.assertFalse(creator.is_alive())
        self.wait(lambda: self.live.get(self.request["request_id"])["finalized"])
        self.assertEqual(self.client.count, 1)

    def test_shutdown_joins_creation_owner_before_storage_can_close(self):
        entered, release, shutdown_done = threading.Event(), threading.Event(), threading.Event()
        original_create = self.client.create
        def delayed_create(**kwargs):
            entered.set()
            release.wait(3)
            return original_create(**kwargs)
        self.client.live.create = delayed_create
        creator = threading.Thread(target=lambda: self.live.create(self.request))
        creator.start()
        self.assertTrue(entered.wait(3))
        stopper = threading.Thread(target=lambda: (self.live.shutdown(), shutdown_done.set()))
        stopper.start()
        self.assertFalse(shutdown_done.wait(0.05))
        release.set()
        creator.join(3);stopper.join(4)
        self.assertTrue(shutdown_done.is_set())
        self.assertTrue(self.live.get(self.request["request_id"])["finalized"])
        self.assertEqual(self.live.creating_count, 0)

    def test_queued_delegation_freezes_transcript_and_selection_together(self):
        result = self.live.create(self.request)
        call = self.live.calls[result["id"]]
        # Hold the executor so both delegations queue before either can start.
        gate = threading.Event()
        call["executor"].submit(lambda: gate.wait(3))
        first, second = [l["id"] for l in self.store.read()["sections"][0]["lines"][:2]]
        self.live.context({"id": result["id"], "song_id": self.request["song_id"], "selected_line_ids": [first], "sequence": 1})
        self.live._event(call, {"type": "session.input_transcript.delta", "event_id": "one", "delta": "First request.", "end_ms": 100})
        self.live._event(call, {"type": "session.delegation.created", "event_id": "d-one", "offset_ms": 100, "delegation": {"target": "client", "id": "d-one"}})
        self.live.context({"id": result["id"], "song_id": self.request["song_id"], "selected_line_ids": [second], "sequence": 2})
        self.live._event(call, {"type": "session.input_transcript.delta", "event_id": "two", "delta": "Second request.", "end_ms": 200})
        self.live._event(call, {"type": "session.delegation.created", "event_id": "d-two", "offset_ms": 200, "delegation": {"target": "client", "id": "d-two"}})
        gate.set()
        self.wait(lambda: len(self.agent.calls) == 2)
        self.assertNotIn("Second request.", self.agent.calls[0][0])
        self.assertEqual(self.agent.calls[0][1], [first])
        self.assertIn("Second request.", self.agent.calls[1][0])
        envelope = json.loads(self.agent.calls[1][0].split("\n", 1)[1])
        self.assertEqual([e["current_request"] for e in envelope["history"]], [False, True])
        self.assertEqual(self.agent.calls[1][1], [second])

    def test_validation_before_paid_creation(self):
        for request in ({**self.request, "request_id": "invalid"}, {**self.request, "sdp": "not SDP"}, {**self.request, "selected_line_ids": ["gone"]}):
            with self.assertRaises(Invalid): self.live.create(request)
        self.assertEqual(self.client.count, 0)

    def test_stale_song_context_rejects_creation_and_speech_edit(self):
        original = self.store.read()
        new = self.store.act("new_song", {"title": "New song"}, original["revision"])
        with self.assertRaises(Invalid):
            self.live.create(self.request)
        self.assertEqual(self.client.count, 0)

    def test_joined_transcript_records_feedback_without_delegation_and_masks_split_key(self):
        from vocal_split.capture import Capture
        recorder = Capture(Path(self.temp.name) / "review.db")
        self.live.capture = recorder
        result = self.live.create(self.request)
        call = self.live.calls[result["id"]]
        for i, delta in enumerate(["Feedback: make rehearsal easier. ", "My API_KEY = ", "sk-", "testsecretvalue123456 ", "Thanks. "]):
            self.live._event(call, {"type": "session.input_transcript.delta", "event_id": f"privacy-{i}", "delta": delta, "end_ms": i * 100})
        self.live._flush_transcript(call, "user", final=True)
        payload = json.dumps(recorder.export())
        self.assertIn("make rehearsal easier.", payload)
        self.assertNotIn("testsecretvalue123456", payload)
        self.live.close_call({"id": result["id"]})
        self.wait(lambda: self.live.get(result["id"])["finalized"])
        self.live.shutdown()
        recorder.close()
        self.live.capture = None

    def test_restart_preserves_uncertainty_and_never_creates_replacement(self):
        result = self.live.create(self.request)
        other = LiveCalls(self.store, self.agent, client_factory=lambda: self.client)
        self.services.append(other)
        self.assertEqual(other.get(result["id"])["status"], "unconfirmed")
        with self.assertRaises(Invalid):
            other.create({**self.request, "request_id": str(uuid.uuid4())})
        self.assertEqual(self.client.count, 1)

    def test_restart_can_close_app_persisted_id_without_new_session(self):
        result = self.live.create(self.request)
        self.client.connection.close()
        self.wait(lambda: not self.live.calls[result["id"]].get("connection"))
        client = FakeClient()
        other = LiveCalls(self.store, self.agent, client_factory=lambda: client)
        self.services.append(other)
        other.close_call({"id": result["id"]})
        self.wait(lambda: other.get(result["id"])["finalized"])
        self.assertEqual(client.count, 0)


if __name__ == "__main__": unittest.main()
