"""Measure a TF-IDF ranking bonus on the unchanged inner-v5 candidate pools."""

import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from softline.backtest import _targets
from softline.purchases import PurchaseIndex, load_purchase_data
from softline.ranking import TOP_K, _history_score

from . import CandidateService, Context
from .catalog import CatalogSnapshot, MOSCOW
from .evaluate import pct, table
from .integration_experiment import cohort_split, fit_sources, sales_items
from .ranking_adapter import HISTORY_PARAMETERS, assemble_retrieval_pool, basket_neighbors, rank_admitted
from .sequential_experiment import INITIAL, SECOND

WEAK_WEIGHT = 0.05
MODERATE_WEIGHT = 0.20
WEIGHTS = (0.0, WEAK_WEIGHT, MODERATE_WEIGHT)
COHORTS = ("A / все", "B / B2B")


@dataclass(frozen=True)
class RankFeature:
    item_id: str
    offer_id: str | None
    priority: float
    history: float
    text: float


def ranking_features(context, pool, index) -> list[RankFeature]:
    if HISTORY_PARAMETERS["history_weight"] != 1:
        raise ValueError("This ablation assumes the historical scoring policy")
    history = {row["item_id"]: _history_score(
        index, context.history, row["item_id"],
        HISTORY_PARAMETERS["smoothing"], HISTORY_PARAMETERS["sequence_weight"],
    ) for row in pool}
    scale = max(history.values(), default=0) or 1
    features = []
    for row in pool:
        item = row["item_id"]
        best_cosine = max((signal["score"] for signal in row["text_signals"]), default=0.0)
        text = min(1.0, max(0.0, best_cosine))
        features.append(RankFeature(item, row["offer_id"], row.get("priority", 0), history[item] / scale, text))
    return features


def rank_with_text(features: list[RankFeature], weight: float) -> list[str]:
    ordered = sorted(features, key=lambda row: (
        -(row.history + weight * row.text), -row.priority,
        str(row.offer_id or row.item_id), str(row.item_id or ""),
    ))
    return [row.item_id for row in ordered]


def complete_control_order(context, pool, index) -> list[str]:
    """Page through the team ranker; its frozen history score is independent of pool size."""
    remaining = list(pool)
    ordered = []
    while remaining:
        page = [row["item_id"] for row in rank_admitted(context, remaining, "backtest", index)]
        if not page:
            raise ValueError("A candidate from the admitted pool was skipped by the control ranker")
        ordered.extend(page)
        emitted = set(page)
        remaining = [row for row in remaining if row["item_id"] not in emitted]
    return ordered


@dataclass(frozen=True)
class Request:
    target: set[str]
    known_groups: set[str]
    history: tuple[str, ...]
    order: dict[float, list[str]]
    features: dict[str, RankFeature]


def fit_ranking_sources(sales, cutoff):
    train_sales = [row for row in sales if row["order_week"] <= cutoff]
    index = PurchaseIndex.from_sales(train_sales, cutoff)
    sequence, text = fit_sources(train_sales, cutoff)
    return index, sequence, text


def find_requests(data, snapshot, validation, *, weights=WEIGHTS, fitted=None):
    cutoff, start, end = [date.isoformat() for date in (validation.fit_end, validation.start, validation.end)]
    index, sequence, text = fitted if fitted is not None else fit_ranking_sources(data.sales, cutoff)
    targets = _targets(data.sales, index.history, start, end)
    cohorts = cohort_split(targets, index.history, data.profiles)
    service = CandidateService(())
    as_of = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    requests = {}
    for client in cohorts["A / все"]:
        seen = tuple(sorted(index.history[client]))
        context = Context(seen, client_group=data.profiles[client]["client_group"])
        neighbors = [*basket_neighbors(index, seen), *sequence.neighbors(seen), *text.neighbors(seen)]
        admitted = service.build_candidates(context, neighbors, snapshot, "backtest", as_of=as_of)["candidates"]
        pool = assemble_retrieval_pool(admitted, index.popularity)
        features = ranking_features(context, pool, index)
        control = complete_control_order(context, pool, index)
        orders = {weight: rank_with_text(features, weight) for weight in weights}
        if orders[0.0] != control:
            raise ValueError("The zero-weight wrapper changed the complete control order")
        requests[client] = Request(targets[client], {data.items[key]["product_group"] for key in seen},
                                   seen, orders | {0.0: control}, {row.item_id: row for row in features})
    return requests, cohorts


def group_changes(req, weight):
    before = req.target & set(req.order[0.0][:TOP_K])
    after = req.target & set(req.order[weight][:TOP_K])
    return after, after - before, before - after


