"""Persistent library and phrase edits: real SQLite, exclusively temporary data."""
import copy
import json
import random
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from vocal_split.domain import Conflict, Invalid, Store, collapse_lines, demo
from vocal_split.tools import ACTIONS, TOOLS, execute


class StoreFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "songs.db"
        self.store = Store(self.path)

    def act(self, action, args=None):
        return self.store.act(action, args or {}, self.store.read()["revision"])


class LibraryTests(StoreFixture):
    def test_song_autosaves_switches_and_restarts(self):
        first = self.act("update_song", {"title": "First saved song"})
        self.act("assign_lines", {"line_ids": [first["sections"][0]["lines"][0]["id"]], "vocalist_ids": ["voice-1"]})
        first = self.store.read()
        second = self.act("new_song", {"title": "Second song"})
        self.assertNotEqual(first["song_id"], second["song_id"])
        self.assertEqual(second["vocalists"], first["vocalists"])
        self.assertEqual(second["sections"], [])
        self.assertFalse(second["can_undo"])
        self.act("import_lyrics", {"title": "Second imported", "text": "[Chorus]\nSing again"})
        self.assertEqual(len(self.store.library()["songs"]), 2)
        opened = self.act("open_song", {"id": first["song_id"]})
        self.assertEqual(opened["sections"], first["sections"])
        self.assertEqual(opened["title"], first["title"])
        self.assertEqual(Store(self.path).read(), opened)
        self.assertGreater(opened["revision"], second["revision"])
        self.assertEqual(Store(self.path).library(), self.store.library())

    def test_duplicate_is_independent_without_inherited_undo(self):
        first = self.act("update_song", {"title": "Original"})
        duplicate = self.act("duplicate_song", {})
        self.assertEqual(duplicate["title"], "Original (copy)")
        self.assertEqual(duplicate["sections"], first["sections"])
        self.assertFalse(duplicate["can_undo"])
        self.act("update_line", {"id": duplicate["sections"][0]["lines"][0]["id"], "text": "New words"})
        original = self.act("open_song", {"id": first["song_id"]})
        self.assertEqual(original["sections"], first["sections"])
        self.assertTrue(original["can_undo"])

    def test_duplicate_maximum_length_title_still_works(self):
        self.act("update_song", {"title": "x" * 200})
        duplicate = self.act("duplicate_song")
        self.assertEqual(len(duplicate["title"]), 200)
        self.assertTrue(duplicate["title"].endswith(" (copy)"))

    def test_undo_is_per_song_and_revision_global(self):
        a = self.act("update_song", {"title": "A"})
        b = self.act("new_song", {"title": "B"})
        self.act("update_song", {"title": "B edited"})
        self.act("update_settings", {"font_size": 40})
        undo_b = self.act("undo")
        self.assertEqual(undo_b["title"], "B")
        self.assertEqual(undo_b["song_id"], b["song_id"])
        self.assertFalse(undo_b["can_undo"])
        self.assertEqual(self.store.library()["settings"]["font_size"], 40)
        self.act("open_song", {"id": a["song_id"]})
        undo_a = self.act("undo")
        self.assertEqual(undo_a["title"], "Meet in the Middle")
        self.assertGreater(undo_a["revision"], undo_b["revision"])
        with self.assertRaises(Invalid):
            self.act("undo")

    def test_setlists_preserve_order_deduplicate_and_delete_membership(self):
        a = self.store.read()["song_id"]
        b = self.act("new_song", {"title": "B"})["song_id"]
        self.act("create_setlist", {"name": "Sunday", "song_ids": [b, a, b]})
        playlist = self.store.library()["setlists"][0]
        self.assertEqual(playlist["song_ids"], [b, a])
        self.act("update_setlist", {"id": playlist["id"], "name": "Practice", "song_ids": [a, b]})
        self.act("delete_song", {"id": a})
        playlist = self.store.library()["setlists"][0]
        self.assertEqual(playlist["name"], "Practice")
        self.assertEqual(playlist["song_ids"], [b])
        self.act("delete_setlist", {"id": playlist["id"]})
        self.assertEqual(self.store.library()["setlists"], [])
        self.assertEqual(len(self.store.library()["songs"]), 1)

    def test_delete_current_selects_survivor_then_last_creates_blank(self):
        first = self.store.read()
        second = self.act("new_song")
        selected = self.act("delete_song", {"id": second["song_id"]})
        self.assertEqual(selected["song_id"], first["song_id"])
        blank = self.act("delete_song", {"id": first["song_id"]})
        self.assertNotEqual(blank["song_id"], first["song_id"])
        self.assertEqual(blank["sections"], [])
        self.assertEqual(blank["vocalists"], first["vocalists"])
        self.assertFalse(blank["can_undo"])
        self.assertEqual(len(self.store.library()["songs"]), 1)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM history").fetchone()[0], 0)

    def test_settings_defaults_patch_persist_and_are_not_undoable(self):
        self.assertEqual(self.store.library()["settings"], {"mode": "performance", "font_size": 34, "scroll_speed": 24, "theme": "light", "shared_alignment": "center"})
        self.act("update_settings", {"mode": "assignment", "font_size": 80, "scroll_speed": 1.5, "theme": "dark"})
        result = self.act("update_settings", {"font_size": 20})
        self.assertFalse(result["can_undo"])
        self.assertEqual(Store(self.path).library()["settings"], {"mode": "assignment", "font_size": 20, "scroll_speed": 1.5, "theme": "dark", "shared_alignment": "center"})

    def test_library_rejections_are_atomic(self):
        before, library = self.store.read(), self.store.library()
        actions = [
            ("open_song", {"id": "missing"}), ("delete_song", {"id": "missing"}),
            ("create_setlist", {"name": "Bad", "song_ids": ["missing"]}),
            ("create_setlist", {"name": "Bad", "song_ids": {}}),
            ("update_setlist", {"id": "missing", "name": "Bad"}),
            ("delete_setlist", {"id": "missing"}), ("duplicate_song", {"title": ""}),
            ("new_song", {"title": ""}),
        ]
        for args in ({"font_size": 19}, {"font_size": True}, {"font_size": float("nan")},
                     {"scroll_speed": 0}, {"scroll_speed": 121}, {"font_size": 81},
                     {"mode": "reading"}, {"theme": "neon"}, {"unknown": 1}):
            actions.append(("update_settings", args))
        for action, args in actions:
            with self.subTest(action=action, args=args), self.assertRaises(Invalid):
                self.store.act(action, args, before["revision"])
            self.assertEqual(self.store.read(), before)
            self.assertEqual(self.store.library(), library)

    def test_global_revision_rejects_stale_library_and_song_actions(self):
        self.act("save_song")
        self.act("update_settings", {"mode": "assignment"})
        self.act("create_setlist", {"name": "Night"})
        d = self.act("open_song", {"id": self.store.read()["song_id"]})
        self.assertEqual(d["revision"], 4)
        self.assertFalse(d["can_undo"])
        for action, args in (("new_song", {}), ("update_settings", {}), ("update_song", {"title": "Lost"})):
            with self.assertRaises(Conflict):
                self.store.act(action, args, 0)
        for bad in (None, True, 4.0):
            with self.assertRaises(Invalid):
                self.store.act("save_song", {}, bad)

    def test_two_writers_share_revision_fence(self):
        revision = self.store.read()["revision"]
        barrier, outcomes = threading.Barrier(2), []
        def edit(action, args):
            other = Store(self.path)
            barrier.wait()
            try:
                other.act(action, args, revision)
                outcomes.append("saved")
            except Conflict:
                outcomes.append("conflict")
        threads = [threading.Thread(target=edit, args=("new_song", {})),
                   threading.Thread(target=edit, args=("update_settings", {"font_size": 40}))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertCountEqual(outcomes, ["saved", "conflict"])

    def test_read_only_tool_and_action_enum(self):
        before = self.store.read()
        self.assertEqual(execute(self.store, "get_library", {}), self.store.library())
        self.assertEqual(self.store.read(), before)
        listed = next(tool for tool in TOOLS if tool["name"] == "get_library")
        self.assertTrue(listed["annotations"]["readOnlyHint"])
        self.assertTrue({"merge_lines", "auto_collapse", "save_song", "open_song", "update_settings", "update_line"} <= set(ACTIONS))
        saved = execute(self.store, "edit_arrangement", {"action": "new_song", "args": {}, "expected_revision": before["revision"]})
        self.assertNotEqual(saved["song_id"], before["song_id"])

    def test_history_limit_is_independent_per_song(self):
        a = self.store.read()["song_id"]
        for i in range(105):
            self.act("update_song", {"title": str(i)})
        b = self.act("new_song")["song_id"]
        self.act("update_song", {"title": "Only B edit"})
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM history WHERE song_id=?", (a,)).fetchone()[0], 100)
            self.assertEqual(db.execute("SELECT count(*) FROM history WHERE song_id=?", (b,)).fetchone()[0], 1)


class MigrationTests(unittest.TestCase):
    def test_existing_state_and_history_migrate_once_without_content_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.db"
            original = demo()
            original["title"] = "Actual user's song"
            original["sections"][0]["lines"][0]["vocalist_ids"] = ["voice-2", "voice-1"]
            previous = copy.deepcopy(original)
            previous["title"] = "Before edit"
            original["revision"] = 19
            original["can_undo"] = True
            raw = json.dumps(original)
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, body TEXT NOT NULL)")
                db.execute("CREATE TABLE history (seq INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL)")
                db.execute("INSERT INTO state VALUES (1,19,?)", (raw,))
                db.execute("INSERT INTO history(body) VALUES (?)", (json.dumps(previous),))
            store = Store(path)
            result = store.read()
            song_id = result.pop("song_id")
            self.assertEqual(result.pop("scroll_speed"), 24)
            self.assertEqual([v.pop("alignment") for v in result["vocalists"]], ["left", "right"])
            self.assertEqual(result, original)
            with sqlite3.connect(path) as db:
                self.assertEqual(db.execute("SELECT revision,body FROM state").fetchone(), (19, raw))
            self.assertEqual(len(Store(path).library()["songs"]), 1)
            self.assertEqual(Store(path).read()["song_id"], song_id)
            store.act("new_song", {"title": "Different"}, 19)
            store.act("open_song", {"id": song_id}, 20)
            restored = store.act("undo", {}, 21)
            self.assertEqual(restored["title"], "Before edit")
            self.assertEqual(restored["revision"], 22)
            self.assertEqual(restored["sections"], previous["sections"])
            self.assertFalse(restored["can_undo"])


