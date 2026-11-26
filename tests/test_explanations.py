import unittest
from decimal import Decimal
from http.client import IncompleteRead
from unittest.mock import patch

from softline.explanations import ChatCompletions, ModelResult, Tariff, explain, price_usage


CARD = {
    'offer_id': 'b', 'version': 'v1', 'name': 'Модуль Б', 'amount': 1200,
    'currency': 'RUB', 'fact': 'Совместим с редакцией А',
    'checked_at': '2026-11-26T09:00:00+00:00',
}


class ExplanationTests(unittest.TestCase):
    def test_cost_does_not_bill_cached_tokens_twice(self):
        calls = [{'prompt_tokens': 100, 'completion_tokens': 20,
                  'prompt_tokens_details': {'cached_tokens': 40}},
                 {'prompt_tokens': 10, 'completion_tokens': 5,
                  'prompt_tokens_details': {'cached_tokens': 0}}]
        rates = Tariff(Decimal('2'), Decimal('0.5'), Decimal('4'), 'USD', 'test')
        self.assertEqual(price_usage(calls, rates), Decimal('0.00026'))

    def test_unknown_paid_usage_is_not_zero(self):
        rates = Tariff(Decimal('2'), Decimal('0.5'), Decimal('4'), 'USD', 'test')
        self.assertIsNone(price_usage([None], rates))

    def test_missing_cache_count_cannot_be_priced_with_distinct_rates(self):
        usage = {'prompt_tokens': 1000, 'completion_tokens': 10}
        rates = Tariff(Decimal('20'), Decimal('1'), Decimal('100'), 'RUB', 'test')
        self.assertIsNone(price_usage([usage], rates))

    def test_truncated_provider_response_falls_back_to_verified_facts(self):
        model = ChatCompletions('https://example.org', 'test', 'fake-key')
        with patch('softline.explanations.urllib.request.build_opener') as build_opener:
            response = build_opener.return_value.open.return_value.__enter__.return_value
            response.read.side_effect = IncompleteRead(b'{', 500)
            result = explain([CARD], 'why', model=model)
        self.assertTrue(result['fallback'])
        self.assertIn(CARD['fact'], result['text'])
        self.assertIsNone(result['cost']['amount'])

    def test_invented_evidence_uses_approved_template(self):
        def invent(facts, intent):
            return ModelResult({'template_id': 'why', 'evidence_ids': ['forged']}, [{}])

        result = explain([CARD], 'why', model=invent)
        self.assertTrue(result['fallback'])
        self.assertIn(CARD['fact'], result['text'])
        self.assertIsNone(result['cost']['amount'])

    def test_model_timeout_preserves_verified_explanation(self):
        def timeout(facts, intent):
            raise TimeoutError

        result = explain([CARD], 'why', model=timeout)
        self.assertTrue(result['fallback'])
        self.assertIn(CARD['fact'], result['text'])
        self.assertIsNone(result['cost']['amount'])

    def test_valid_model_selection_uses_server_facts(self):
        def select(facts, intent):
            return ModelResult({'template_id': intent,
                                'evidence_ids': [facts[0]['id']]},
                               [{'prompt_tokens': 100, 'completion_tokens': 20,
                                 'prompt_tokens_details': {'cached_tokens': 0}}])

        rates = Tariff(Decimal('2'), Decimal('0.5'), Decimal('4'), 'USD', 'test')
        result = explain([CARD], 'why', model=select, tariff=rates)
        self.assertFalse(result['fallback'])
        self.assertIn('1200 RUB', result['text'])
        self.assertEqual(result['cost'], {'amount': 0.00028, 'currency': 'USD'})

    def test_comparison_template_can_order_by_confirmed_price(self):
        other = dict(CARD, offer_id='c', name='Модуль В', amount=800)

        def select(facts, intent):
            return ModelResult({'template_id': 'compare_by_price',
                                'evidence_ids': [fact['id'] for fact in facts]}, [])

        result = explain([CARD, other], 'compare', model=select)
        self.assertFalse(result['fallback'])
        self.assertTrue(result['text'].startswith('Модуль В · 800 RUB'))

    def test_provider_reported_rounding_is_kept_separate_from_tariff_estimate(self):
        def select(facts, intent):
            return ModelResult({'template_id': intent, 'evidence_ids': [facts[0]['id']]}, [
                {'prompt_tokens': 368, 'completion_tokens': 87, 'cost_rub': 0.01,
                 'prompt_tokens_details': {'cached_tokens': 0}}
            ])

        rates = Tariff(Decimal('17.779'), Decimal('0.356'), Decimal('71.116'), 'RUB', 'test')
        result = explain([CARD], 'why', model=select, tariff=rates)
        self.assertEqual(result['cost'], {'amount': 0.012729764, 'currency': 'RUB'})
        self.assertEqual(result['provider_cost'], {'amount': 0.01, 'currency': 'RUB'})
