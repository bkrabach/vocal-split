"""Reversible split and unused vocalist defaults on shared persistent actions."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from vocal_split.domain import COLORS, Conflict, Invalid, Store
from vocal_split.tools import ACTIONS, execute


class SplitColorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "arrangement.sqlite3"
        self.store = Store(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def act(self, action, args):
        return self.store.act(action, args, self.store.read()["revision"])

    def line(self):
        return self.store.read()["sections"][0]["lines"][0]

    def original(self, text="First phrase, second phrase"):
        self.act("import_lyrics", {"title": "Original split test", "text": "[Verse]\n" + text + "\nLeave this alone\n\n[Chorus]\nKeep section breaks"})
        return self.line()["id"]

    def test_split_preserves_metadata_sections_and_persists(self):
        lid = self.original()
        self.act("assign_lines", {"line_ids": [lid], "vocalist_ids": ["voice-2", "voice-1"]})
        self.act("set_line_hidden", {"line_ids": [lid], "hidden": True})
        before = self.store.read()
        after = self.act("split_line", {"id": lid, "at": len("First phrase,")})
        left, right, following = after["sections"][0]["lines"]
        self.assertEqual((left["text"], right["text"]), ("First phrase,", "second phrase"))
        self.assertEqual(left["id"], lid)
        self.assertNotEqual(right["id"], lid)
        self.assertEqual([left["vocalist_ids"], right["vocalist_ids"]], [["voice-2", "voice-1"]] * 2)
        self.assertTrue(left["hidden"] and right["hidden"])
        self.assertEqual(following, before["sections"][0]["lines"][1])
        self.assertEqual(after["sections"][1:], before["sections"][1:])
        self.assertEqual(Store(self.path).read(), after)
        restored = self.act("undo", {})
        self.assertEqual(restored["sections"], before["sections"])

    def test_split_halves_can_be_assigned_independently(self):
        lid = self.original()
        doc = self.act("split_line", {"id": lid, "at": len("First phrase,")})
        right = doc["sections"][0]["lines"][1]
        doc = self.act("assign_lines", {"line_ids": [right["id"]], "vocalist_ids": ["voice-2"]})
        self.assertEqual(doc["sections"][0]["lines"][0]["vocalist_ids"], [])
        self.assertEqual(doc["sections"][0]["lines"][1]["vocalist_ids"], ["voice-2"])
        self.assertNotIn("hidden", doc["sections"][0]["lines"][0])
        self.assertNotIn("hidden", doc["sections"][0]["lines"][1])

    def test_unicode_codepoint_not_utf16_offsets_and_atomic_invalid(self):
        lid = self.original("Sing 😀 together, answer")
        doc = self.act("split_line", {"id": lid, "at": len("Sing 😀 together,")})
        self.assertEqual([l["text"] for l in doc["sections"][0]["lines"][:2]], ["Sing 😀 together,", "answer"])
        for text, at in [("ábc", 1), ("👍🏽 done", 1), ("👩‍🎤 sings", 1), ("👩‍🎤 sings", 2), ("🇺🇸 sings", 1), ("  a  ", 1)]:
            self.act("update_line", {"id": lid, "text": text})
            before = self.store.read()
            with self.subTest(text=text, at=at), self.assertRaises(Invalid):
                self.act("split_line", {"id": lid, "at": at})
            self.assertEqual(self.store.read(), before)
        before = self.store.read()
        for at in [None, True, False, "1", 1.5, 0, -1, 5001]:
            with self.subTest(at=at), self.assertRaises(Invalid):
                self.act("split_line", {"id": lid, "at": at})
        with self.assertRaises(Invalid):
            self.act("split_line", {"id": "missing", "at": 3})
        self.assertEqual(self.store.read(), before)

    def test_split_restore_duplicate_open_and_stale_conflict(self):
        lid = self.original()
        before = self.store.read()
        after = self.act("split_line", {"id": lid, "at": 13})
        with self.assertRaises(Conflict):
            self.store.act("split_line", {"id": lid, "at": 3}, before["revision"])
        song = after["song_id"]
        copied = self.act("duplicate_song", {})
        self.assertEqual(copied["sections"], after["sections"])
        self.act("restore_document", {"document": json.loads(json.dumps(after))})
        opened = self.act("open_song", {"id": song})
        self.assertEqual(opened["sections"], after["sections"])

    def test_shared_agent_action_supports_split_and_default_colors(self):
        lid = self.original()
        self.assertIn("split_line", ACTIONS)
        result = execute(self.store, "edit_arrangement", {"action": "split_line", "args": {"id": lid, "at": 13}, "expected_revision": self.store.read()["revision"]})
        self.assertEqual(len(result["sections"][0]["lines"]), 3)
        result = execute(self.store, "edit_arrangement", {"action": "add_vocalist", "args": {"name": "Third voice"}, "expected_revision": result["revision"]})
        self.assertEqual(len({v["color"] for v in result["vocalists"]}), 3)

    def test_unused_palette_after_removal_and_case_insensitive_custom(self):
        self.act("add_vocalist", {"name": "Third"})
        self.act("remove_vocalist", {"id": "voice-2"})
        doc = self.act("add_vocalist", {"name": "Fourth"})
        self.assertEqual(doc["vocalists"][-1]["color"], COLORS[1])
        doc = self.act("update_vocalist", {"id": doc["vocalists"][-1]["id"], "color": COLORS[3].upper()})
        doc = self.act("add_vocalist", {"name": "Fifth"})
        colors = [v["color"].lower() for v in doc["vocalists"]]
        self.assertEqual(len(colors), len(set(colors)))
        self.assertEqual(doc, Store(self.path).read())

    def test_palette_exhaustion_gives_thirty_distinct_defaults_keeps_existing(self):
        old = copy.deepcopy(self.store.read()["vocalists"])
        for index in range(2, 30):
            doc = self.act("add_vocalist", {"name": f"Singer {index}"})
            self.assertEqual(len({v["color"] for v in doc["vocalists"]}), index + 1)
        self.assertEqual(doc["vocalists"][:2], old)
        explicit = self.act("update_vocalist", {"id": doc["vocalists"][-1]["id"], "color": old[0]["color"]})
        self.assertEqual(explicit["vocalists"][-1]["color"], old[0]["color"])
        with self.assertRaises(Invalid):
            self.act("add_vocalist", {"name": "Overflow"})


if __name__ == "__main__":
    unittest.main()
