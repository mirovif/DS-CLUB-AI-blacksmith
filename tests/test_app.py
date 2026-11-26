import copy
import unittest

from softline.app import DemoService
from softline.explanations import ModelResult


DATE = '2026-11-26T09:00:00+00:00'
FIXTURE = {
    'profiles': [
        {'id': 'b2b', 'name': 'Компания', 'group': 'B2B',
         'organization_type': 'legal_entity',
         'purchases': [{'item_id': 'a', 'name': 'Сервис А'}]},
        {'id': 'b2c', 'name': 'Частный клиент', 'group': 'B2C',
         'organization_type': 'individual', 'purchases': []},
    ],
    'offers': [{
        'offer_id': 'b', 'name': 'Сервис Б', 'available': True, 'amount': 100,
        'currency': 'RUB', 'organization_types': ['legal_entity'],
        'checked_at': DATE, 'version': 'v1',
    }],
    'relations': [{
        'anchor_item_id': 'a', 'offer_id': 'b', 'relation_type': 'independent_addon',
        'priority': 1, 'fact': 'Подходит для проверки документов',
        'source_url': 'https://example.org/facts/b', 'checked_at': DATE,
    }],
}


class DemoServiceTests(unittest.TestCase):
    def setUp(self):
        self.service = DemoService(copy.deepcopy(FIXTURE))
        self.session = self.service.open_session('b2b')
        self.payload = self.service.recommendations(self.session)
        self.offer_ref = self.payload['cards'][0]['offer_ref']

    def test_offer_reference_cannot_cross_sessions(self):
        other_session = self.service.open_session('b2c')
        outcome = self.service.explanation(other_session, self.offer_ref, 'why')
        self.assertEqual(outcome['status'], 'forbidden')
        self.assertNotIn('документов', outcome['text'])

    def test_previous_card_is_withdrawn_when_price_changes(self):
        self.service.change_snapshot(self.session, 'price_change')
        outcome = self.service.explanation(self.session, self.offer_ref, 'why')
        self.assertEqual(outcome['status'], 'changed')
        self.assertEqual(outcome['remove_offer_ref'], self.offer_ref)
        self.assertNotEqual(self.service.recommendations(self.session)['cards'][0]['amount'], 100)

    def test_source_outage_cannot_reuse_old_fact(self):
        self.service.change_snapshot(self.session, 'source_down')
        outcome = self.service.explanation(self.session, self.offer_ref, 'why')
        self.assertEqual(outcome['status'], 'unavailable')
        self.assertEqual(outcome['remove_offer_ref'], self.offer_ref)
        self.assertNotIn('документов', outcome['text'])

    def test_changed_during_model_request_withdraws_card(self):
        def model(facts, intent):
            self.service.change_snapshot(self.session, 'price_change')
            return ModelResult({'template_id': intent, 'evidence_ids': [facts[0]['id']]}, [{}])

        self.service.model = model
        outcome = self.service.explanation(self.session, self.offer_ref, 'why')
        self.assertEqual(outcome['status'], 'changed')
        self.assertEqual(outcome['remove_offer_ref'], self.offer_ref)

    def test_impression_and_explanation_join_to_one_decision(self):
        decision = self.payload['decision_id']
        self.service.impressions(self.session, decision, [self.offer_ref, self.offer_ref])
        self.service.impressions(self.session, decision, [self.offer_ref])
        self.service.explanation(self.session, self.offer_ref, 'why')
        events = [event for event in self.service.events if event['decision_id'] == decision]
        self.assertEqual([event['event'] for event in events],
                         ['recommendation_decision', 'impression', 'explanation'])
