"""Application integration for capture, feedback, library and song fences."""
import json
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from vocal_split.server import AppServer


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = AppServer(("127.0.0.1", 0), self.temp.name, "/missing/runtime", "/missing/home")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.temp.cleanup()

    def api(self, path, body=None, token=None):
        headers = {"Authorization": "Bearer " + (token or self.server.access)}
        if body is not None: headers["Content-Type"] = "application/json"
        request = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with urlopen(request, timeout=10) as response: return response.status, json.load(response)
        except HTTPError as exc:
            with exc: return exc.code, json.load(exc)

    def mcp(self, name, arguments):
        return self.api("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}, token=self.server.mcp_token)[1]["result"]

    def test_library_and_review_are_auth_required(self):
        for path in ("/api/library", "/api/review/sessions", "/api/review/export"):
            self.assertEqual(self.api(path, token="wrong")[0], 401)
        self.assertEqual(self.api("/api/library")[0], 200)
        self.assertEqual(self.api("/api/review/events")[0], 400)

    def test_ui_action_and_feedback_share_private_review_with_no_secrets(self):
        doc = self.server.store.read()
        code, result = self.api("/api/actions", {"action": "update_song", "args": {"title": "Capture test"}, "expected_revision": doc["revision"]})
        self.assertEqual(code, 200)
        response = self.mcp("report_feedback", {"text": "Please make the scrolling speed easier to adjust.", "category": "idea"})
        self.assertFalse(response["isError"])
        feedback = json.loads(response["content"][0]["text"])
        self.assertTrue(feedback["saved"])
        self.assertEqual(self.server.store.read()["revision"], result["revision"], "Feedback must not edit song")
        code, exported = self.api("/api/review/export")
        self.assertEqual(code, 200)
        events = exported["events"]
        self.assertTrue(any(e["event_type"] == "ui.action.completed" for e in events))
        self.assertTrue(any(e["event_type"] == "feedback" for e in events))
        self.assertNotIn(self.server.access, json.dumps(exported))
        self.assertNotIn(self.server.mcp_token, json.dumps(exported))

    def test_old_agent_request_cannot_edit_different_open_song(self):
        doc = self.server.store.read()
        self.server.agent.request_song_id = doc["song_id"]
        newer = self.server.store.act("new_song", {"title": "Another song"}, doc["revision"])
        result = self.mcp("edit_arrangement", {"action": "update_song", "args": {"title": "Wrong target"}, "expected_revision": newer["revision"]})
        self.assertTrue(result["isError"])
        self.assertEqual(self.server.store.read()["title"], "Another song")
        self.assertEqual(self.server.store.read()["revision"], newer["revision"])

    def test_chat_from_stale_song_screen_is_rejected_before_agent(self):
        before = self.server.store.read()
        after = self.server.store.act("new_song", {"title": "New screen target"}, before["revision"])
        status, error = self.api("/api/chat", {"message": "Assign chorus", "song_id": before["song_id"],
                                              "expected_revision": before["revision"], "selected_line_ids": []})
        self.assertEqual(status, 409)
        self.assertEqual(self.server.store.read()["revision"], after["revision"])

    def test_explicit_agent_song_switch_advances_its_request_target(self):
        doc = self.server.store.read()
        self.server.agent.request_song_id = doc["song_id"]
        result = self.mcp("edit_arrangement", {"action": "new_song", "args": {"title": "Intentional new song"}, "expected_revision": doc["revision"]})
        self.assertFalse(result["isError"])
        current = self.server.store.read()
        self.assertEqual(self.server.agent.request_song_id, current["song_id"])
        self.assertNotEqual(doc["song_id"], current["song_id"])
        result = self.mcp("edit_arrangement", {"action": "update_song", "args": {"artist": "Us"}, "expected_revision": current["revision"]})
        self.assertFalse(result["isError"])


if __name__ == "__main__": unittest.main()
