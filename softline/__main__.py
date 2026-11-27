"""Commands for the local demo, public catalog, and v5 evaluation."""

import argparse
import json
import os
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .database import DatabaseUnavailable


DATA = Path(__file__).resolve().parents[1] / 'data'
FEED_URL = 'https://store.softline.ru/feeds/Mindbox.yml.gz'
POLZA_URL = 'https://polza.ai/api/v1'
POLZA_MODEL = 'deepseek/deepseek-v4.1-flash-1017'


def model_settings():
    from .agent import ToolAgent
    from .explanations import ChatCompletions, Tariff

    base_url = os.environ.get('SOFTLINE_LLM_BASE_URL', POLZA_URL).rstrip('/')
    endpoint = urlsplit(base_url)
    local = endpoint.scheme == 'http' and endpoint.hostname in {'127.0.0.1', '::1'}
    if ((endpoint.scheme != 'https' and not local) or not endpoint.hostname
            or endpoint.username is not None or endpoint.password is not None or endpoint.query or endpoint.fragment):
        raise ValueError('Укажите HTTPS-адрес API или HTTP-адрес на 127.0.0.1 или ::1 без учётных данных.')
    model_id = os.environ.get('SOFTLINE_LLM_MODEL') or (None if local else POLZA_MODEL)
    if not model_id:
        raise ValueError('Для локальной модели задайте SOFTLINE_LLM_MODEL.')
    key = os.environ.get('SOFTLINE_LLM_API_KEY')
    if local:
        key = 'local'
    elif not key and base_url == POLZA_URL:
        key = os.environ.get('POLZA_API_KEY')
    if not key:
        raise ValueError('Для живой модели задайте ключ в SOFTLINE_LLM_API_KEY или POLZA_API_KEY.')

    tariff = None
    configured = os.environ.get('SOFTLINE_LLM_TARIFF')
    if configured:
        values = json.loads(configured, parse_float=Decimal)
        rates = [Decimal(values[name]) for name in ('input', 'cached', 'output')]
        if not all(rate.is_finite() and rate >= 0 for rate in rates):
            raise ValueError('Тариф должен содержать конечные неотрицательные ставки.')
        tariff = Tariff(*rates, values['currency'], values['version'])
    elif base_url == POLZA_URL and model_id == POLZA_MODEL:
        tariff = Tariff(Decimal('17.779'), Decimal('0.356'), Decimal('71.116'),
                        'RUB', 'polza-public-2026-11-26')
    timeout = float(os.environ.get('SOFTLINE_LLM_TIMEOUT', '15'))
    if not 0 < timeout <= 60:
        raise ValueError('SOFTLINE_LLM_TIMEOUT должен быть больше нуля и не выше 60 секунд.')
    return ToolAgent(ChatCompletions(base_url, model_id, key, timeout)), tariff


def load_demo_catalog(fixture):
    from .demo_catalog import DemoCatalog

    training = json.loads((DATA / 'demo_training_sales.json').read_text(encoding='utf-8'))
    return DemoCatalog(fixture, training=training)


def service(live, journal=None):
    from .app import DemoService
    from .database import PostgresStore

    fixture = json.loads((DATA / 'demo.json').read_text(encoding='utf-8'))
    model, tariff = model_settings() if live else (None, None)
    dsn = os.environ.get('DATABASE_URL')
    store = PostgresStore(dsn) if dsn else None
    if store:
        store.initialize(fixture['profiles'])
        journal = None
    if journal:
        journal.parent.mkdir(parents=True, exist_ok=True)
    return DemoService(fixture, model=model, tariff=tariff, journal=journal,
                       store=store, catalog=load_demo_catalog(fixture))


def emit(value, output):
    document = json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(document, encoding='utf-8')
        print(output.resolve())
    else:
        print(document, end='')


def serve(args):
    from .app import create_server

    with create_server(service(args.live, args.journal), args.port, host=args.host) as http:
        print(f'Витрина Softline · http://127.0.0.1:{http.server_port}', flush=True)
        http.serve_forever()


def probe(args):
    demo = service(True)
    session = demo.open_session('b2b')
    decision = demo.recommendations(session)
    outcome = demo.explanation(session, decision['cards'][0]['offer_ref'], args.intent)
    event = demo.events[-1]
    emit({**outcome, 'model': event['model'], 'tariff_version': event['tariff_version']}, args.output)
    return 1 if outcome['fallback'] else 0


def agent_eval(args):
    from .agent_eval import evaluate_agent

    fixture = json.loads((DATA / 'demo.json').read_text(encoding='utf-8'))
    report = evaluate_agent(fixture, catalog=load_demo_catalog(fixture))
    emit(report, args.output)
    return 0 if report['summary']['passed'] == report['summary']['total'] else 1


def backtest(args):
    from .backtest import run_backtest

    links = []
    if args.catalog_links:
        data = json.loads(args.catalog_links.read_text(encoding='utf-8'))
        links = data['catalog_links'] if isinstance(data, dict) else data
    emit(run_backtest(args.xlsx, catalog_links=links), args.output)


def catalog(args):
    from .catalog import snapshot_feed

    emit(snapshot_feed(args.url, args.output, timeout=args.timeout), None)


def catalog_audit(args):
    from .catalog_audit import audit_catalog

    emit(audit_catalog(args.xlsx, args.snapshot, args.manifest), args.output)


def main():
    parser = argparse.ArgumentParser(description='Локальный прототип рекомендаций Softline')
    commands = parser.add_subparsers(dest='command', required=True)

    web = commands.add_parser('serve', help='запустить синтетическую витрину')
    web.add_argument('--host', default='127.0.0.1')
    web.add_argument('--port', type=int, default=8765)
    web.add_argument('--live', action='store_true', help='вызвать LLM только по нажатию на объяснение')
    web.add_argument('--journal', type=Path, default=Path('var/demo-events.jsonl'))
    web.set_defaults(handler=serve)

    live = commands.add_parser('probe', help='один живой запрос на синтетике')
    live.add_argument('--intent', choices=('why', 'compare'), default='why')
    live.add_argument('--output', type=Path)
    live.set_defaults(handler=probe)

    quality = commands.add_parser('agent-eval', help='проверить агентные сценарии на синтетике')
    quality.add_argument('--output', type=Path)
    quality.set_defaults(handler=agent_eval)

    evaluation = commands.add_parser('backtest', help='воспроизвести протокол Excel v5')
    evaluation.add_argument('--xlsx', type=Path, required=True)
    evaluation.add_argument('--catalog-links', type=Path)
    evaluation.add_argument('--output', type=Path)
    evaluation.set_defaults(handler=backtest)

    feed = commands.add_parser('catalog', help='сохранить снимок публичного фида')
    feed.add_argument('--url', default=FEED_URL)
    feed.add_argument('--output', type=Path, required=True)
    feed.add_argument('--timeout', type=float, default=30)
    feed.set_defaults(handler=catalog)

    audit = commands.add_parser('catalog-audit', help='сверить публичные связи со снимком и Excel')
    audit.add_argument('--xlsx', type=Path, required=True)
    audit.add_argument('--snapshot', type=Path, required=True)
    audit.add_argument('--manifest', type=Path, default=DATA / 'public_relations.json')
    audit.add_argument('--output', type=Path)
    audit.set_defaults(handler=catalog_audit)

    args = parser.parse_args()
    try:
        return args.handler(args) or 0
    except (OSError, TypeError, ValueError, KeyError, InvalidOperation, ParseError, BadZipFile, EOFError,
            DatabaseUnavailable) as error:
        print(f'Ошибка · {error}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == '__main__':
    sys.exit(main())
