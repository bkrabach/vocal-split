"""Persistent display-hold markers: strict shared actions, undo and JSON safety."""
import ast
import copy
import json
import tempfile
import unittest
from pathlib import Path

from vocal_split.domain import Conflict, Invalid, Store, parse_lyrics, validate_document
from vocal_split.tools import ACTIONS, TOOLS, execute


class BreakTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "arrangement.sqlite3"
        self.store = Store(self.path)
        self.original = self.act("import_lyrics", {
            "title": "Original break test", "text": "[Verse]\nFirst phrase\nSecond phrase\n\n[Chorus]\nThird phrase"})
        self.section_id = self.original["sections"][0]["id"]
        self.first, self.second = self.original["sections"][0]["lines"]

    def act(self, action, args):
        return self.store.act(action, args, self.store.read()["revision"])

    def database(self):
        with self.store.connect() as db:
            return tuple(db.iterdump())

    def invalid(self, action, args):
        before, raw = self.store.read(), self.database()
        with self.assertRaises(Invalid):
            self.store.act(action, args, before["revision"])
        self.assertEqual(self.store.read(), before)
        self.assertEqual(self.database(), raw, "Rejected edits must not change any table or undo entry")

    def insert(self, **args):
        old_ids = {line["id"] for s in self.store.read()["sections"] for line in s["lines"]}
        doc = self.act("insert_break", {"section_id": self.section_id, "seconds": 30, **args})
        return next(line for s in doc["sections"] for line in s["lines"] if line["id"] not in old_ids)

    def line(self, lid):
        return next(line for s in self.store.read()["sections"] for line in s["lines"] if line["id"] == lid)

    def test_legacy_validation_and_parser_do_not_invent_breaks(self):
        doc = self.store.read()
        raw = self.database()
        self.assertEqual(validate_document(doc)["sections"], doc["sections"])
        for section in parse_lyrics("[Solo]\nInstrumental break\nWait 30 seconds"):
            for line in section["lines"]:
                self.assertNotIn("break_seconds", line)
                self.assertNotIn("break_auto_resume", line)
        self.assertEqual(Store(self.path).read(), doc)
        self.assertEqual(self.database(), raw)

    def test_append_intro_and_after_placement_preserve_every_lyric(self):
        appended = self.insert()
        intro = self.insert(before_line_id=self.first["id"], seconds=1, text="  Guitar intro  ")
        middle = self.insert(after_line_id=self.first["id"], seconds=1800)
        doc = self.store.read()
        self.assertEqual([line["id"] for line in doc["sections"][0]["lines"]],
                         [intro["id"], self.first["id"], middle["id"], self.second["id"], appended["id"]])
        self.assertEqual(appended, {"id": appended["id"], "text": "Instrumental break", "vocalist_ids": [],
                                    "break_seconds": 30, "break_auto_resume": False})
        self.assertEqual(intro["text"], "Guitar intro")
        self.assertEqual((intro["break_seconds"], middle["break_seconds"]), (1, 1800))
        ids = [s["id"] for s in doc["sections"]] + [l["id"] for s in doc["sections"] for l in s["lines"]]
        self.assertEqual(len(ids), len(set(ids)))
        ordinary = copy.deepcopy(doc["sections"])
        for section in ordinary:
            section["lines"] = [line for line in section["lines"] if "break_seconds" not in line]
        self.assertEqual(ordinary, self.original["sections"])
        self.assertEqual(Store(self.path).read(), doc)

    def test_break_can_be_placed_next_to_another_break(self):
        first = self.insert()
        second = self.insert(before_line_id=first["id"], text="Second marker")
        third = self.insert(after_line_id=first["id"], text="Third marker")
        self.assertEqual([l["id"] for l in self.store.read()["sections"][0]["lines"][-3:]],
                         [second["id"], first["id"], third["id"]])

    def test_update_label_duration_and_visibility_preserve_resume_and_singers(self):
        marker = self.insert(auto_resume=True)
        self.act("set_line_hidden", {"line_ids": [marker["id"]], "hidden": False})
        self.act("update_break", {"id": marker["id"], "seconds": 45, "text": "A quiet display hold"})
        self.act("update_line", {"id": marker["id"], "text": "<Solo> & wait"})
        current = self.line(marker["id"])
        self.assertEqual(current, {**marker, "text": "<Solo> & wait", "hidden": False, "break_seconds": 45})
        self.act("set_line_hidden", {"line_ids": [marker["id"]], "hidden": True})
        self.assertTrue(self.line(marker["id"])["hidden"])
        self.act("update_break", {"id": marker["id"], "seconds": 45, "auto_resume": False})
        self.assertFalse(self.line(marker["id"])["break_auto_resume"])
        self.assertTrue(self.line(marker["id"])["hidden"])
        self.assertEqual(self.line(self.first["id"]), self.first)

    def test_absent_resume_is_manual_and_stays_absent_on_restore_and_update(self):
        marker = self.insert()
        document = self.store.read()
        document["sections"][0]["lines"][-1].pop("break_auto_resume")
        self.act("restore_document", {"document": document})
        self.assertNotIn("break_auto_resume", self.line(marker["id"]))
        self.act("update_break", {"id": marker["id"], "seconds": 10})
        self.assertNotIn("break_auto_resume", self.line(marker["id"]))
        copied = self.act("duplicate_song", {})
        self.assertNotIn("break_auto_resume", copied["sections"][0]["lines"][-1])

    def test_invalid_durations_are_atomic_for_actions_and_restore(self):
        marker = self.insert()
        for bad in (None, True, False, 0, -1, 1801, 30.0, "30", [], {}, float("nan")):
            with self.subTest(seconds=bad):
                self.invalid("insert_break", {"section_id": self.section_id, "seconds": bad})
                self.invalid("update_break", {"id": marker["id"], "seconds": bad})
                document = self.store.read()
                document["sections"][0]["lines"][-1]["break_seconds"] = bad
                self.invalid("restore_document", {"document": document})
        self.invalid("insert_break", {"section_id": self.section_id})
        self.invalid("update_break", {"id": marker["id"], "text": "Needs duration"})

    def test_strict_resume_booleans_and_no_resume_on_ordinary_lines(self):
        marker = self.insert()
        for bad in (None, 0, 1, 1.0, "false", "true", [], {}):
            with self.subTest(auto_resume=bad):
                self.invalid("insert_break", {"section_id": self.section_id, "seconds": 30, "auto_resume": bad})
                self.invalid("update_break", {"id": marker["id"], "seconds": 30, "auto_resume": bad})
                document = self.store.read()
                document["sections"][0]["lines"][-1]["break_auto_resume"] = bad
                self.invalid("restore_document", {"document": document})
        for value in (True, False):
            document = self.store.read()
            document["sections"][0]["lines"][0]["break_auto_resume"] = value
            self.invalid("restore_document", {"document": document})
            marker2 = self.insert(auto_resume=value)
            self.assertIs(marker2["break_auto_resume"], value)

    def test_invalid_placements_sections_ids_and_labels_are_atomic(self):
        other_line = self.original["sections"][1]["lines"][0]["id"]
        for placement in ("before_line_id", "after_line_id"):
            for bad in (None, "", "  ", 4, False, [], {}, "missing", other_line, self.section_id):
                with self.subTest(placement=placement, value=bad):
                    self.invalid("insert_break", {"section_id": self.section_id, "seconds": 30, placement: bad})
        self.invalid("insert_break", {"section_id": self.section_id, "seconds": 30,
                                     "before_line_id": self.first["id"], "after_line_id": self.second["id"]})
        for bad in (None, "", [], {}, "missing", self.first["id"]):
            self.invalid("insert_break", {"section_id": bad, "seconds": 30})
        marker = self.insert()
        for bad in (None, "", "  ", 3, [], {}, "x" * 5001, "\ud800"):
            with self.subTest(label=repr(bad)):
                self.invalid("insert_break", {"section_id": self.section_id, "seconds": 30, "text": bad})
                self.invalid("update_break", {"id": marker["id"], "seconds": 30, "text": bad})
        for action in ("update_break", "remove_break"):
            for bad in (None, "", [], "missing", self.first["id"], self.section_id):
                self.invalid(action, {"id": bad, "seconds": 30})

    def test_break_assignments_cannot_be_added_even_in_mixed_batch(self):
        marker = self.insert()
        self.invalid("assign_lines", {"line_ids": [self.first["id"], marker["id"]], "vocalist_ids": ["voice-1"]})
        document = self.store.read()
        document["sections"][0]["lines"][-1]["vocalist_ids"] = ["voice-1"]
        self.invalid("restore_document", {"document": document})
        self.act("assign_lines", {"line_ids": [marker["id"]], "vocalist_ids": []})
        self.assertEqual(self.line(marker["id"]), marker)
        self.act("assign_lines", {"line_ids": [self.first["id"]], "vocalist_ids": ["voice-1", "voice-2"]})
        self.assertEqual(self.line(self.first["id"])["vocalist_ids"], ["voice-1", "voice-2"])

    def test_merge_split_and_hidden_break_validation_cannot_erase_markers(self):
        marker = self.insert(after_line_id=self.first["id"])
        other = self.insert(after_line_id=marker["id"])
        for pair in ([self.first["id"], marker["id"]], [marker["id"], other["id"]], [other["id"], self.second["id"]]):
            self.invalid("merge_lines", {"line_ids": pair})
        self.invalid("split_line", {"id": marker["id"], "at": 12})
        for hidden in (None, 1, "false", []):
            document = self.store.read()
            document["sections"][0]["lines"][1]["hidden"] = hidden
            self.invalid("restore_document", {"document": document})

    def test_auto_collapse_never_merges_or_crosses_visible_or_hidden_breaks(self):
        self.act("import_lyrics", {"title": "Collapse fixture", "text": "[Verse]\nOne\nTwo\nThree\nFour\nFive\nSix"})
        lines = self.store.read()["sections"][0]["lines"]
        self.section_id = self.store.read()["sections"][0]["id"]
        visible = self.insert(after_line_id=lines[1]["id"], text="Middle hold")
        hidden = self.insert(after_line_id=lines[3]["id"], text="Hidden hold", auto_resume=True)
        self.act("set_line_hidden", {"line_ids": [hidden["id"]], "hidden": True})
        doc = self.act("auto_collapse", {"max_chars": 100})
        result = doc["sections"][0]["lines"]
        self.assertEqual([l["text"] for l in result], ["One, Two", "Middle hold", "Three, Four", "Hidden hold", "Five, Six"])
        self.assertEqual(result[1], visible)
        self.assertEqual(result[3], {**hidden, "hidden": True})
        again = self.act("auto_collapse", {"max_chars": 100})
        self.assertEqual(again["sections"], doc["sections"])

    def test_undo_insert_update_remove_restores_exact_ids_order_and_visibility(self):
        baseline = self.store.read()["sections"]
        marker = self.insert(before_line_id=self.first["id"])
        inserted = self.store.read()["sections"]
        self.act("update_break", {"id": marker["id"], "seconds": 60, "text": "Solo", "auto_resume": True})
        self.act("set_line_hidden", {"line_ids": [marker["id"]], "hidden": False})
        updated = self.store.read()["sections"]
        self.act("remove_break", {"id": marker["id"]})
        self.assertEqual(self.store.read()["sections"], baseline)
        self.assertEqual(self.act("undo", {})["sections"], updated)
        self.act("undo", {})  # explicit visible state
        self.assertEqual(self.act("undo", {})["sections"], inserted)
        self.assertEqual(self.act("undo", {})["sections"], baseline)

    def test_last_marker_removal_removes_section_and_empty_document_is_undoable(self):
        document = validate_document(self.store.read())
        document["sections"] = [{"id": "only-section", "label": "Hold", "lines": [
            {"id": "only-marker", "text": "Solo", "vocalist_ids": [], "break_seconds": 30}]}]
        self.act("restore_document", {"document": document})
        removed = self.act("remove_break", {"id": "only-marker"})
        self.assertEqual(removed["sections"], [])
        self.assertEqual(Store(self.path).read()["sections"], [])
        self.assertEqual(self.act("undo", {})["sections"], document["sections"])
        document["sections"] += self.original["sections"]
        self.act("restore_document", {"document": document})
        self.assertEqual(self.act("remove_break", {"id": "only-marker"})["sections"], self.original["sections"])

    def test_json_library_new_open_duplicate_speed_styles_setlists_preserved(self):
        self.act("assign_lines", {"line_ids": [self.first["id"]], "vocalist_ids": ["voice-2"]})
        self.act("update_vocalist", {"id": "voice-1", "color": "#123456", "alignment": "right"})
        self.act("update_settings", {"scroll_speed": 41})
        marker = self.insert(auto_resume=True)
        self.act("set_line_hidden", {"line_ids": [marker["id"]], "hidden": False})
        original = self.store.read()
        self.act("create_setlist", {"name": "Our set", "song_ids": [original["song_id"]]})
        setlists = self.store.library()["setlists"]
        copied = self.act("duplicate_song", {})
        self.assertNotEqual(copied["song_id"], original["song_id"])
        self.assertEqual(copied["sections"], original["sections"])
        self.assertEqual(copied["scroll_speed"], 41)
        blank = self.act("new_song", {})
        self.assertEqual(blank["sections"], [])
        self.assertEqual(blank["scroll_speed"], 24)
        restored = self.act("restore_document", {"document": json.loads(json.dumps(original))})
        self.assertEqual(restored["sections"], original["sections"])
        self.assertEqual(restored["scroll_speed"], 24, "JSON content restore must not replace song settings")
        opened = self.act("open_song", {"id": original["song_id"]})
        self.assertEqual(opened["sections"], original["sections"])
        self.assertEqual(opened["scroll_speed"], 41)
        self.assertEqual(opened["vocalists"], original["vocalists"])
        self.assertEqual(self.store.library()["setlists"], setlists)
        raw = self.database()
        self.assertEqual(Store(self.path).read(), opened)
        self.assertEqual(self.database(), raw, "Reopening must not rewrite stored bodies or schema")

    def test_stale_actions_are_atomic_and_repeated_updates_keep_real_undo(self):
        marker = self.insert()
        old = self.store.read()
        current = self.act("update_break", {"id": marker["id"], "seconds": 60})
        raw = self.database()
        for action, args in (("insert_break", {"section_id": self.section_id, "seconds": 10}),
                             ("update_break", {"id": marker["id"], "seconds": 20}),
                             ("remove_break", {"id": marker["id"]})):
            with self.assertRaises(Conflict):
                self.store.act(action, args, old["revision"])
        self.assertEqual(self.store.read(), current)
        self.assertEqual(self.database(), raw)
        self.act("update_break", {"id": marker["id"], "seconds": 60})
        self.assertEqual(self.act("undo", {})["sections"], old["sections"])

    def test_shared_agent_actions_and_model_guidance_match_manual_default(self):
        for action in ("insert_break", "update_break", "remove_break"):
            self.assertIn(action, ACTIONS)
            self.assertIn(action, TOOLS[2]["inputSchema"]["properties"]["action"]["enum"])
        def edit(action, args):
            return execute(self.store, "edit_arrangement", {
                "action": action, "args": args, "expected_revision": self.store.read()["revision"]})
        saved = edit("insert_break", {"section_id": self.section_id, "seconds": 30})
        marker = saved["sections"][0]["lines"][-1]
        self.assertIs(marker["break_auto_resume"], False)
        updated = edit("update_break", {"id": marker["id"], "seconds": 25, "auto_resume": True})
        self.assertIs(updated["sections"][0]["lines"][-1]["break_auto_resume"], True)
        removed = edit("remove_break", {"id": marker["id"]})
        self.assertEqual(removed["sections"], self.original["sections"])
        self.assertEqual(execute(self.store, "get_arrangement", {}), self.store.read())
        # Read the static prompt without importing optional ACP/provider packages.
        tree = ast.parse((Path(__file__).parents[1] / "vocal_split" / "agent.py").read_text())
        instructions = next(ast.literal_eval(node.value) for node in tree.body if isinstance(node, ast.Assign)
                            and any(isinstance(target, ast.Name) and target.id == "INSTRUCTIONS" for target in node.targets))
        for guide in (TOOLS[0]["description"], TOOLS[2]["description"], instructions):
            self.assertIn("manual Continue", guide)
            self.assertIn("display hold", guide.lower())
            self.assertIn("not musical timing", guide)
        self.assertIn("never infer duration from lyrics", instructions)


if __name__ == "__main__":
    unittest.main()
