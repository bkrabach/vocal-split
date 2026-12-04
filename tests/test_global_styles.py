"""Singer presentation is shared by stable ID, not song lyric snapshots."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from vocal_split.domain import Store, Conflict, Invalid
from vocal_split.tools import execute


class GlobalStyleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'songs.sqlite3'
        self.store = Store(self.path)

    def act(self, action, args=None):
        return self.store.act(action, args or {}, self.store.read()['revision'])

    def test_styles_follow_singer_across_songs_restart_and_undo(self):
        first = self.store.read()
        second = self.act('duplicate_song', {'title': 'Other original arrangement'})
        self.act('update_vocalist', {'id': 'voice-1', 'color': '#112233', 'alignment': 'right'})
        self.act('open_song', {'id': first['song_id']})
        current = self.store.read()
        self.assertEqual(current['sections'], first['sections'])
        self.assertEqual(current['vocalists'][0]['color'], '#112233')
        self.assertEqual(current['vocalists'][0]['alignment'], 'right')
        self.act('update_song', {'title': 'Temporary title'})
        self.act('update_vocalist', {'id': 'voice-1', 'color': '#554433', 'alignment': 'center'})
        restored = self.act('undo')
        self.assertEqual(restored['title'], first['title'])
        self.assertEqual(restored['vocalists'][0]['color'], '#554433')
        self.assertEqual(restored['vocalists'][0]['alignment'], 'center')
        self.assertEqual(Store(self.path).read(), restored)
        reopened = self.act('open_song', {'id': second['song_id']})
        self.assertEqual(reopened['vocalists'][0]['color'], '#554433')
        self.assertEqual(reopened['vocalists'][0]['alignment'], 'center')
        self.assertEqual(reopened['sections'], second['sections'])

    def test_style_only_not_in_lyric_undo_and_mixed_rename_undo_keeps_style(self):
        before = self.store.read()
        self.act('update_vocalist', {'id': 'voice-1', 'color': '#123456'})
        self.assertFalse(self.store.read()['can_undo'])
        renamed = self.act('update_vocalist', {'id': 'voice-1', 'name': 'New display name', 'alignment': 'right'})
        restored = self.act('undo')
        self.assertEqual(restored['vocalists'][0]['name'], before['vocalists'][0]['name'])
        self.assertEqual(restored['vocalists'][0]['color'], '#123456')
        self.assertEqual(restored['vocalists'][0]['alignment'], 'right')
        self.assertEqual(restored['sections'], before['sections'])

    def test_same_names_different_ids_not_linked_and_import_cannot_reset_existing_style(self):
        first = self.store.read()
        self.act('update_vocalist', {'id': 'voice-1', 'color': '#010203', 'alignment': 'right'})
        doc = copy.deepcopy(first)
        doc['vocalists'][1]['id'] = 'independent-singer'
        doc['vocalists'][1]['color'] = '#abcdef'
        self.act('restore_document', {'document': doc})
        self.assertEqual(self.store.read()['vocalists'][0]['color'], '#010203')
        doc = self.store.read()
        doc['vocalists'][0]['id'] = 'another-person'
        doc['vocalists'][0]['color'] = '#999999'
        for section in doc['sections']:
            for line in section['lines']: line['vocalist_ids'] = []
        restored = self.act('restore_document', {'document': doc})
        self.assertEqual(restored['vocalists'][0]['color'], '#999999')
        self.assertEqual(restored['vocalists'][1]['color'], '#abcdef')

    def test_delete_remove_undo_and_new_song_keep_shared_style_and_song_speed(self):
        first = self.store.read()['song_id']
        self.act('update_settings', {'scroll_speed': 21})
        second = self.act('new_song')['song_id']
        self.act('update_settings', {'scroll_speed': 62})
        self.act('update_vocalist', {'id': 'voice-1', 'color': '#112233', 'alignment': 'center'})
        self.act('remove_vocalist', {'id': 'voice-1'})
        restored = self.act('undo')
        self.assertEqual(restored['vocalists'][0]['color'], '#112233')
        self.assertEqual(restored['scroll_speed'], 62)
        reopened = self.act('open_song', {'id': first})
        self.assertEqual(reopened['vocalists'][0]['color'], '#112233')
        self.assertEqual(reopened['scroll_speed'], 21)
        self.act('delete_song', {'id': second})
        self.assertEqual(self.store.read()['vocalists'][0]['color'], '#112233')

    def test_migration_current_song_wins_without_raw_lyric_rewrites(self):
        a = self.store.read()
        b = self.act('duplicate_song')
        with self.store.connect() as db:
            db.execute('drop table vocalist_styles')
            raw = json.loads(db.execute('select body from state').fetchone()[0])
            raw['vocalists'][0].update(color='#778899', alignment='right')
            db.execute('update state set body=?', (json.dumps(raw),))
            state = db.execute('select revision,body from state').fetchone()
            songs = db.execute('select * from songs order by id').fetchall()
            history = db.execute('select * from history order by seq').fetchall()
        self.store = Store(self.path)
        self.assertEqual(self.store.read()['vocalists'][0]['color'], '#778899')
        with self.store.connect() as db:
            self.assertEqual(db.execute('select revision,body from state').fetchone(), state)
            self.assertEqual(db.execute('select * from songs order by id').fetchall(), songs)
            self.assertEqual(db.execute('select * from history order by seq').fetchall(), history)
        self.act('open_song', {'id': a['song_id']})
        self.assertEqual(self.store.read()['vocalists'][0]['color'], '#778899')
        self.assertEqual(self.store.read()['vocalists'][0]['alignment'], 'right')

    def test_agent_same_shared_styles_and_bad_request_atomic(self):
        first = self.store.read()
        execute(self.store, 'edit_arrangement', {'action': 'update_vocalist', 'args': {'id': 'voice-1', 'color': '#654321', 'alignment': 'right'}, 'expected_revision': first['revision']})
        before = self.store.read()
        with self.assertRaises(Conflict):
            self.store.act('update_vocalist', {'id': 'voice-1', 'color': '#000000'}, first['revision'])
        with self.assertRaises(Invalid):
            self.act('update_vocalist', {'id': 'voice-1', 'color': '#000000', 'alignment': 'invalid'})
        self.assertEqual(self.store.read(), before)
        normalized = self.act('update_vocalist', {'id': ' voice-1 ', 'color': '#998877'})
        self.assertEqual(normalized['vocalists'][0]['color'], '#998877')


if __name__ == '__main__': unittest.main()