class PhraseTests(StoreFixture):
    def import_short(self):
        return self.act("import_lyrics", {"title": "Phrases", "text": "[Verse]\nOne\nTwo,\nThree.\nFour\nFive\n\n[Chorus]\nTogether\nAgain"})

    def test_manual_merge_orders_by_sheet_preserves_first_id_and_undo(self):
        original = self.import_short()
        lines = original["sections"][0]["lines"]
        merged = self.act("merge_lines", {"line_ids": [lines[2]["id"], lines[0]["id"], lines[1]["id"]]})
        self.assertEqual(merged["sections"][0]["lines"][0], {**lines[0], "text": "One, Two, Three."})
        self.assertEqual(len(merged["sections"][0]["lines"]), 3)
        self.assertEqual(self.act("undo")["sections"], original["sections"])

    def test_merge_accepts_assignment_order_difference_and_rejects_loss(self):
        original = self.import_short()
        lines = original["sections"][0]["lines"]
        self.act("assign_lines", {"line_ids": [lines[0]["id"]], "vocalist_ids": ["voice-1", "voice-2"]})
        self.act("assign_lines", {"line_ids": [lines[1]["id"]], "vocalist_ids": ["voice-2", "voice-1"]})
        merged = self.act("merge_lines", {"line_ids": [lines[0]["id"], lines[1]["id"]]})
        self.assertEqual(merged["sections"][0]["lines"][0]["vocalist_ids"], ["voice-1", "voice-2"])
        before = self.store.read()
        with self.assertRaises(Invalid):
            self.act("merge_lines", {"line_ids": [lines[0]["id"], lines[2]["id"]]})
        self.assertEqual(self.store.read(), before)

    def test_invalid_merges_and_edits_are_atomic(self):
        original = self.import_short()
        first, second = original["sections"]
        ids = [line["id"] for line in first["lines"]]
        bad = [[], [ids[0]], [ids[0], ids[0]], [ids[0], ids[2]], [ids[0], "missing"], [ids[0], second["lines"][0]["id"]], [None, ids[0]]]
        for line_ids in bad:
            with self.subTest(line_ids=line_ids), self.assertRaises(Invalid):
                self.act("merge_lines", {"line_ids": line_ids})
        for args in ({"max_chars": True}, {"max_chars": 0}, {"max_chars": 5001}, {"section_id": "missing"}):
            with self.assertRaises(Invalid):
                self.act("auto_collapse", args)
        for args in ({"id": ids[0], "text": ""}, {"id": ids[0], "text": "x" * 5001}, {"id": "missing", "text": "hi"}):
            with self.assertRaises(Invalid):
                self.act("update_line", args)
        self.assertEqual(self.store.read(), original)

    def test_auto_collapse_preserves_sections_sentences_assignments_and_is_idempotent(self):
        original = self.import_short()
        lines = original["sections"][0]["lines"]
        self.act("assign_lines", {"line_ids": [line["id"] for line in lines[:3]], "vocalist_ids": ["voice-1"]})
        original = self.store.read()
        collapsed = self.act("auto_collapse")
        self.assertEqual([line["text"] for line in collapsed["sections"][0]["lines"]], ["One, Two, Three.", "Four, Five"])
        self.assertEqual([s["id"] for s in collapsed["sections"]], [s["id"] for s in original["sections"]])
        self.assertEqual(collapsed["sections"][0]["lines"][0]["vocalist_ids"], ["voice-1"])
        self.assertEqual(collapsed["sections"][1]["lines"][0]["text"], "Together, Again")
        self.assertEqual(self.act("auto_collapse")["sections"], collapsed["sections"])
        self.assertEqual(self.act("undo")["sections"], original["sections"])

    def test_repeated_noop_collapses_preserve_real_undo_history(self):
        original = self.import_short()
        collapsed = self.act("auto_collapse")
        for _ in range(105):
            result = self.act("auto_collapse")
            self.assertEqual(result["sections"], collapsed["sections"])
        self.assertEqual(result["revision"], collapsed["revision"] + 105)
        self.assertEqual(self.act("undo")["sections"], original["sections"])
        self.assertEqual(self.act("undo")["title"], "Meet in the Middle")
        self.assertFalse(self.store.read()["can_undo"])

    def test_section_only_collapse_and_long_lines(self):
        original = self.import_short()
        second = original["sections"][1]
        self.act("update_line", {"id": second["lines"][0]["id"], "text": "x" * 80})
        original = self.store.read()
        result = self.act("auto_collapse", {"section_id": second["id"], "max_chars": 72})
        self.assertEqual(result["sections"], original["sections"])
        result = self.act("auto_collapse", {"section_id": original["sections"][0]["id"], "max_chars": 10})
        self.assertEqual(result["sections"][1], original["sections"][1])
        self.assertTrue(all(len(line["text"]) <= 10 for line in result["sections"][0]["lines"]))

    def test_update_line_persists_and_undo_restores_id(self):
        original = self.import_short()
        line = original["sections"][0]["lines"][0]
        edited = self.act("update_line", {"id": line["id"], "text": "Manually revised words"})
        self.assertEqual(edited["sections"][0]["lines"][0], {**line, "text": "Manually revised words"})
        self.assertEqual(Store(self.path).read(), edited)
        self.assertEqual(self.act("undo")["sections"], original["sections"])

    def test_merge_over_line_limit_rolls_back_and_small_collapse_limit_is_safe(self):
        original = self.import_short()
        ids = [line["id"] for line in original["sections"][0]["lines"][:2]]
        for lid in ids:
            self.act("update_line", {"id": lid, "text": "x" * 3000})
        before = self.store.read()
        with self.assertRaises(Invalid):
            self.act("merge_lines", {"line_ids": ids})
        self.assertEqual(self.store.read(), before)
        self.assertEqual(self.act("auto_collapse", {"max_chars": 1})["sections"], before["sections"])

    def test_collapse_fixed_point_across_varied_phrase_boundaries(self):
        rng = random.Random(718)
        for _ in range(200):
            lines = [{"id": str(i), "text": "word " * rng.randint(1, 12) + rng.choice(("end", "end,", "end.", "end!", "end?", "end;")),
                      "vocalist_ids": rng.choice(([], ["a"], ["b"], ["a", "b"], ["b", "a"]))} for i in range(30)]
            maximum = rng.randint(10, 120)
            collapsed = collapse_lines(lines, maximum)
            self.assertEqual(collapse_lines(collapsed, maximum), collapsed)
            self.assertEqual(sum(line["text"].split().count("word") for line in lines),
                             sum(line["text"].split().count("word") for line in collapsed))


if __name__ == "__main__":
    unittest.main()
