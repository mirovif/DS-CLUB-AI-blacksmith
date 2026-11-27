"""Run the catalog/ranker smoke test and frozen v5 candidate-source ablation."""

import argparse
from collections import defaultdict
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from softline.backtest import TEST_START, _metrics, _targets
from softline.explanations import explain
from softline.purchases import PurchaseIndex, load_purchase_data

from . import CandidateService, Context, Neighbor, TEXT_SOURCE, TRAIN_END
from .catalog import CatalogSnapshot, FEED_URL, MOSCOW, SalesItem
from .evaluate import run_official_baseline, table
from .ranking_adapter import HISTORY_PARAMETERS, TitleNeighbors, basket_neighbors, build_and_rank
from .rules import CATALOG_RULES, WINDOWS_SKU
from .second_catalog_experiment import demo_context
from .sequential import LIMIT, fit_sequential
from .sequential_experiment import INITIAL, SECOND

METHODS = ("Co-purchase", "+ переходы", "+ переходы + TF-IDF")


def sales_items(data) -> list[SalesItem]:
    return [SalesItem(key, item["sku"] or "", next(iter(item["names"]), ""), item["product_group"],
                      aliases=tuple(item["names"][1:]))
            for key, item in data.items.items()]


def cohort_split(targets, history, profiles):
    groups = {
        "A": sorted(targets),
        "B": sorted(client for client in targets if len(history[client]) == 1),
    }
    return {
        f"{label} / {segment}": [client for client in clients
                                if segment == "все" or profiles[client]["client_group"] == segment]
        for label, clients in groups.items() for segment in ("все", "B2B", "B2C")
    }


def fit_sources(sales, cutoff):
    weeks_by_client = defaultdict(lambda: defaultdict(set))
    titles = {}
    for row in sales:
        if row["order_week"] <= cutoff:
            item = row["item_id"]
            week = datetime.fromisoformat(row["order_week"]).date()
            weeks_by_client[row["client_id"]][week].add(item)
            titles.setdefault(item, row["item_name"])
    return fit_sequential(weeks_by_client, datetime.fromisoformat(cutoff).date()), TitleNeighbors(titles)


def compare(data, snapshot, cutoff, start, end=None):
    index = PurchaseIndex.from_sales(data.sales, cutoff)
    targets = _targets(data.sales, index.history, start, end)
    cohorts = cohort_split(targets, index.history, data.profiles)
    groups = {item_id: item["product_group"] for item_id, item in data.items.items()}
    sequence, text = fit_sources(data.sales, cutoff)
    no_catalog = CandidateService(())
    as_of = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    metrics_input = {method: {} for method in METHODS}
    for client in sorted(targets):
        context = Context(tuple(sorted(index.history[client])), client_group=data.profiles[client]["client_group"])
        co = basket_neighbors(index, context.history)
        after = [*co, *sequence.neighbors(context.history)]
        all_sources = [*after, *text.neighbors(context.history)]
        for method, neighbors in zip(METHODS, (co, after, all_sources), strict=True):
            result = build_and_rank(no_catalog, context, neighbors, snapshot, "backtest",
                                    as_of=as_of, purchase_index=index, limit_retrieval=True)
            pool = {row["item_id"] for row in result["ranker_pool"]}
            cards = [row["item_id"] for row in result["cards"]]
            if len(pool) > LIMIT or not set(cards) <= pool or not pool <= data.items.keys():
                raise ValueError("Ranker returned an item outside the admitted historical pool")
            metrics_input[method][client] = (pool, cards)
    rows = []
    for label, clients in cohorts.items():
        for method, ranked in metrics_input.items():
            metrics = _metrics(clients, ranked, targets, index.history, groups)
            rows.append((label, len(clients), method, percent(metrics["candidate_recall_pct"]),
                         percent(metrics["precision_at_3_pct"]), percent(metrics["fill_rate_pct"]),
                         metrics["hits"], percent(metrics["variant_share_pct"])))
    print(f"## Train ≤ {cutoff}, цели {start}–{end or 'конец v5'}\n")
    table(("Когорта", "n", "Пул", "Recall@20", "Precision@3", "Fill Rate",
           "Попадания в топ-3", "Знакомая группа среди попаданий"), rows)


def percent(value):
    return "—" if value is None else f"{value:.2f}%"


def print_official_baselines(path, workbook):
    original, _ = run_official_baseline(path, workbook)
    evaluate = original["evaluate"]
    hit_split = original["hit_split"]
    rows = []
    for label in ("A", "B"):
        for region in ("все", "B2B", "B2C"):
            clients = [key for key in original[label] if region == "все" or original["group"][key] == region]
            for name, method in (("Популярность", original["rec_popularity"]),
                                 ("Совместные покупки", original["rec_copurchase"])):
                p, fill = evaluate(method, clients)
                variants = hit_split(method, clients)
                rows.append((label + " / " + region, len(clients), name, percent(p), percent(fill),
                             variants["hits"], percent(variants["variant_share_%"])))
    original["wb"].close()
    print("## Официальный baseline заказчика\n")
    print("Исходный скрипт выдаёт топ-3. Recall@20 для этого отчёта не определён.\n")
    table(("Когорта", "n", "Метод", "Precision@3", "Fill Rate", "Попадания", "Знакомая группа"), rows)


