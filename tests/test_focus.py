"""A focus list must keep the user's intent authoritative."""
import tempfile
import unittest
from pathlib import Path

from repoagent import focus


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = {'state_dir': self.tmp.name}
        focus.create(self.cfg, 'port-these', note='aurora port', by='avasan')

    def tearDown(self):
        self.tmp.cleanup()

    # -- the list is the user's ----------------------------------------------
    def test_an_agent_cannot_add_work_to_your_list(self):
        focus.add(self.cfg, 'port-these', ['git:a/b'])
        with self.assertRaises(PermissionError):
            focus.set_state(self.cfg, 'port-these', 'git:a/b', 'todo',
                            by='claude', actor_is_user=False)

    def test_an_agent_cannot_quietly_drop_an_item(self):
        focus.add(self.cfg, 'port-these', ['git:a/b'])
        with self.assertRaises(PermissionError):
            focus.set_state(self.cfg, 'port-these', 'git:a/b', 'dropped',
                            by='claude', actor_is_user=False)
        # the owner may
        it = focus.set_state(self.cfg, 'port-these', 'git:a/b', 'dropped',
                             by='avasan', actor_is_user=True)
        self.assertEqual(it['state'], 'dropped')

    def test_order_added_is_the_order_worked(self):
        focus.add(self.cfg, 'port-these', ['git:a/1', 'git:a/2', 'git:a/3'])
        nxt = focus.next_up(self.cfg, 'port-these', limit=2)
        self.assertEqual([n['key'] for n in nxt['next']], ['git:a/1', 'git:a/2'])
        self.assertEqual(nxt['remaining_todo'], 3)

    # -- states that assert work must carry evidence --------------------------
    def test_ported_validated_blocked_require_evidence(self):
        focus.add(self.cfg, 'port-these', ['git:a/b'])
        for st in ('ported', 'validated', 'blocked'):
            with self.assertRaises(ValueError, msg=st):
                focus.set_state(self.cfg, 'port-these', 'git:a/b', st, by='claude')
        it = focus.set_state(self.cfg, 'port-these', 'git:a/b', 'validated',
                             by='claude', evidence='PBS job 9218166, tile 2')
        self.assertEqual(it['state'], 'validated')
        self.assertIn('9218166', it['evidence'])

    def test_claimed_needs_no_evidence_because_it_asserts_nothing(self):
        focus.add(self.cfg, 'port-these', ['git:a/b'])
        it = focus.set_state(self.cfg, 'port-these', 'git:a/b', 'claimed',
                             by='claude')
        self.assertEqual(it['state'], 'claimed')
        self.assertEqual(focus.next_up(self.cfg, 'port-these')['already_claimed'],
                         ['git:a/b'])

    def test_every_move_is_kept_not_overwritten(self):
        focus.add(self.cfg, 'port-these', ['git:a/b'])
        focus.set_state(self.cfg, 'port-these', 'git:a/b', 'claimed', by='claude')
        focus.set_state(self.cfg, 'port-these', 'git:a/b', 'ported', by='claude',
                        evidence='installed with --no-deps')
        focus.set_state(self.cfg, 'port-these', 'git:a/b', 'validated', by='claude',
                        evidence='job 123 tile 4')
        s = focus.summary(self.cfg, 'port-these')['lists']['port-these']
        self.assertEqual(s['items'][0]['moves'], 3,
                         'the whole path through the states is auditable')

    # -- a wanted tool with no card is a normal case --------------------------
    def test_a_key_with_no_card_is_accepted_and_flagged(self):
        r = focus.add(self.cfg, 'port-these', ['git:nobody/newtool'],
                      corpus_keys={'git:a/b'})
        self.assertEqual(r['not_in_corpus'], ['git:nobody/newtool'])
        s = focus.summary(self.cfg, 'port-these')['lists']['port-these']
        self.assertTrue(s['items'][0]['not_in_corpus'],
                        'wanting a tool that has no card yet must not be refused')

    def test_duplicates_are_reported_not_silently_merged(self):
        focus.add(self.cfg, 'port-these', ['git:a/b'])
        r = focus.add(self.cfg, 'port-these', ['git:a/b', 'git:c/d'])
        self.assertEqual(r['added'], ['git:c/d'])
        self.assertEqual(r['already_present'], ['git:a/b'])

    # -- it is a tracker, not a claim about a tool ----------------------------
    def test_summary_says_a_state_is_not_proof(self):
        s = focus.summary(self.cfg)
        self.assertIn('not proof', s['what_a_state_means'])

    # -- durability -----------------------------------------------------------
    def test_corrupt_store_is_not_an_empty_list(self):
        Path(self.tmp.name, focus.DEFAULT_FILE).write_text('{broken')
        d = focus.load(self.cfg)
        self.assertEqual(d['lists'], {})
        self.assertIn('unreadable', d)

    def test_duplicate_list_name_is_refused(self):
        with self.assertRaises(ValueError):
            focus.create(self.cfg, 'port-these')

    def test_unknown_list_names_what_exists(self):
        with self.assertRaises(KeyError) as cm:
            focus.next_up(self.cfg, 'nope')
        self.assertIn('port-these', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
