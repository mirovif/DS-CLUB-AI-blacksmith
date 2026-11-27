import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from softline.__main__ import model_settings, service
from softline.agent import ToolAgent
from softline.app import DemoService
from softline.explanations import ChatCompletions, Completion
from softline.ollama import OllamaStructuredWhy


FIXTURE = json.loads((Path(__file__).resolve().parents[1] / 'data/demo.json').read_text(encoding='utf-8'))
USAGE = {'prompt_tokens': 30, 'completion_tokens': 5, 'prompt_tokens_details': {'cached_tokens': 0}}


class ModelSettingsTests(unittest.TestCase):
    def test_local_provider_uses_placeholder_instead_of_cloud_key(self):
        with patch.dict(os.environ, {
            'SOFTLINE_LLM_BASE_URL': 'http://127.0.0.1:11434/v1',
            'SOFTLINE_LLM_MODEL': 'local-model',
            'SOFTLINE_LLM_API_KEY': 'cloud-example',
        }, clear=True):
            agent, tariff = model_settings()
        self.assertEqual(agent.model, 'local-model')
        self.assertEqual(agent.transport.key, 'local')
        self.assertIsNone(tariff)

    def test_http_provider_must_be_local_and_local_model_must_be_explicit(self):
        for url, error in (
            ('http://example.org/v1', 'HTTPS'),
            ('http://127.0.0.1:11434/v1', 'SOFTLINE_LLM_MODEL'),
            ('http://name:pass@127.0.0.1:11434/v1', 'без учётных данных'),
        ):
            with self.subTest(url=url), patch.dict(os.environ, {'SOFTLINE_LLM_BASE_URL': url}, clear=True):
                with self.assertRaisesRegex(ValueError, error):
                    model_settings()


class OllamaStructuredTests(unittest.TestCase):
    def test_explicit_mode_selects_local_qwen_without_configuration_or_key(self):
        with patch.dict(os.environ, {}, clear=True):
            agent, tariff = model_settings(ollama=True)
        self.assertIsInstance(agent.transport, OllamaStructuredWhy)
        self.assertEqual(agent.transport.base_url, "http://127.0.0.1:11434/v1")
        self.assertEqual(agent.model, "qwen3:4b")
        self.assertIsNone(tariff)
        with patch.dict(os.environ, {"SOFTLINE_LLM_BASE_URL": "https://example.org/v1"}, clear=True):
            with self.assertRaisesRegex(ValueError, "локальный HTTP"):
                model_settings(ollama=True)

    def test_compose_cpu_timeout_requires_explicit_ollama_mode(self):
        with patch.dict(os.environ, {
            'SOFTLINE_LLM_TIMEOUT': '150',
            'SOFTLINE_LLM_BASE_URL': 'http://127.0.0.1:11434/v1',
            'SOFTLINE_LLM_MODEL': 'qwen3:4b',
        }, clear=True):
            agent, _ = model_settings(ollama=True)
            self.assertEqual(agent.transport.timeout, 150)
            with self.assertRaisesRegex(ValueError, '60 секунд'):
                model_settings()

    def test_structured_choices_use_candidate_tools_and_bind_final_evidence(self):
        def answer(messages, *, timeout, options):
            schema = options["response_format"]["json_schema"]["schema"]["properties"]
            if "tool" in schema:
                tool, = schema["tool"]["enum"]
                proposal = {"tool": tool, "offer_key": "selected"}
            else:
                evidence, = schema["evidence_ids"]["items"]["enum"]
                self.assertIn(evidence, messages[1]["content"])
                proposal = {"template_id": "why_compact", "evidence_ids": [evidence]}
            return Completion({"content": json.dumps(proposal)}, USAGE)

        with patch.dict(os.environ, {}, clear=True):
            demo = service(True, ollama=True)
        session = demo.open_session("b2b")
        card = next(row for row in demo.recommendations(session)["cards"] if row["item_id"] is None)
        with patch.object(ChatCompletions, "complete", side_effect=answer) as provider:
            outcome = demo.explanation(session, card["offer_ref"], "why")

        self.assertEqual(provider.call_count, 3)
        self.assertFalse(outcome["fallback"])
        self.assertEqual(outcome["model_status"], "ok")
        self.assertEqual([(row["name"], row["status"], row["offer_id"]) for row in outcome["tool_trace"]], [
            ("check_offer", "ok", card["offer_id"]), ("get_offer_evidence", "ok", card["offer_id"]),
        ])
        self.assertIn(card["fact"], outcome["text"])

    def test_comparison_keeps_native_tool_protocol(self):
        transport = OllamaStructuredWhy("http://127.0.0.1:11434/v1", "qwen3:4b", "local")
        messages = [{"role": "system", "content": "compare"},
                    {"role": "user", "content": '{"intent":"compare","offer_key":"selected"}'}]
        with patch.object(ChatCompletions, "complete", return_value=Completion(None, None)) as native:
            transport.complete(messages, tools=[{"function": "get_alternatives"}], timeout=2)
        native.assert_called_once_with(messages, tools=[{"function": "get_alternatives"}], timeout=2)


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
