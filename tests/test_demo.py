import json
import unittest
from pathlib import Path

from softline.recommendation import recommend


class FixtureTests(unittest.TestCase):
    def test_fixture_supports_three_two_and_no_cards(self):
        path = Path(__file__).resolve().parents[1] / 'data' / 'demo.json'
        fixture = json.loads(path.read_text(encoding='utf-8'))
        selections = {
            profile['id']: recommend(profile, fixture['offers'], fixture['relations'])
            for profile in fixture['profiles']
        }
        self.assertEqual({profile: len(data['cards']) for profile, data in selections.items()},
                         {'b2b': 3, 'b2c': 2, 'empty': 0})
        self.assertTrue(any(not card.get('item_id') for card in selections['b2b']['cards']))
        rejected = {item['reason_code'] for item in selections['b2b']['rejected']}
        self.assertTrue({'unavailable', 'wrong_organization_type'}.issubset(rejected))