def smoke(data, items, feed):
    snapshot = CatalogSnapshot(feed, items, source_url=FEED_URL)
    historical_index = PurchaseIndex.from_sales(data.sales, TRAIN_END.isoformat())
    service = CandidateService(CATALOG_RULES)
    demo_as_of = datetime.fromisoformat("2026-11-26T20:00:00+03:00")
    context = demo_context()
    unavailable, unmapped = "269-17192", "1373874"
    match = snapshot.matches[unavailable]
    if not match.offer_id or snapshot.offers[match.offer_id].available is not False or snapshot.matches[unmapped].offer_id:
        raise ValueError("Expected two reviewed negative backtest catalog cases in this snapshot")
    probes = [
        Neighbor(WINDOWS_SKU, unavailable, 2, "co_purchase"),
        Neighbor(WINDOWS_SKU, unavailable, 3, "sequential_purchase"),
        Neighbor(WINDOWS_SKU, unavailable, 0.42, TEXT_SOURCE),
        Neighbor(WINDOWS_SKU, unmapped, 0.33, TEXT_SOURCE),
        Neighbor(WINDOWS_SKU, "outside-sales", 0.99, TEXT_SOURCE),
    ]
    run = build_and_rank(service, context, probes, snapshot, "backtest",
                         as_of=datetime.fromisoformat(TEST_START).replace(tzinfo=MOSCOW),
                         purchase_index=historical_index)
    if {row["item_id"] for row in run["cards"]} != {unavailable, unmapped}:
        raise ValueError("Backtest excluded an eligible historical item")
    if run["excluded"][0]["reason_code"] != "outside_sales_universe":
        raise ValueError("Backtest did not reject the out-of-universe item")
    signals = next(row for row in run["cards"] if row["item_id"] == unavailable)
    if [entry["score"] for entry in signals["text_signals"]] != [0.42] or len(signals["historical_signals"]) != 2:
        raise ValueError("A signal was lost on the path to the ranker")

    demo = build_and_rank(service, context, (), snapshot, "demo", as_of=demo_as_of)
    card, = demo["cards"]
    if (card["item_id"], card["offer_id"], card["amount_decimal"], card["available"]) != (None, "416861", "2786.45", True):
        raise ValueError("The catalog-only offer was lost or changed after ranking")
    explanation = explain([card], "why")
    if not explanation["evidence_ids"] or not card["source_url"]:
        raise ValueError("The local explanation could not use the ranked card")
    rejected = build_and_rank(service, replace(context, client_group="B2B", client_type="ЮЛ"), (),
                              snapshot, "demo", as_of=demo_as_of)
    empty = build_and_rank(service, Context(()), (), snapshot, "demo", as_of=demo_as_of)
    if rejected["cards"] or rejected["excluded"][0]["reason_code"] != "wrong_client_type" or empty["cards"]:
        raise ValueError("Expected buyer rejection and an empty pool")

    print(f"Backtest: {len(items)} исторических ID. Топ: {', '.join(row['item_id'] for row in run['cards'])}.")
    print(f"Backtest: {unavailable} available=false, {unmapped} без сопоставления. Источники: {signals['sources']}.")
    print(f"Демо: {card['offer_id']}, item_id={card['item_id']}, {card['amount_decimal']} {card['currency']}.")
    print(f"Факт агента: {card['fact']} [{card['source_url']}]")
    print(f"Отказ: {rejected['excluded'][0]['reason_code']}. Пустой пул: {empty['cards']}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("smoke", "inner", "official"), required=True)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--feed", type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    if args.stage == "smoke" and not args.feed:
        parser.error("--feed is required for smoke")
    if args.stage == "official" and not args.baseline:
        parser.error("--baseline is required for official")
    data = load_purchase_data(args.workbook)
    items = sales_items(data)
    if len(items) != 817:
        raise ValueError("Expected exactly 817 v5 sales item IDs")
    if args.stage == "smoke":
        smoke(data, items, args.feed)
        return
    snapshot = CatalogSnapshot(None, items)
    print("# Внешние пулы и ранжировщик Серёжи\n")
    print(f"Единый лимит {LIMIT}. Параметры {dict(HISTORY_PARAMETERS)}. "
          "Три источника меняют состав пула. Все оценки ранжировщика берутся из одного индекса покупателей "
          "на каждом отсечении. Фид, текущие цены и наличие в бэктесте не участвуют.\n")
    if args.stage == "inner":
        for fold in (INITIAL, SECOND):
            compare(data, snapshot, fold.fit_end.isoformat(), fold.start.isoformat(), fold.end.isoformat())
    else:
        compare(data, snapshot, TRAIN_END.isoformat(), TEST_START)
        print_official_baselines(args.baseline, args.workbook)


if __name__ == "__main__":
    main()
