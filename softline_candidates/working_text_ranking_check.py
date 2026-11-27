"""Reproduce the frozen March result and demo using the configured working adapter."""

import argparse
from datetime import datetime
from pathlib import Path

from softline.backtest import _targets
from softline.explanations import explain
from softline.purchases import load_purchase_data
from softline.ranking import TOP_K, rank_candidates

from . import CandidateService, Context
from .catalog import CatalogSnapshot, FEED_URL, MOSCOW
from .evaluate import pct, table
from .integration_experiment import cohort_split, sales_items
from .march_ranking_holdout import CHECKED_WEIGHT, MARCH, prepare_holdout
from .ranking_adapter import HISTORY_PARAMETERS, basket_neighbors, build_and_rank
from .rules import CATALOG_RULES
from .second_catalog_experiment import demo_context
from .sequential import LIMIT


def check_march(original):
    data, snapshot, (index, sequence, text), _, _ = prepare_holdout(original)
    start, end = MARCH.start.isoformat(), MARCH.end.isoformat()
    targets = _targets(data.sales, index.history, start, end)
    cohorts = cohort_split(targets, index.history, data.profiles)
    service = CandidateService(())
    as_of = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    results = {}
    for client, target in targets.items():
        history = tuple(sorted(index.history[client]))
        context = Context(history, client_group=data.profiles[client]["client_group"])
        neighbors = [*basket_neighbors(index, history), *sequence.neighbors(history), *text.neighbors(history)]
        options = {"as_of": as_of, "purchase_index": index, "limit_retrieval": True}
        control = build_and_rank(service, context, neighbors, snapshot, "backtest", text_weight=0, **options)
        biased = build_and_rank(service, context, neighbors, snapshot, "backtest",
                                text_weight=CHECKED_WEIGHT, **options)
        pool = control["ranker_pool"]
        if len(pool) > LIMIT or pool != biased["ranker_pool"] or control["candidates"] != biased["candidates"]:
            raise ValueError("A weight altered admission or the ordered input pool")
        rank_context = {"purchases": [{"item_id": item} for item in history]}
        if control["cards"] != rank_candidates(rank_context, pool, index, **HISTORY_PARAMETERS):
            raise ValueError("Zero weight did not preserve the previous ranker result")
        before, after = ([row["item_id"] for row in result["cards"]] for result in (control, biased))
        if not set(after) <= {row["item_id"] for row in pool}:
            raise ValueError("Reranking produced a candidate outside the pool")
        results[client] = (len(target & set(before)), len(target & set(after)), before != after,
                           set(before) != set(after))
    rows = []
    for cohort, expected in (("A / все", (79, 86)), ("B / B2B", (41, 43))):
        keys = cohorts[cohort]
        before, after, reordered, replaced = map(sum, zip(*(results[key] for key in keys), strict=True))
        if (before, after) != expected or not reordered:
            raise ValueError(f"Unexpected March reproduction for {cohort}: {before} → {after}")
        slots = TOP_K * len(keys)
        rows.append((cohort, len(keys), f"{before} → {after}", pct(before / slots),
                     pct(after / slots), reordered, replaced))
    print(f"Мартовский контроль: пулы и допуск совпали у всех {len(results)} клиентов. "
          "Нулевой вес вернул прежние карточки.\n")
    table(("Когорта", "Клиентов", "Попадания", "P@3 вес 0", "P@3 вес 0,20",
           "Изменился топ-3", "Изменился набор топ-3"), rows)


def check_demo(original, feed):
    catalog = CatalogSnapshot(feed, sales_items(original), source_url=FEED_URL)
    as_of = datetime.fromisoformat("2026-11-26T20:00:00+03:00")
    service = CandidateService(CATALOG_RULES)
    context = demo_context()
    results = [build_and_rank(service, context, (), catalog, "demo", as_of=as_of, text_weight=weight)
               for weight in (0.0, CHECKED_WEIGHT)]
    if results[0] != results[1]:
        raise ValueError("A historical weight changed the demo path")
    card, = results[1]["cards"]
    if (card["offer_id"], card["item_id"], card["amount_decimal"]) != ("416861", None, "2786.45"):
        raise ValueError("The catalog-only demo offer was lost or changed")
    if not card["available"] or not explain([card], "why")["evidence_ids"]:
        raise ValueError("The demo lost availability or explanation evidence")
    print(f"Демо при обоих весах: offer_id={card['offer_id']}, item_id=null, "
          f"{card['amount_decimal']} {card['currency']}, available=true, объяснение сформировано.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--feed", type=Path, required=True)
    args = parser.parse_args()
    original = load_purchase_data(args.workbook)
    if len(original.items) != 817:
        raise ValueError("Expected v5 with 817 historical IDs")
    check_march(original)
    check_demo(original, args.feed)


if __name__ == "__main__":
    main()
