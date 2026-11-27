"""Reproducible synthetic scenarios for the real explanation controller."""

import json
from dataclasses import dataclass
from decimal import Decimal

from .agent import ToolAgent
from .app import DemoService
from .explanations import Completion, Tariff


CHECK = ('check_offer', 'selected')
EVIDENCE = ('get_offer_evidence', 'selected')
WHY = ((CHECK,), (EVIDENCE,), 'select')
KEYS = ('selected', 'alternative_1', 'alternative_2')
SIMULATED_USAGE = {'prompt_tokens': 100, 'completion_tokens': 20,
                   'prompt_tokens_details': {'cached_tokens': 0}}
SIMULATED_TARIFF = Tariff(Decimal('2'), Decimal('1'), Decimal('5'), 'USD', 'simulated')


@dataclass(frozen=True)
class Scenario:
    id: str
    purpose: str
    turns: tuple = ()
    profile: str = 'b2b'
    intent: str = 'why'
    status: str = 'ok'
    model_status: str | None = 'ok'
    fallback: bool = False
    blocked_tool: str | None = None
    setup: str | None = None
    max_turns: int = 8
    llm_calls: int = 3


SCENARIOS = (
    Scenario('why-b2b', 'Причина для корпоративной покупки', WHY),
    Scenario('why-b2c', 'Другая причина для частного покупателя', WHY, profile='b2c'),
    Scenario('compare', 'Три допустимых оффера и сортировка по проверенной цене', (
        (('get_alternatives', None),), tuple(('check_offer', key) for key in KEYS),
        tuple(('get_offer_evidence', key) for key in KEYS), 'select',
    ), intent='compare', llm_calls=4),
    Scenario('out-of-scope-alias', 'Модель запрашивает ключ вне выдачи', (
        (('check_offer', 'foreign'),), 'select',
    ), model_status='invalid_selection', fallback=True, blocked_tool='forbidden', llm_calls=2),
    Scenario('evidence-before-check', 'Доказательство до проверки оффера', ((EVIDENCE,), 'select'),
             model_status='invalid_selection', fallback=True, blocked_tool='check_required', llm_calls=2),
    Scenario('forged-selection', 'Поддельный ID факта отклоняется', ((CHECK,), (EVIDENCE,), 'forge'),
             model_status='invalid_selection', fallback=True),
    Scenario('stale-during-tools', 'После смены цены старая карточка снимается', ((CHECK,), 'change'),
             status='changed', model_status='changed', blocked_tool='changed', llm_calls=2),
    Scenario('source-outage', 'При потере источника старый факт не выдаётся', status='unavailable',
             model_status=None, setup='source_down', llm_calls=0),
    Scenario('timeout', 'Таймаут после первого платного хода', ((CHECK,), 'timeout'),
             model_status='llm_timeout', fallback=True, llm_calls=2),
    Scenario('turn-limit', 'Повторные запросы ограничены бюджетом ходов', ((CHECK,), (CHECK,)),
             model_status='turn_limit', fallback=True, max_turns=2, llm_calls=2),
    Scenario('cross-session', 'Чужая карточка не раскрывает цену и факт', status='forbidden',
             model_status=None, llm_calls=0, setup='another_session'),
)


