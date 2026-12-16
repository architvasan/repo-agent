"""Being unable to look must never read as 'the tool is absent'."""
import pathlib
import tempfile
import unittest

from repoagent import config as config_mod
from repoagent import provision


class RecordedStateTests(unittest.TestCase):
    """_recorded_state turns a card into one of a FIXED set of answers."""

    def test_a_recorded_interpreter_means_installed(self):
        card = {'platforms': {'aurora': {
            'interpreter_verified': {'python': '/x/bin/python', 'imports': 'foo',
                                     'checked_on': '2026-12-16'},
            'verified_on': {'tier': 3}}}}
        r = provision._recorded_state(card, 'aurora')
        self.assertEqual(r['state'], 'installed')
        self.assertEqual(r['tier'], 3)
        self.assertIn('not proof it imports today', r['how_much_this_proves'],
                      'a past import must not be sold as a present guarantee')

    def test_blocked_is_its_own_state_not_missing(self):
        card = {'platforms': {'aurora': {'blocked': 'venv is empty',
                                         'blocked_kind': 'not_installed'}}}
        r = provision._recorded_state(card, 'aurora')
        self.assertEqual(r['state'], 'blocked')
        self.assertIn('known failure', r['note'],
                      'installing over a recorded block repeats a known failure')

    def test_no_recipe_is_unknown_not_missing(self):
        """The distinction that matters: nothing to check vs checked and absent."""
        card = {'platforms': {'aurora': {}}}
        r = provision._recorded_state(card, 'aurora')
        self.assertEqual(r['state'], 'unknown')
        self.assertEqual(r['unknown_reason'], 'no_recipe')

    def test_recipe_but_no_run_is_flagged_as_unconfirmed(self):
        card = {'platforms': {'aurora': {'install': ['pip install x']}}}
        r = provision._recorded_state(card, 'aurora')
        self.assertEqual(r['state'], 'missing_by_record')
        self.assertIn('confirm', r['note'].lower())

    def test_tier2_run_without_interpreter_is_installed_but_qualified(self):
        card = {'platforms': {'aurora': {'verified_on': {'tier': 2}}}}
        r = provision._recorded_state(card, 'aurora')
        self.assertEqual(r['state'], 'installed')
        self.assertIn('no interpreter', r['how_much_this_proves'].lower())


class SurveyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # store.by_key wants the real Config (a dict with attribute access),
        # not a bare dict -- a plain dict fails on cfg.corpus_dir.
        self.cfg = config_mod.Config({'state_dir': self.tmp.name,
                                      'corpus_dir': pathlib.Path(self.tmp.name),
                                      'kg_triples': None})

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_key_with_no_card_is_unknown_with_a_reason(self):
        out = provision.survey(self.cfg, ['git:nobody/nothing'], machine='aurora')
        row = out['rows'][0]
        self.assertEqual(row['state'], 'unknown')
        self.assertEqual(row['unknown_reason'], 'no_card')
        self.assertIn(row['unknown_reason'], provision.UNKNOWN_REASONS)

    def test_offline_survey_says_it_is_a_record_not_a_measurement(self):
        out = provision.survey(self.cfg, [], machine='aurora')
        self.assertIn('not from the machine',
                      out['this_is_a_record_not_a_measurement'])

    def test_order_is_preserved(self):
        keys = ['git:a/1', 'git:a/2', 'git:a/3']
        out = provision.survey(self.cfg, keys, machine='aurora')
        self.assertEqual([r['key'] for r in out['rows']], keys)


class LiveCheckTests(unittest.TestCase):
    def test_unreachable_machine_is_unknown_never_missing(self):
        """The load-bearing guarantee of this module."""
        cfg = config_mod.Config({'mcp_url': 'http://127.0.0.1:1/mcp'})  # nothing listens on port 1
        r = provision._live_check(cfg, [], 'aurora', 'debug')
        self.assertFalse(r['reached'])
        self.assertEqual(r['unknown_reason'], 'machine_unreachable')
        self.assertIn('not evidence a tool is', r['what_this_means'])
        self.assertIn('nothing will be installed', r['what_this_means'])


if __name__ == '__main__':
    unittest.main()