def summarize(requests: list[Request], weight: float, product_groups: dict[str, str]):
    hits = new_known = new_group = lost_known = lost_group = 0
    for req in requests:
        after, added, lost = group_changes(req, weight)
        hits += len(after)
        known_added = sum(product_groups[item] in req.known_groups for item in added)
        known_lost = sum(product_groups[item] in req.known_groups for item in lost)
        new_known += known_added
        new_group += len(added) - known_added
        lost_known += known_lost
        lost_group += len(lost) - known_lost
    return hits / (TOP_K * len(requests)), hits, new_known, new_group, lost_known, lost_group


def select_example(requests, product_groups, weights, added):
    for weight in weights:
        for req in requests:
            _, gained, lost = group_changes(req, weight)
            items = gained if added else lost
            if not items:
                continue
            item = sorted(items)[0]
            feature = req.features[item]
            before = req.order[0.0].index(item) + 1
            after = req.order[weight].index(item) + 1
            group = "знакомая" if product_groups[item] in req.known_groups else "новая"
            return ("добавлено" if added else "потеряно", weight, req.history[0], item, group,
                    before, after, f"{feature.history:.4f}", f"{feature.text:.4f}")
    return None


def report(data, snapshot, validation):
    requests, cohorts = find_requests(data, snapshot, validation)
    product_groups = {key: item["product_group"] for key, item in data.items.items()}
    print(f"## Train по {validation.fit_end}, цели {validation.start}–{validation.end}\n")
    print(f"Полный порядок при весе 0 совпал у {len(requests)} из {len(requests)} клиентов.\n")
    rows = []
    scores = {}
    for label in COHORTS:
        cohort = [requests[key] for key in cohorts[label]]
        for weight in WEIGHTS:
            precision, hits, new_known, new_group, lost_known, lost_group = summarize(cohort, weight, product_groups)
            scores[label, weight] = precision
            rows.append((label, len(cohort), f"{weight:g}", pct(precision), hits, new_known + new_group,
                         new_known, new_group, lost_known + lost_group, lost_known, lost_group))
    table(("Когорта", "n", "Вес", "Precision@3", "Попадания",
           "Новые", "Из них знакомые", "Из них новые группы",
           "Потерянные", "Из них знакомые", "Из них новые группы"), rows)
    examples = []
    b2b = [requests[key] for key in cohorts["B / B2B"]]
    for added in (True, False):
        example = select_example(b2b, product_groups, (MODERATE_WEIGHT, WEAK_WEIGHT), added)
        if example:
            examples.append(example)
    if examples:
        print("Примеры из B2B с одним товаром.\n")
        table(("Изменение", "Вес", "Якорь", "Цель", "Группа", "Место контроля", "Место с текстом",
               "История после нормализации", "Косинус TF-IDF"), examples)
    return scores


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    args = parser.parse_args()
    data = load_purchase_data(args.workbook)
    items = sales_items(data)
    if len(items) != 817:
        raise ValueError("Expected 817 v5 item IDs")
    snapshot = CatalogSnapshot(None, items)
    print("# TF-IDF в ранжировании на фиксированном пуле\n")
    print("Один пул 3:1 / K=20 на клиента, те же источники и фильтры. "
          f"Сравниваем контроль и два заранее фиксированных веса {WEAK_WEIGHT:g}, {MODERATE_WEIGHT:g}. "
          "Исторический скор делится на максимум в пуле клиента, а при максимуме 0 остаётся нулевым. "
          "Лучший косинусный TF-IDF по якорям ограничен [0, 1]. Скор = нормированная история + "
          "вес × TF-IDF. Без текстового сигнала добавка равна нулю.\n")
    print("Precision@3 учитывает три слота на клиента. Новые и потерянные считаются по парам "
          "клиент–item_id. Группа знакома, если встречалась в покупках на отсечении.\n")
    folds = [report(data, snapshot, cut) for cut in (INITIAL, SECOND)]
    stable = [weight for weight in WEIGHTS[1:] if all(
        fold[label, weight] > fold[label, 0.0] for fold in folds for label in COHORTS
    )]
    if stable:
        best = max(stable, key=lambda weight: sum(fold[label, weight] for fold in folds for label in COHORTS))
        print(f"Вес {best:g} повышает Precision@3 в обеих когортах на обоих срезах. "
              "Следующий контрольный срез: train по 2026-03-16, цели 2026-03-23–2026-05-11.")
    else:
        print("Текущий порядок остаётся контрольным: ни один вес не повысил Precision@3 "
              "в обеих когортах на обоих срезах.")


if __name__ == "__main__":
    main()
