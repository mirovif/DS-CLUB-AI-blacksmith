"""Local storefront API for synthetic accounts."""

import json
from collections import OrderedDict, deque
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from threading import RLock
from time import perf_counter
from urllib.parse import urlsplit

from .agent import ToolAgent
from .database import DatabaseUnavailable
from .explanations import explain
from .recommendation import recommend


STATIC = Path(__file__).resolve().parent / 'static'
ASSETS = {
    '/': ('index.html', 'text/html; charset=utf-8'),
    '/static/app.css': ('app.css', 'text/css; charset=utf-8'),
    '/static/api.js': ('api.js', 'text/javascript; charset=utf-8'),
    '/static/assets/assistant.jpg': ('assets/assistant.jpg', 'image/jpeg'),
    '/static/app.js': ('app.js', 'text/javascript; charset=utf-8'),
}
COOKIE = 'softline_demo'


def timestamp():
    return datetime.now(UTC).isoformat(timespec='seconds')


@dataclass
class Decision:
    id: str
    cards: list
    impressions: set = field(default_factory=set)


@dataclass
class Session:
    profile_id: str
    decision: Decision | None = None
    overrides: dict = field(default_factory=dict)
    source_down: bool = False


class DemoService:
    def __init__(self, fixture, *, model=None, tariff=None, journal=None, store=None, catalog=None):
        self.fixture = deepcopy(fixture)
        self.profiles = {profile['id']: profile for profile in self.fixture['profiles']}
        self.offers = {offer['offer_id']: offer for offer in self.fixture['offers']}
        self.evidence = {link['source_url']: link for link in self.fixture['relations']
                         if link['source_url'].startswith('/evidence/')}
        self.sessions = OrderedDict()
        self.events = deque(maxlen=2000)
        self.model = model
        self.tariff = tariff
        self.journal = Path(journal) if journal else None
        self.store = store
        self.catalog = catalog
        self.lock = RLock()

    def record(self, event, decision_id, **details):
        self.record_events(event, decision_id, [details])

    def record_events(self, event, decision_id, details):
        if not details:
            return
        at = timestamp()
        if self.store:
            self.store.record([(at, event, decision_id, detail) for detail in details])
        rows = [{'event': event, 'decision_id': decision_id, 'at': at, **detail} for detail in details]
        if self.journal:
            with self.journal.open('a', encoding='utf-8') as stream:
                stream.writelines(json.dumps(row, ensure_ascii=False) + '\n' for row in rows)
        self.events.extend(rows)

    def list_profiles(self):
        if self.store:
            return self.store.list_profiles()
        return [{key: item[key] for key in ('id', 'name', 'group')} for item in self.profiles.values()]

    def profile(self, profile_id):
        return self.store.profile(profile_id) if self.store else self.profiles[profile_id]

    def ping(self):
        if self.store:
            self.store.ping()

    def open_session(self, profile_id):
        self.profile(profile_id)
        with self.lock:
            session_id = token_urlsafe(24)
            self.sessions[session_id] = Session(profile_id)
            if len(self.sessions) > 256:
                self.sessions.popitem(last=False)
            return session_id

    def selection(self, session, profile):
        if session.source_down:
            return {'cards': [], 'rejected': [], 'graph': {'nodes': [], 'edges': []}}
        if self.catalog:
            return self.catalog.select(profile, session.overrides)
        offers = self.offers | session.overrides
        return recommend(profile, offers.values(), self.fixture['relations'])

    def recommendations(self, session_id):
        with self.lock:
            session = self.sessions[session_id]
            profile = self.profile(session.profile_id)
            selection = self.selection(session, profile)
            cards = [dict(card, offer_ref=token_urlsafe(18)) for card in selection['cards']]
            decision = Decision(token_urlsafe(18), cards)
            self.record('recommendation_decision', decision.id, profile_id=session.profile_id,
                        mode='B1', offers=[card['offer_id'] for card in cards],
                        rejected=[{key: item[key] for key in ('offer_id', 'item_id', 'reason_code') if key in item}
                                  for item in selection['rejected']], source_down=session.source_down)
            session.decision = decision
            return {'profile': profile, 'decision_id': decision.id, 'mode': 'B1',
                    **selection, 'cards': cards}

    def impressions(self, session_id, decision_id, offer_refs):
        with self.lock:
            decision = self.sessions[session_id].decision
            if decision is None or decision.id != decision_id:
                return
            shown = set(offer_refs) - decision.impressions
            cards = [card for card in decision.cards if card['offer_ref'] in shown]
            self.record_events('impression', decision.id, [{'offer_id': card['offer_id']} for card in cards])
            decision.impressions.update(card['offer_ref'] for card in cards)

    def change_snapshot(self, session_id, action, *, offer_ref=None):
        with self.lock:
            session = self.sessions[session_id]
            if action == 'reset':
                session.overrides.clear()
                session.source_down = False
            elif action == 'source_down':
                session.source_down = True
            elif action == 'price_change':
                cards = session.decision.cards if session.decision else []
                if offer_ref is None and not cards:
                    return
                selected = cards[0] if offer_ref is None else next(
                    (card for card in cards if card['offer_ref'] == offer_ref), None)
                if selected is None:
                    raise ValueError('Предложение не входит в текущую выдачу.')
                offer_id = selected['offer_id']
                offer = session.overrides.get(offer_id, self.offers[offer_id])
                session.overrides[offer_id] = dict(offer, amount=offer['amount'] + 150,
                                                  version=token_urlsafe(10), checked_at=timestamp())

    def current_cards(self, session, cards):
        try:
            profile = self.profile(session.profile_id)
        except KeyError:
            return [card['offer_ref'] for card in cards]
        live = {card['offer_id']: card for card in self.selection(session, profile)['cards']}
        stale = [card['offer_ref'] for card in cards
                 if card['offer_id'] not in live or live[card['offer_id']]['version'] != card['version']]
        return stale

    def explanation(self, session_id, offer_ref, intent):
        started = perf_counter()
        with self.lock:
            session = self.sessions.get(session_id)
            decision = session.decision if session else None
            displayed = decision.cards if decision else []
            primary = next((item for item in displayed if item['offer_ref'] == offer_ref), None)
            if primary is None:
                response = self.decline('forbidden', [])
                return self.finish_explanation(response, started, None, None, intent)
            cards = [primary]
            if intent == 'compare':
                cards.extend(item for item in displayed if item['offer_ref'] != offer_ref)
            model = self.model
            use_candidate_tools = intent == 'why' and isinstance(model, ToolAgent) and self.catalog is not None
            if not use_candidate_tools or session.source_down:
                stale = self.current_cards(session, cards)
                if stale:
                    status = 'unavailable' if session.source_down else 'changed'
                    return self.finish_explanation(self.decline(status, stale), started,
                                                   decision.id, primary['offer_id'], intent)

        def check_offer(index):
            with self.lock:
                if self.sessions.get(session_id) is not session or session.decision is not decision:
                    return 'scope_changed'
                if session.source_down:
                    return 'unavailable'
                return 'changed' if self.current_cards(session, [cards[index]]) else 'ok'

        def lookup(name, index):
            with self.lock:
                if self.sessions.get(session_id) is not session or session.decision is not decision:
                    return {'status': 'scope_changed'}
                if session.source_down:
                    return {'status': 'unavailable'}
                try:
                    profile = self.profile(session.profile_id)
                except KeyError:
                    return {'status': 'changed'}
                return self.catalog.read_offer(profile, session.overrides, cards[index],
                                               evidence=name == 'get_offer_evidence')

        if isinstance(model, ToolAgent):
            model = partial(model, check=check_offer, lookup=lookup if use_candidate_tools else None)
        response = explain(cards, intent, model=model, tariff=self.tariff)
        with self.lock:
            if self.sessions.get(session_id) is not session or session.decision is not decision:
                response = {**response, **self.decline('forbidden', [])}
                if use_candidate_tools:
                    response['tool_trace'] = []
            else:
                stale = self.current_cards(session, cards)
                model_status = response['model_status']
                if stale or (use_candidate_tools and model_status in ('changed', 'unavailable')):
                    status = 'unavailable' if session.source_down or model_status == 'unavailable' else 'changed'
                    response = {**response, **self.decline(status, stale or [primary['offer_ref']])}
            return self.finish_explanation(response, started, decision.id, primary['offer_id'], intent)

    @staticmethod
    def decline(status, refs):
        messages = {
            'changed': 'Условия предложения изменились. Обновите подбор.',
            'unavailable': 'Источник условий недоступен. Обновите подбор позже.',
            'forbidden': 'Предложение недоступно в этой сессии.',
        }
        response = {'status': status, 'text': messages[status], 'checked_at': None,
                    'fallback': False, 'evidence_ids': [], 'template_id': None}
        if refs:
            response.update(remove_offer_ref=refs[0], remove_offer_refs=refs)
        return response

    def finish_explanation(self, response, started, decision_id, offer_id, intent):
        result = {'cost': {'amount': 0, 'currency': self.tariff.currency if self.tariff else 'RUB'},
                  'fallback': False, 'usage': [], 'tool_trace': [], **response}
        result['latency_ms'] = round((perf_counter() - started) * 1000)
        request_id = token_urlsafe(12)
        self.record('explanation', decision_id, request_id=request_id, offer_id=offer_id, intent=intent,
                    status=result['status'], cost=result['cost'], fallback=result['fallback'],
                    provider_cost=result.get('provider_cost'),
                    latency_ms=result['latency_ms'], usage=result['usage'], tool_trace=result['tool_trace'],
                    model=getattr(self.model, 'model', None),
                    model_status=result.get('model_status'),
                    tariff_version=self.tariff.version if self.tariff else None)
        return dict(result, request_id=request_id)


