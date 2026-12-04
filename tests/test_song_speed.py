"""Per-song scroll speeds, legacy preservation, shared tools and revision fence."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from vocal_split.domain import Conflict, Invalid, Store
from vocal_split.tools import execute


class SongSpeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'songs.sqlite3'
        self.store = Store(self.path)

    def act(self, action, args=None):
        return self.store.act(action, args or {}, self.store.read()['revision'])

    def speed(self):
        self.assertEqual(self.store.read()['scroll_speed'], self.store.library()['settings']['scroll_speed'])
        return self.store.read()['scroll_speed']

    def test_songs_remember_independent_speeds_across_switch_and_restart(self):
        first = self.store.read()['song_id']
        self.act('update_settings', {'scroll_speed': 17, 'font_size': 42})
        second = self.act('new_song', {'title': 'Second original test'})['song_id']
        self.assertEqual(self.speed(), 24)
        self.act('update_settings', {'scroll_speed': 61.5})
        self.act('open_song', {'id': first})
        self.assertEqual(self.speed(), 17)
        self.assertEqual(self.store.library()['settings']['font_size'], 42)
        self.act('open_song', {'id': second})
        self.assertEqual(self.speed(), 61.5)
        self.store = Store(self.path)
        self.assertEqual(self.speed(), 61.5)
        self.act('open_song', {'id': first})
        self.assertEqual(self.speed(), 17)

    def test_duplicate_inherits_speed_but_changes_are_independent(self):
        first = self.act('update_settings', {'scroll_speed': 55})['song_id']
        second = self.act('duplicate_song')['song_id']
        self.assertEqual(self.speed(), 55)
        self.act('update_settings', {'scroll_speed': 12})
        self.act('open_song', {'id': first})
        self.assertEqual(self.speed(), 55)
        self.act('open_song', {'id': second})
        self.assertEqual(self.speed(), 12)

    def test_speed_not_undone_with_lyrics_or_stored_in_lyric_snapshots(self):
        before = self.store.read()
        self.act('update_song', {'title': 'Temporary edit'})
        self.act('update_settings', {'scroll_speed': 39})
        restored = self.act('undo')
        self.assertEqual(restored['title'], before['title'])
        self.assertEqual(restored['sections'], before['sections'])
        self.assertEqual(self.speed(), 39)
        with self.store.connect() as db:
            raw = db.execute('select body from state').fetchone()[0]
            self.assertNotIn('scroll_speed', json.loads(raw))

    def test_delete_cleans_setting_and_last_blank_uses_default(self):
        first = self.act('update_settings', {'scroll_speed': 18})['song_id']
        self.act('new_song')
        self.act('delete_song', {'id': first})
        with self.store.connect() as db:
            self.assertIsNone(db.execute('select * from song_settings where song_id=?', (first,)).fetchone())
        current = self.act('update_settings', {'scroll_speed': 79})['song_id']
        self.act('delete_song', {'id': current})
        self.assertEqual(self.speed(), 24)

    def test_manual_and_agent_speed_edits_share_song_scope_and_stale_rejects(self):
        first = self.store.read()
        second = self.act('new_song')
        with self.assertRaises(Conflict):
            self.store.act('update_settings', {'scroll_speed': 77}, first['revision'])
        self.assertEqual(self.speed(), 24)
        saved = execute(self.store, 'edit_arrangement', {'action': 'update_settings', 'args': {'scroll_speed': 77}, 'expected_revision': second['revision']})
        self.assertEqual(saved['scroll_speed'], 77)
        self.act('open_song', {'id': first['song_id']})
        self.assertEqual(self.speed(), 24)
        for value in [0, 121, True, None, '42', float('nan')]:
            with self.subTest(value=value), self.assertRaises(Invalid):
                self.act('update_settings', {'scroll_speed': value})
        self.assertEqual(self.speed(), 24)

    def test_legacy_migration_keeps_current_speed_only_without_rewriting_songs(self):
        first = self.store.read()['song_id']
        second = self.act('new_song')['song_id']
        with self.store.connect() as db:
            db.execute('drop table song_settings')
            prefs = json.loads(db.execute('select settings from library_state').fetchone()[0])
            prefs['scroll_speed'] = 47
            db.execute('update library_state set settings=?', (json.dumps(prefs),))
            before_state = db.execute('select revision,body from state').fetchone()
            before_songs = db.execute('select id,body,updated_at from songs order by id').fetchall()
            before_history = db.execute('select * from history order by seq').fetchall()
        self.store = Store(self.path)
        self.assertEqual(self.speed(), 47)
        with self.store.connect() as db:
            self.assertEqual(db.execute('select revision,body from state').fetchone(), before_state)
            self.assertEqual(db.execute('select id,body,updated_at from songs order by id').fetchall(), before_songs)
            self.assertEqual(db.execute('select * from history order by seq').fetchall(), before_history)
        self.act('open_song', {'id': first})
        self.assertEqual(self.speed(), 24)
        self.store = Store(self.path)
        self.assertEqual(self.speed(), 24)
        self.act('open_song', {'id': second})
        self.assertEqual(self.speed(), 47)


if __name__ == '__main__': unittest.main()
