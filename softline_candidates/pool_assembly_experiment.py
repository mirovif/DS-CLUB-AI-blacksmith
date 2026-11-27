"""Compare only retrieval assembly under the frozen ranker on the inner v5 folds."""

import argparse
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import mean

from softline.backtest import _targets
from softline.purchases import PurchaseIndex, load_purchase_data
from softline.ranking import TOP_K

from . import CandidateService, Context
from .catalog import CatalogSnapshot, MOSCOW
from .evaluate import pct, pool_size, table
from .integration_experiment import cohort_split, sales_items
from .ranking_adapter import HISTORY_PARAMETERS, assemble_retrieval_pool, basket_neighbors, rank_admitted, fit_retrieval_sources
from .sequential_experiment import INITIAL, SECOND

POLICIES = (
    ("3:1 / K=20", 3, 20),
    ("3:1 / K=50", 3, 50),
    ("3:1 / полный", 3, None),
    ("1:1 / K=20", 1, 20),
)
MAIN_COHORTS = ("A / все", "B / B2B")


@dataclass(frozen=True)
class Outcome:
    eligible_items: set[str]
    top_hits: set[str]


def summarize(clients, runs, baseline, targets):
    hits = sum(len(runs[client].top_hits) for client in clients)
    candidate_hits = {client: targets[client] & runs[client].eligible_items for client in clients}
    ceiling = sum(min(TOP_K, len(items)) for items in candidate_hits.values())
    recall = mean(len(candidate_hits[client]) / len(targets[client]) for client in clients)
    _, _, mid, p95 = pool_size([runs[client].eligible_items for client in clients])
    added = sum(len(runs[client].top_hits - baseline[client].top_hits) for client in clients)
    lost = sum(len(baseline[client].top_hits - runs[client].top_hits) for client in clients)
    denominator = TOP_K * len(clients)
    return hits / denominator, ceiling / denominator, recall, mid, p95, added, lost


def evaluate(data, snapshot, validation):
    cutoff = validation.fit_end.isoformat()
    start = validation.start.isoformat()
    end = validation.end.isoformat()
    index = PurchaseIndex.from_sales(data.sales, cutoff)
    targets = _targets(data.sales, index.history, start, end)
    cohorts = cohort_split(targets, index.history, data.profiles)
    sequential, text = fit_retrieval_sources(data.sales, cutoff)
    service = CandidateService(())
    as_of = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    results = {label: {} for label, _, _ in POLICIES}
    for client in cohorts["A / все"]:
        context = Context(tuple(sorted(index.history[client])), client_group=data.profiles[client]["client_group"])
        neighbors = [*basket_neighbors(index, context.history), *sequential.neighbors(context.history),
                     *text.neighbors(context.history)]
        admitted = service.build_candidates(context, neighbors, snapshot, "backtest", as_of=as_of)["candidates"]
        for label, history_slots, limit in POLICIES:
            pool = assemble_retrieval_pool(admitted, index.popularity, historical_slots=history_slots, limit=limit)
            candidate_ids = {row["item_id"] for row in pool}
            ranked_ids = {row["item_id"] for row in rank_admitted(context, pool, "backtest", index)}
            if len(pool) != len(candidate_ids) or not ranked_ids <= candidate_ids or len(ranked_ids) > TOP_K:
                raise ValueError("Invalid historical pool or ranking result")
            if limit is None and len(admitted) != len(candidate_ids):
                raise ValueError("The full pool lost an admitted candidate")
            results[label][client] = Outcome(candidate_ids, targets[client] & ranked_ids)
    print(f"## Train по {cutoff}, цели {start}–{end}\n")
    print(f"Корпус TF-IDF — {len(text.titles)} названий. "
          f"Зрелых пар клиент–якорь — {sum(sequential.mature_anchors.values())}.\n")
    baseline = results[POLICIES[0][0]]
    rows = []
    precision = {}
    for cohort in MAIN_COHORTS:
        clients = cohorts[cohort]
        for label, run in results.items():
            measured, ceiling, recall, mid, p95, added, lost = summarize(clients, run, baseline, targets)
            rows.append((cohort, len(clients), label, pct(measured), pct(ceiling), pct(recall),
                         f"{mid:g}", p95, added, lost))
            precision[cohort, label] = measured
    table(("Когорта", "n", "Пул", "Precision@3", "Потолок P@3", "Recall пула",
           "Медиана", "p95", "Новые в топ-3", "Потерянные в топ-3"), rows)
    return precision


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    args = parser.parse_args()
    data = load_purchase_data(args.workbook)
    items = sales_items(data)
    if len(items) != 817:
        raise ValueError("Expected the v5 item universe")
    snapshot = CatalogSnapshot(None, items)
    print("# Сборка пула при фиксированном ранжировщике\n")
    print(f"Параметры ранжировщика {dict(HISTORY_PARAMETERS)}. На каждом срезе заново строятся история, "
          "корзины и популярность, пары общих корзин и покупателей, счётчики зрелых якорей и переходов "
          "в PurchaseIndex, отдельный индекс последовательного поиска (8 недель, от двух клиентов), "
          "а также словарь, IDF и индекс TF-IDF по доступным названиям. Цели берутся из следующего окна. "
          "Текстовый источник отдаёт до 20 ID во всех вариантах. Полный пул — объединение всех "
          "допущенных сигналов этих же источников.\n")
    print("Потолок Precision@3 — среднее min(3, число целей в пуле) / 3. Recall пула — "
          "макросреднее долей целей, доступных ранжировщику. Новые и потерянные попадания считаются "
          "по парам клиент–item_id относительно 3:1 / K=20. p95 — ближайший ранг.\n")
    folds = [evaluate(data, snapshot, validation) for validation in (INITIAL, SECOND)]
    control = POLICIES[0][0]
    stable = [label for label, _, _ in POLICIES[1:]
              if all(fold[cohort, label] > fold[cohort, control] for fold in folds for cohort in MAIN_COHORTS)]
    if stable:
        choice = max(stable, key=lambda label: mean(fold[cohort, label] for fold in folds for cohort in MAIN_COHORTS))
        print(f"Рекомендация: {choice}. Precision@3 выше контроля в обеих когортах на обоих срезах.")
    else:
        print(f"Рекомендация: оставить {control}. Ни один вариант не поднял Precision@3 "
              "в обеих когортах на обоих срезах.")


if __name__ == "__main__":
    main()