def create_server(service, port=8765, *, host='127.0.0.1'):
    class Handler(BaseHTTPRequestHandler):
        def reply(self, data, status=200, content_type='application/json; charset=utf-8', cookie=None):
            body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            if cookie:
                self.send_header('Set-Cookie', f'{COOKIE}={cookie}; Path=/; HttpOnly; SameSite=Strict')
            self.end_headers()
            self.wfile.write(body)

        def session_id(self):
            cookies = SimpleCookie()
            try:
                cookies.load(self.headers.get('Cookie', ''))
            except CookieError:
                return None
            return cookies[COOKIE].value if COOKIE in cookies else None

        def body(self):
            if self.headers.get_content_type() != 'application/json':
                raise ValueError('Ожидается application/json.')
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 8192:
                raise ValueError('Некорректный размер запроса.')
            value = json.loads(self.rfile.read(length))
            if not isinstance(value, dict):
                raise ValueError('Ожидается JSON-объект.')
            return value

        def do_GET(self):
            try:
                self.dispatch_get(urlsplit(self.path).path)
            except DatabaseUnavailable as error:
                self.reply({'error': str(error)}, status=503)

        def dispatch_get(self, path):
            if path in ASSETS:
                filename, content_type = ASSETS[path]
                try:
                    return self.reply((STATIC / filename).read_bytes(), content_type=content_type)
                except FileNotFoundError:
                    pass
            elif path == '/api/profiles':
                return self.reply({'profiles': service.list_profiles()})
            elif path == '/healthz':
                service.ping()
                return self.reply({'status': 'ok'})
            elif path == '/api/recommendations':
                try:
                    return self.reply(service.recommendations(self.session_id()))
                except KeyError:
                    return self.reply({'error': 'Выберите профиль.'}, status=401)
            elif path in service.evidence:
                link = service.evidence[path]
                return self.reply({'context': 'Синтетическое демо', 'fact': link['fact'],
                                   'relation_type': link['relation_type'], 'checked_at': link['checked_at']})
            self.reply({'error': 'Страница не найдена.'}, status=404)

        def do_POST(self):
            try:
                body = self.body()
                return self.dispatch_post(urlsplit(self.path).path, body, self.session_id())
            except (KeyError, TypeError, ValueError):
                return self.reply({'error': 'Проверьте поля запроса или выберите профиль.'}, status=400)
            except DatabaseUnavailable as error:
                return self.reply({'error': str(error)}, status=503)

        def dispatch_post(self, path, body, session):
            if path == '/api/session':
                new_session = service.open_session(body['profile_id'])
                return self.reply({'status': 'ok'}, cookie=new_session)
            if path == '/api/impressions':
                refs = body['offer_refs']
                if not isinstance(refs, list) or len(refs) > 3 or any(not isinstance(ref, str) for ref in refs):
                    raise ValueError('Некорректные ссылки на карточки.')
                service.impressions(session, body['decision_id'], refs)
                return self.reply({'status': 'ok'})
            if path == '/api/demo/snapshot':
                action = body['action']
                if action not in ('price_change', 'source_down', 'reset'):
                    raise ValueError('Неизвестное действие демо.')
                offer_ref = body.get('offer_ref')
                if offer_ref is not None and (action != 'price_change' or not isinstance(offer_ref, str)):
                    raise ValueError('Некорректная ссылка на карточку.')
                service.change_snapshot(session, action, offer_ref=offer_ref)
                return self.reply({'status': 'ok'})
            if path == '/explanations':
                if not isinstance(body.get('offer_ref'), str) or body.get('intent') not in ('why', 'compare'):
                    raise ValueError('Некорректный запрос на объяснение.')
                result = service.explanation(session, body['offer_ref'], body['intent'])
                return self.reply(result, status=403 if result['status'] == 'forbidden' else 200)
            return self.reply({'error': 'Страница не найдена.'}, status=404)

    return ThreadingHTTPServer((host, port), Handler)
