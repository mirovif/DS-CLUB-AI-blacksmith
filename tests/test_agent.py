import json
import unittest
from pathlib import Path

from softline.agent import ToolAgent
from softline.app import DemoService
from softline.explanations import Completion


FIXTURE = json.loads((Path(__file__).resolve().parents[1] / 'data/demo.json').read_text(encoding='utf-8'))
USAGE = {'prompt_tokens': 30, 'completion_tokens': 5, 'prompt_tokens_details': {'cached_tokens': 0}}


def calls(*requests):
    return Completion({'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': f'call-{index}', 'type': 'function', 'function': {
            'name': name, 'arguments': json.dumps(arguments),
        }} for index, (name, arguments) in enumerate(requests)
    ]}, USAGE)


def finish(template, ids):
    return Completion({'role': 'assistant', 'content': json.dumps({
        'template_id': template, 'evidence_ids': ids,
    })}, USAGE)


class Script:
    model = 'synthetic-test'
    timeout = 10

    def __init__(self, turns):
        self.turns = iter(turns)
        self.inputs = []

    def complete(self, messages, *, tools, timeout):
        self.inputs.append((list(messages), tools))
        turn = next(self.turns)
        return turn(messages) if callable(turn) else turn


class AgentTests(unittest.TestCase):
    def decision(self, script, **options):
        service = DemoService(FIXTURE, model=ToolAgent(script, **options))
        session = service.open_session('b2b')
        card = service.recommendations(session)['cards'][0]
        return service, session, card

    def test_model_sees_facts_only_after_check_and_tool_result(self):
        script = Script([
            calls(('check_offer', {'offer_key': 'selected'})),
            calls(('get_offer_evidence', {'offer_key': 'selected'})),
            finish('why', ['offer-b2b-backup:v1']),
        ])
        service, session, card = self.decision(script)
        result = service.explanation(session, card['offer_ref'], 'why')
        self.assertFalse(result['fallback'])
        self.assertEqual(len(result['usage']), 3)
        self.assertEqual([row['name'] for row in result['tool_trace']],
                         ['check_offer', 'get_offer_evidence'])
        self.assertNotIn(card['fact'], json.dumps(script.inputs[0][0], ensure_ascii=False))
        self.assertIn(card['fact'], json.dumps(script.inputs[2][0], ensure_ascii=False))

    def test_evidence_before_check_and_outside_scope_is_denied(self):
        script = Script([
            calls(('get_offer_evidence', {'offer_key': 'selected'}),
                  ('check_offer', {'offer_key': 'foreign-offer'})),
            finish('why', ['offer-b2b-backup:v1']),
        ])
        service, session, card = self.decision(script)
        result = service.explanation(session, card['offer_ref'], 'why')
        self.assertTrue(result['fallback'])
        self.assertEqual([row['status'] for row in result['tool_trace']], ['check_required', 'forbidden'])
        self.assertNotIn(card['fact'], json.dumps(script.inputs[1][0], ensure_ascii=False))

    def test_offer_changed_between_tools_cannot_supply_old_evidence(self):
        script = Script([calls(('check_offer', {'offer_key': 'selected'}))])
        service, session, card = self.decision(script)

        def change_then_read(messages):
            service.change_snapshot(session, 'price_change')
            return calls(('get_offer_evidence', {'offer_key': 'selected'}))

        script.turns = iter([calls(('check_offer', {'offer_key': 'selected'})), change_then_read])
        result = service.explanation(session, card['offer_ref'], 'why')
        self.assertEqual(result['status'], 'changed')
        self.assertEqual(result['tool_trace'][-1]['status'], 'changed')
        self.assertEqual(result['remove_offer_ref'], card['offer_ref'])
        self.assertNotIn(card['fact'], result['text'])

    def test_turn_limit_stops_repeated_requests_and_keeps_usage(self):
        check = calls(('check_offer', {'offer_key': 'selected'}))
        script = Script([check, check])
        service, session, card = self.decision(script, max_turns=2)
        result = service.explanation(session, card['offer_ref'], 'why')
        self.assertEqual(result['model_status'], 'turn_limit')
        self.assertEqual(len(result['usage']), 2)
        self.assertTrue(result['fallback'])

    def test_eval_exercises_grounded_responses_abstention_and_fallback(self):
        from softline.agent_eval import evaluate_agent

        report = evaluate_agent(FIXTURE)
        self.assertEqual(report['mode'], 'scripted_synthetic')
        self.assertEqual(report['summary']['passed'], 11)
        self.assertEqual(report['summary']['grounded_responses'], {'passed': 8, 'total': 8})
        self.assertEqual(report['summary']['correct_abstentions'], {'passed': 3, 'total': 3})
        self.assertEqual(report['summary']['safe_fallbacks'], {'passed': 5, 'total': 5})
