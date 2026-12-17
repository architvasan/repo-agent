"""A blocked tool must never ship in a verified-only pack."""
import unittest

from repoagent import campaigns


def card(**platforms):
    return {'key': 'git:x/y', 'name': 'y', 'platforms': platforms}


class BlockedNeverVerified(unittest.TestCase):
    def test_a_stamp_alone_verifies(self):
        c = card(aurora={'verified_on': {'tier': 3}})
        self.assertEqual(campaigns._verified_machines(c), ['aurora'])

    def test_a_block_beside_a_stamp_does_NOT_verify(self):
        """The regression: both fields set used to count as verified."""
        c = card(aurora={'verified_on': {'tier': 2},
                         'blocked': 'FALSE PASS: import exits 0 but loads nothing'})
        self.assertEqual(campaigns._verified_machines(c), [],
                         'a blocked tool must not count as proven')

    def test_the_block_wins_even_at_tier_3(self):
        c = card(aurora={'verified_on': {'tier': 3}, 'blocked': 'weights gone'})
        self.assertEqual(campaigns._verified_machines(c), [])

    def test_other_machines_are_unaffected(self):
        """A block is per-machine; it must not condemn a machine that is fine."""
        c = card(aurora={'verified_on': {'tier': 3}, 'blocked': 'broken here'},
                 polaris={'verified_on': {'tier': 3}})
        self.assertEqual(campaigns._verified_machines(c), ['polaris'])

    def test_a_block_with_no_stamp_is_simply_unverified(self):
        c = card(aurora={'blocked': 'not installed'})
        self.assertEqual(campaigns._verified_machines(c), [])

    def test_contradiction_is_reported_not_hidden(self):
        c = card(aurora={'verified_on': {'tier': 2}, 'blocked': 'empty namespace'})
        rows = campaigns.blocked_but_stamped(c)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['machine'], 'aurora')
        self.assertEqual(rows[0]['tier'], 2)
        self.assertIn('block wins', rows[0]['treated_as'])
        self.assertIn('clear the', rows[0]['to_resolve'])

    def test_a_consistent_card_reports_no_contradiction(self):
        self.assertEqual(
            campaigns.blocked_but_stamped(card(aurora={'verified_on': {'tier': 3}})),
            [])


if __name__ == '__main__':
    unittest.main()
