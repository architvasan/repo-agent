"""What a drill record must guarantee, and what it must refuse to assume."""
import json
import tempfile
import unittest
from pathlib import Path

from repoagent import drills


class DrillTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = {'state_dir': self.tmp.name}

    def tearDown(self):
        self.tmp.cleanup()

    # -- model names people actually type -------------------------------------
    def test_loose_model_name_resolves_and_says_how(self):
        known = ['inkling-2-small', 'claude-opus-5']
        for typed in ('inkling 2 small', 'Inkling2Small', 'inkling-2-small'):
            r = drills.resolve_model(typed, known)
            self.assertEqual(r['resolved'], 'inkling-2-small', typed)
            self.assertTrue(r['confident'], typed)
            self.assertTrue(r['how'], 'must always report HOW it matched')

    def test_fragment_matching_one_model_resolves(self):
        r = drills.resolve_model('inkling', ['inkling-2-small', 'claude-opus-5'])
        self.assertEqual(r['resolved'], 'inkling-2-small')

    def test_ambiguous_fragment_refuses_to_guess(self):
        r = drills.resolve_model('inkling', ['inkling-2-small', 'inkling-2-large'])
        self.assertEqual(r['resolved'], '', 'must not pick one of two silently')
        self.assertEqual(len(r['candidates']), 2)
        self.assertFalse(r['confident'])

    def test_unknown_name_is_passed_through_but_flagged(self):
        r = drills.resolve_model('totally-made-up', ['inkling-2-small'])
        self.assertEqual(r['resolved'], '')
        self.assertFalse(r['confident'])
        self.assertIn('check_this', r, 'an unknown name must warn, not fail silently')

    def test_unique_prefix_is_treated_as_confident(self):
        # A dropped final letter leaves a unique PREFIX, which is a strong signal,
        # so this resolves confidently via substring rather than fuzzy matching.
        r = drills.resolve_model('inkling-2-smal', ['inkling-2-small'])
        self.assertEqual(r['resolved'], 'inkling-2-small')
        self.assertTrue(r['confident'])

    def test_transposed_spelling_resolves_but_is_not_confident(self):
        # Transposed letters are NOT a substring either way, so this takes the
        # similarity path -- which must resolve but must not claim confidence.
        r = drills.resolve_model('inkilng-2-small', ['inkling-2-small'])
        self.assertEqual(r['resolved'], 'inkling-2-small')
        self.assertFalse(r['confident'], 'a fuzzy hit must not claim confidence')
        self.assertIn('check_this', r)

    # -- the claim/verdict split ----------------------------------------------
    def test_agent_claim_and_reader_verdict_are_separate_fields(self):
        d = drills.start(self.cfg, 'git:example/tool', 'inkling-2-small')
        a = drills.record_attempt(self.cfg, d['id'], steps=8,
                                  state='claimed_pass', evidence='ran it')
        self.assertEqual(a['state'], 'claimed_pass')
        self.assertEqual(a['verdict'], 'unreviewed',
                         'a fresh attempt is never pre-approved')

    def test_a_claimed_pass_can_be_reviewed_as_false(self):
        d = drills.start(self.cfg, 'git:example/tool', 'inkling-2-small')
        drills.record_attempt(self.cfg, d['id'], steps=5, state='claimed_pass')
        r = drills.review_attempt(self.cfg, d['id'], 1, 'false_pass',
                                  'evidence was a help text, not a run')
        self.assertEqual(r['verdict'], 'false_pass')
        prog = drills.progress(drills.load(self.cfg)['drills'][0])
        self.assertFalse(prog['reached_genuine_pass'],
                         'a claimed pass must not count as a genuine one')

    def test_bad_state_and_bad_verdict_are_rejected(self):
        d = drills.start(self.cfg, 'git:example/tool', 'm')
        with self.assertRaises(ValueError):
            drills.record_attempt(self.cfg, d['id'], steps=1, state='passed')
        drills.record_attempt(self.cfg, d['id'], steps=1, state='claimed_pass')
        with self.assertRaises(ValueError):
            drills.review_attempt(self.cfg, d['id'], 1, 'looks-fine')

    # -- progress is only meaningful against different cards -------------------
    def test_progress_tracks_steps_and_fixes(self):
        d = drills.start(self.cfg, 'git:example/tool', 'inkling-2-small')
        drills.record_attempt(self.cfg, d['id'], steps=14, state='no_verdict',
                              card_sha='a' * 40)
        drills.record_fix(self.cfg, d['id'], what='named the interpreter',
                          why='agent probed 3 wrong paths', after_attempt=1)
        drills.record_attempt(self.cfg, d['id'], steps=6, state='claimed_pass',
                              card_sha='b' * 40)
        drills.review_attempt(self.cfg, d['id'], 2, 'genuine_pass', 'real output')
        prog = drills.progress(drills.load(self.cfg)['drills'][0])
        self.assertEqual(prog['steps_saved_first_to_last'], 8)
        self.assertEqual(prog['fixes'], 1)
        self.assertTrue(prog['reached_genuine_pass'])
        self.assertEqual(prog['first_genuine_pass_attempt'], 2)
        self.assertIn('card_sha', prog['caution'],
                      'must warn that same-card comparisons prove nothing')

    def test_each_attempt_records_that_context_was_fresh(self):
        d = drills.start(self.cfg, 'git:example/tool', 'm')
        a = drills.record_attempt(self.cfg, d['id'], steps=3, state='claimed_fail')
        self.assertIn('fresh', a['context'])

    # -- durability -----------------------------------------------------------
    def test_a_corrupt_store_does_not_look_like_zero_drills(self):
        p = Path(self.tmp.name) / drills.DEFAULT_FILE
        p.write_text('{not json')
        d = drills.load(self.cfg)
        self.assertEqual(d['drills'], [])
        self.assertIn('unreadable', d,
                      'a corrupt file must be distinguishable from an empty one')

    def test_drill_survives_a_reload(self):
        d = drills.start(self.cfg, 'git:example/tool', 'inkling 2 small',
                         known_models=['inkling-2-small'])
        drills.record_attempt(self.cfg, d['id'], steps=2, state='claimed_fail')
        again = drills.load(self.cfg)['drills'][0]
        self.assertEqual(again['model'], 'inkling-2-small')
        self.assertEqual(again['model_input'], 'inkling 2 small',
                         'what the user typed is kept, not overwritten')
        self.assertEqual(len(again['attempts']), 1)

    def test_skill_key_is_required(self):
        with self.assertRaises(ValueError):
            drills.start(self.cfg, '', 'inkling-2-small')


if __name__ == '__main__':
    unittest.main()