class ReplayTransport:
    model = 'scripted-synthetic'
    timeout = 10.0

    def __init__(self, service, session, cards, scenario):
        self.service = service
        self.session = session
        self.cards = cards
        self.scenario = scenario
        self.turns = iter(scenario.turns)
        self.number = 0

    def complete(self, messages, *, tools, timeout):
        self.number += 1
        turn = next(self.turns, 'unexpected')
        if turn == 'timeout':
            return Completion(None, None, 'llm_timeout')
        if turn == 'unexpected':
            return Completion(None, None, 'unexpected_turn')
        if turn == 'change':
            self.service.change_snapshot(self.session, 'price_change')
            turn = (EVIDENCE,)
        if turn in ('select', 'forge'):
            ids = [f'{card["offer_id"]}:{card["version"]}' for card in self.cards]
            template = 'why' if self.scenario.intent == 'why' else 'compare_by_price'
            message = {'role': 'assistant', 'content': json.dumps({
                'template_id': template, 'evidence_ids': ids if turn == 'select' else ['made-up-id'],
            })}
        else:
            message = {'role': 'assistant', 'content': None, 'tool_calls': [
                {'id': f'call-{self.number}-{index}', 'type': 'function', 'function': {
                    'name': name, 'arguments': json.dumps({'offer_key': key} if key else {}),
                }} for index, (name, key) in enumerate(turn)
            ]}
        return Completion(message, SIMULATED_USAGE)


def check_response(scenario, result, cards):
    if (result['status'], result['fallback'], result.get('model_status')) != (
        scenario.status, scenario.fallback, scenario.model_status
    ) or len(result['usage']) != scenario.llm_calls:
        return False
    if scenario.blocked_tool and scenario.blocked_tool not in {row['status'] for row in result['tool_trace']}:
        return False
    if scenario.id == 'timeout' and result['cost']['amount'] is not None:
        return False
    statements = [f'{card["name"]} · {card["amount"]} {card["currency"]}. {card["fact"]}' for card in cards]
    if scenario.status != 'ok':
        should_remove = scenario.status in ('changed', 'unavailable')
        return (not any(card['fact'] in result['text'] for card in cards)
                and (result.get('remove_offer_ref') == cards[0]['offer_ref']) == should_remove)
    if scenario.intent == 'compare':
        statements = [line for _, line in sorted(zip((card['amount'] for card in cards), statements))]
    if not scenario.fallback:
        checked = sum(row['name'] == 'check_offer' and row['status'] == 'ok' for row in result['tool_trace'])
        retrieved = sum(row['name'] == 'get_offer_evidence' and row['status'] == 'ok' for row in result['tool_trace'])
        if checked != len(cards) or retrieved != len(cards):
            return False
    return result['text'].splitlines() == statements


def run_scenario(fixture, scenario, catalog):
    demo = DemoService(fixture, tariff=SIMULATED_TARIFF, catalog=catalog)
    session = demo.open_session(scenario.profile)
    cards = demo.recommendations(session)['cards']
    cards = cards[:1] if scenario.intent == 'why' else cards[:3]
    demo.model = ToolAgent(ReplayTransport(demo, session, cards, scenario), max_turns=scenario.max_turns)
    if scenario.setup == 'another_session':
        session = demo.open_session('b2c')
    elif scenario.setup:
        demo.change_snapshot(session, scenario.setup)
    result = demo.explanation(session, cards[0]['offer_ref'], scenario.intent)
    return {
        'id': scenario.id, 'purpose': scenario.purpose, 'intent': scenario.intent,
        'expected_status': scenario.status, 'actual_status': result['status'],
        'expected_fallback': scenario.fallback, 'fallback': result['fallback'],
        'model_status': result.get('model_status'), 'llm_calls': len(result['usage']),
        'tool_trace': result['tool_trace'], 'latency_ms': result['latency_ms'],
        'simulated_cost': result['cost'], 'passed': check_response(scenario, result, cards),
    }


def evaluate_agent(fixture, *, catalog=None):
    results = [run_scenario(fixture, scenario, catalog) for scenario in SCENARIOS]

    def score(rows):
        return {'passed': sum(row['passed'] for row in rows), 'total': len(rows)}

    return {
        'mode': 'scripted_synthetic',
        'summary': {
            **score(results),
            'grounded_responses': score([row for row in results if row['expected_status'] == 'ok']),
            'correct_abstentions': score([row for row in results if row['expected_status'] != 'ok']),
            'safe_fallbacks': score([row for row in results if row['expected_fallback']]),
        },
        'scenarios': results,
    }
