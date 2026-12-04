"""Line text and reversible visibility: real SQLite and shared agent actions."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from vocal_split.domain import Conflict, Invalid, Store, validate_document
from vocal_split.tools import ACTIONS, execute


class VisibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "arrangement.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def act(self, action, args):
        return self.store.act(action, args, self.store.read()["revision"])

    def test_legacy_lines_stay_visible_without_migration(self):
        original = self.store.read()
        self.assertTrue(all("hidden" not in line for s in original["sections"] for line in s["lines"]))
        validated = validate_document(original)
        self.assertEqual(validated["sections"], original["sections"])

    def test_hide_edit_show_persist_and_undo_keep_id_and_assignments(self):
        original = self.store.read()
        lid = original["sections"][0]["lines"][0]["id"]
        self.act("assign_lines", {"line_ids": [lid], "vocalist_ids": ["voice-1", "voice-2"]})
        hidden = self.act("set_line_hidden", {"line_ids": [lid], "hidden": True})
        self.assertTrue(hidden["sections"][0]["lines"][0]["hidden"])
        self.act("update_line", {"id": lid, "text": "A changed lyric from the on-screen keyboard"})
        line = Store(self.path).read()["sections"][0]["lines"][0]
        self.assertEqual(line["text"], "A changed lyric from the on-screen keyboard")
        self.assertEqual(line["id"], lid)
        self.assertTrue(line["hidden"])
        self.assertEqual(line["vocalist_ids"], ["voice-1", "voice-2"])
        shown = self.act("set_line_hidden", {"line_ids": [lid], "hidden": False})
        self.assertFalse(shown["sections"][0]["lines"][0]["hidden"])
        self.assertTrue(self.act("undo", {})["sections"][0]["lines"][0]["hidden"])
        self.act("undo", {})
        line = self.store.read()["sections"][0]["lines"][0]
        self.assertEqual(line["text"], original["sections"][0]["lines"][0]["text"])
        self.assertTrue(line["hidden"])

    def test_export_restore_library_duplicate_keep_hidden_lines(self):
        state = self.store.read()
        lid = state["sections"][0]["lines"][0]["id"]
        hidden = self.act("set_line_hidden", {"line_ids": [lid], "hidden": True})
        first_id = hidden["song_id"]
        copied = self.act("duplicate_song", {})
        self.assertTrue(copied["sections"][0]["lines"][0]["hidden"])
        self.act("new_song", {})
        restored = self.act("restore_document", {"document": json.loads(json.dumps(hidden))})
        self.assertTrue(restored["sections"][0]["lines"][0]["hidden"])
        reopened = self.act("open_song", {"id": first_id})
        self.assertTrue(reopened["sections"][0]["lines"][0]["hidden"])

    def test_invalid_visibility_requests_are_atomic(self):
        before = self.store.read()
        lid = before["sections"][0]["lines"][0]["id"]
        for args in ({"line_ids": [], "hidden": True}, {"line_ids": [lid], "hidden": "false"}, {"line_ids": [lid, "missing"], "hidden": True}, {"line_ids": [lid], "hidden": 1}, {"line_ids": [None], "hidden": False}):
            with self.subTest(args=args), self.assertRaises(Invalid):
                self.act("set_line_hidden", args)
        for bad in ("false", None, 1, [], {}):
            doc = copy.deepcopy(before)
            doc["sections"][0]["lines"][0]["hidden"] = bad
            with self.assertRaises(Invalid):
                self.act("restore_document", {"document": doc})
        self.assertEqual(self.store.read(), before)
        self.act("set_line_hidden", {"line_ids": [lid], "hidden": True})
        with self.assertRaises(Conflict):
            self.store.act("set_line_hidden", {"line_ids": [lid], "hidden": False}, before["revision"])

    def test_hidden_lines_are_automatic_collapse_boundaries(self):
        doc = self.act("import_lyrics", {"title": "Original test", "text": "[Verse]\nFirst\nHidden\nThird\nFourth"})
        lines = doc["sections"][0]["lines"]
        middle = copy.deepcopy(lines[1])
        self.act("set_line_hidden", {"line_ids": [middle["id"]], "hidden": True})
        collapsed = self.act("auto_collapse", {"max_chars": 100})
        out = collapsed["sections"][0]["lines"]
        self.assertEqual(len(out), 3)
        self.assertEqual(out[0]["text"], "First")
        self.assertEqual(out[1], {**middle, "hidden": True})
        self.assertEqual(out[2]["text"], "Third, Fourth")
        with self.assertRaisesRegex(Invalid, "visibility"):
            self.act("merge_lines", {"line_ids": [out[0]["id"], out[1]["id"]]})

    def test_agent_and_manual_actions_use_same_visibility(self):
        doc = self.store.read()
        lid = doc["sections"][0]["lines"][0]["id"]
        self.assertIn("set_line_hidden", ACTIONS)
        result = execute(self.store, "edit_arrangement", {"action": "set_line_hidden", "args": {"line_ids": [lid], "hidden": True}, "expected_revision": doc["revision"]})
        self.assertTrue(result["sections"][0]["lines"][0]["hidden"])
        self.assertEqual(execute(self.store, "get_arrangement", {}), self.store.read())


if __name__ == "__main__": unittest.main()
