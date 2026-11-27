"""Grounded explanation rendering and per-request model accounting."""

import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal
from http.client import HTTPException
from time import perf_counter
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Tariff:
    input: Decimal
    cached: Decimal
    output: Decimal
    currency: str
    version: str


@dataclass(frozen=True)
class ModelResult:
    selection: dict | None
    usage: list[dict | None]
    status: str = 'ok'
    tool_trace: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Completion:
    message: dict | None
    usage: dict | None
    status: str = 'ok'


def allowed_templates(intent, facts):
    if intent == 'why':
        return ['why', 'why_compact']
    if len(facts) > 1 and len({(fact['currency'], fact.get('amount_unit')) for fact in facts}) == 1:
        return ['compare', 'compare_by_price']
    return ['compare']


def token_counts(usage, *, cache_rate_differs):
    if not isinstance(usage, dict):
        return None
    prompt = usage.get('prompt_tokens')
    output = usage.get('completion_tokens')
    details = usage.get('prompt_tokens_details') or {}
    if not isinstance(details, dict):
        return None
    cached = details.get('cached_tokens', usage.get('prompt_cache_hit_tokens'))
    if cached is None and not cache_rate_differs:
        cached = 0
    if any(type(value) is not int or value < 0 for value in (prompt, cached, output)):
        return None
    if cached > prompt:
        return None
    return prompt - cached, cached, output


def price_usage(calls, tariff):
    if not calls:
        return Decimal('0')
    if tariff is None:
        return None
    total = Decimal('0')
    for usage in calls:
        counts = token_counts(usage, cache_rate_differs=tariff.input != tariff.cached)
        if counts is None:
            return None
        prompt, cached, output = counts
        total += prompt * tariff.input + cached * tariff.cached + output * tariff.output
    return total / 1_000_000


def reported_cost(calls):
    if not calls:
        return None
    total = Decimal('0')
    for usage in calls:
        amount = usage.get('cost_rub') if isinstance(usage, dict) else None
        if type(amount) not in (int, float):
            return None
        value = Decimal(str(amount))
        if not value.is_finite() or value < 0:
            return None
        total += value
    return {'amount': float(total), 'currency': 'RUB'}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class ChatCompletions:
    base_url: str
    model: str
    key: str = field(repr=False)
    timeout: float = 15.0

    def complete(self, messages, *, tools=None, timeout=None, options=None):
        if options is None:
            options = {'tools': tools, 'tool_choice': 'auto'} if tools else {
                'response_format': {'type': 'json_object'},
            }
        request = urllib.request.Request(
            f'{self.base_url.rstrip("/")}/chat/completions',
            data=json.dumps({
                'model': self.model,
                'messages': messages,
                'max_tokens': 768,
                **options,
            }, ensure_ascii=False).encode(),
            headers={'Authorization': f'Bearer {self.key}', 'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            handlers = [NoRedirect()]
            if urlsplit(self.base_url).hostname in {'127.0.0.1', '::1'}:
                handlers.append(urllib.request.ProxyHandler({}))
            opener = urllib.request.build_opener(*handlers)
            with opener.open(request, timeout=self.timeout if timeout is None else timeout) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as error:
            return Completion(None, None, f'http_{error.code}')
        except TimeoutError:
            return Completion(None, None, 'llm_timeout')
        except (OSError, ValueError, HTTPException):
            return Completion(None, None, 'model_transport_error')
        if not isinstance(payload, dict):
            return Completion(None, None, 'invalid_response')
        usage = payload.get('usage')
        try:
            message = payload['choices'][0]['message']
        except (KeyError, IndexError, TypeError):
            return Completion(None, usage, 'invalid_response')
        return Completion(message, usage) if isinstance(message, dict) else Completion(None, usage, 'invalid_response')

    def __call__(self, facts, intent):
        prompt = {'intent': intent, 'facts': facts, 'templates': allowed_templates(intent, facts)}
        reply = self.complete([
            {'role': 'system', 'content': ('Select an allowed template and return a JSON object with '
                                           'template_id and evidence_ids, all fact IDs in given order.')},
            {'role': 'user', 'content': json.dumps(prompt, ensure_ascii=False)},
        ])
        if reply.status != 'ok':
            return ModelResult(None, [reply.usage], reply.status)
        try:
            selection = json.loads(reply.message['content'])
        except (KeyError, IndexError, TypeError, ValueError):
            return ModelResult(None, [reply.usage], 'invalid_response')
        return ModelResult(selection, [reply.usage])


def card_price(card):
    unit = ' за адрес' if card.get('amount_unit') == 'address' else ''
    return f'{card["amount"]} {card["currency"]}{unit}'


def explain(cards, intent, *, model=None, tariff=None):
    start = perf_counter()
    cards = cards[:1] if intent == 'why' else cards[:3]
    facts = [
        {'id': f'{card["offer_id"]}:{card["version"]}', 'label': card['name'],
         'fact': card['fact'], 'amount': card['amount'], 'currency': card['currency'],
         'checked_at': card['checked_at'], 'source_url': card.get('source_url'),
         **({'amount_unit': card['amount_unit']} if 'amount_unit' in card else {})}
        for card in cards
    ]
    outcome = ModelResult(None, [], 'template_only')
    if model is not None:
        try:
            outcome = model(facts, intent)
        except TimeoutError:
            outcome = ModelResult(None, [None], 'llm_timeout')
        except OSError:
            outcome = ModelResult(None, [None], 'model_transport_error')

    identifiers = [fact['id'] for fact in facts]
    selection = outcome.selection
    valid = (outcome.status == 'ok' and isinstance(selection, dict)
             and selection.get('template_id') in allowed_templates(intent, facts)
             and selection.get('evidence_ids') == identifiers)
    status = 'invalid_selection' if outcome.status == 'ok' and not valid else outcome.status
    cost = price_usage(outcome.usage, tariff)
    template = selection['template_id'] if valid else intent
    if template == 'compare_by_price':
        cards = sorted(cards, key=lambda card: card['amount'])
    statements = [
        f'{card["name"]} · {card_price(card)}. {card["fact"]}'
        for card in cards
    ]
    if template == 'why_compact':
        card = cards[0]
        statements = [card['fact'], f'Текущая цена · {card_price(card)}.']
    return {
        'status': 'ok',
        'text': '\n'.join(statements),
        'checked_at': min(card['checked_at'] for card in cards),
        'fallback': not valid,
        'cost': {'amount': float(cost) if cost is not None else None,
                 'currency': tariff.currency if tariff else 'RUB'},
        'provider_cost': reported_cost(outcome.usage),
        'latency_ms': round((perf_counter() - start) * 1000),
        'model_status': status,
        'template_id': template,
        'usage': outcome.usage,
        'evidence_ids': identifiers,
        'tool_trace': outcome.tool_trace,
    }
