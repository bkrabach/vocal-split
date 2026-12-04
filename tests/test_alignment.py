"""Persistent optional alignment without modifying legacy songs on read."""
import copy
import tempfile
import unittest
from pathlib import Path
from vocal_split.domain import Invalid, Store, validate_document
from vocal_split.tools import execute


class AlignmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / 'arrangement.sqlite3'
        self.store = Store(self.path)

    def tearDown(self):
        self.temp.cleanup()

    def act(self, name, args):
        return self.store.act(name, args, self.store.read()['revision'])

    def test_legacy_read_does_not_rewrite_song(self):
        before = self.store.read()
        self.assertEqual(before['vocalists'][0]['alignment'], 'left')
        self.assertEqual(validate_document(before)['vocalists'], before['vocalists'])
        with self.store.connect() as db:
            body = db.execute('select body from state where id=1').fetchone()[0]
        self.assertEqual(Store(self.path).read(), before)
        with self.store.connect() as db:
            self.assertEqual(db.execute('select body from state where id=1').fetchone()[0], body)
        self.assertEqual(self.store.library()['settings']['shared_alignment'], 'center')

    def test_new_singers_alternate_and_custom_persists(self):
        doc = self.act('add_vocalist', {'name': 'Third'})
        self.assertEqual(doc['vocalists'][-1]['alignment'], 'left')
        doc = self.act('add_vocalist', {'name': 'Fourth'})
        self.assertEqual(doc['vocalists'][-1]['alignment'], 'right')
        first = doc['vocalists'][0]
        doc = self.act('update_vocalist', {'id': first['id'], 'alignment': 'center'})
        self.assertEqual(doc['vocalists'][0], {**first, 'alignment': 'center'})
        self.assertEqual(Store(self.path).read(), doc)
        self.act('update_song', {'title': 'Temporary title'})
        restored = self.act('undo', {})
        self.assertEqual(restored['vocalists'][0], {**first, 'alignment': 'center'})
        copied = self.act('duplicate_song', {})
        self.assertEqual(copied['vocalists'], restored['vocalists'])

    def test_shared_setting_and_agent_use_same_action(self):
        before = self.store.read()
        after = execute(self.store, 'edit_arrangement', {'action': 'update_settings', 'args': {'shared_alignment': 'right'}, 'expected_revision': before['revision']})
        self.assertEqual(after['sections'], before['sections'])
        self.assertEqual(after['vocalists'], before['vocalists'])
        self.assertEqual(Store(self.path).library()['settings']['shared_alignment'], 'right')
        changed = execute(self.store, 'edit_arrangement', {'action': 'update_vocalist', 'args': {'id': 'voice-1', 'alignment': 'right'}, 'expected_revision': after['revision']})
        self.assertEqual(changed['vocalists'][0]['alignment'], 'right')

    def test_invalid_alignment_is_atomic(self):
        before = self.store.read()
        for invalid in [None, '', 'justify', 'LEFT', 0, [], {}]:
            with self.subTest(value=invalid):
                for action, args in [('add_vocalist', {'name': 'Invalid', 'alignment': invalid}), ('update_vocalist', {'id': 'voice-1', 'alignment': invalid}), ('update_settings', {'shared_alignment': invalid})]:
                    with self.assertRaises(Invalid):
                        self.act(action, args)
                doc = copy.deepcopy(before)
                doc['vocalists'][0]['alignment'] = invalid
                with self.assertRaises(Invalid):
                    self.act('restore_document', {'document': doc})
        self.assertEqual(self.store.read(), before)


if __name__ == '__main__': unittest.main()
