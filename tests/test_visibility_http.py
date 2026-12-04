"""Visibility through real authenticated HTTP, MCP, review capture and restart."""
import json
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from vocal_split.server import AppServer
from vocal_split.domain import Store


class VisibilityHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.server = AppServer(("127.0.0.1", 0), self.temp.name, "/missing/runtime", "/missing/home")
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = "http://127.0.0.1:" + str(self.server.server_address[1])

    def tearDown(self):
        self.server.shutdown();self.server.server_close();self.thread.join();self.temp.cleanup()

    def api(self, path, body=None, mcp=False):
        token = self.server.mcp_token if mcp else self.server.access
        headers = {"Authorization": "Bearer " + token}
        if body is not None: headers["Content-Type"] = "application/json"
        req = Request(self.base + path, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            with urlopen(req, timeout=10) as response: return response.status, json.load(response)
        except HTTPError as exc:
            with exc: return exc.code, json.load(exc)

    def test_ui_hide_mcp_edit_ui_show_and_export(self):
        initial = self.api("/api/state")[1]
        lid = initial["sections"][0]["lines"][0]["id"]
        status, hidden = self.api("/api/actions", {"action": "set_line_hidden", "args": {"line_ids": [lid], "hidden": True}, "expected_revision": initial["revision"]})
        self.assertEqual(status, 200)
        self.assertTrue(hidden["sections"][0]["lines"][0]["hidden"])
        status, result = self.api("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "edit_arrangement", "arguments": {"action": "update_line", "args": {"id": lid, "text": "Edited with tablet text input"}, "expected_revision": hidden["revision"]}}}, mcp=True)
        self.assertEqual(status, 200)
        self.assertFalse(result["result"]["isError"])
        current = self.api("/api/state")[1]
        self.assertTrue(current["sections"][0]["lines"][0]["hidden"])
        self.assertEqual(current["sections"][0]["lines"][0]["text"], "Edited with tablet text input")
        status, shown = self.api("/api/actions", {"action": "set_line_hidden", "args": {"line_ids": [lid], "hidden": False}, "expected_revision": current["revision"]})
        self.assertEqual(status, 200)
        self.assertFalse(shown["sections"][0]["lines"][0]["hidden"])
        reopened = Store(self.server.store.path).read()
        self.assertEqual(reopened, shown)
        exported = self.api("/api/review/export")[1]
        completed = [e for e in exported["events"] if e["event_type"] == "ui.action.completed"]
        self.assertEqual([e["payload"]["action"] for e in completed], ["set_line_hidden", "set_line_hidden"])
        self.assertFalse(completed[-1]["payload"]["state"]["sections"][0]["lines"][0]["hidden"])

    def test_stale_hide_is_conflict_not_partial_or_replayed(self):
        initial = self.api("/api/state")[1]
        lids = [l["id"] for l in initial["sections"][0]["lines"]]
        body = {"action": "set_line_hidden", "args": {"line_ids": lids, "hidden": True}, "expected_revision": initial["revision"]}
        self.assertEqual(self.api("/api/actions", body)[0], 200)
        body["args"]["hidden"] = False
        status, _ = self.api("/api/actions", body)
        self.assertEqual(status, 409)
        state = self.api("/api/state")[1]
        self.assertTrue(all(l["hidden"] for l in state["sections"][0]["lines"]))
        self.assertEqual(state["revision"], initial["revision"] + 1)

    def test_manual_and_agent_split_and_unused_colors_share_saved_state(self):
        initial = self.api("/api/state")[1]
        line = initial["sections"][0]["lines"][0]
        status, split = self.api("/api/actions", {
            "action": "split_line", "args": {"id": line["id"], "at": 7},
            "expected_revision": initial["revision"],
        })
        self.assertEqual(status, 200)
        self.assertEqual([l["text"] for l in split["sections"][0]["lines"][:2]], ["Leave a", "little light on"])
        self.assertEqual(self.api("/api/actions", {
            "action": "split_line", "args": {"id": line["id"], "at": 3},
            "expected_revision": initial["revision"],
        })[0], 409)
        second = split["sections"][0]["lines"][1]
        status, response = self.api("/mcp", {
            "jsonrpc": "2.0", "id": 21, "method": "tools/call",
            "params": {"name": "edit_arrangement", "arguments": {
                "action": "split_line", "args": {"id": second["id"], "at": 6},
                "expected_revision": split["revision"],
            }},
        }, mcp=True)
        self.assertEqual(status, 200)
        self.assertFalse(response["result"]["isError"])
        current = self.api("/api/state")[1]
        self.assertEqual([l["text"] for l in current["sections"][0]["lines"][:3]], ["Leave a", "little", "light on"])
        status, current = self.api("/api/actions", {
            "action": "add_vocalist", "args": {"name": "New default"},
            "expected_revision": current["revision"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(len({v["color"] for v in current["vocalists"]}), 3)
        self.assertEqual(Store(self.server.store.path).read(), current)
        events = self.api("/api/review/export")[1]["events"]
        saved = [e for e in events if e["event_type"] == "ui.action.completed"]
        self.assertEqual(saved[0]["payload"]["action"], "split_line")
        self.assertEqual(saved[0]["payload"]["state"]["sections"], split["sections"])


if __name__ == "__main__": unittest.main()
