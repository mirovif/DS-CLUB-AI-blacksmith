"""Compare a fixed directed-transition bonus with the working historical text ranker."""

import argparse
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from softline.backtest import _targets
from softline.purchases import load_purchase_data
from softline.ranking import TOP_K

from . import CandidateService, Context
from .catalog import CatalogSnapshot, MOSCOW
from .evaluate import pct, table
from .integration_experiment import cohort_split, sales_items
from .ranking_adapter import HISTORY_PARAMETERS, basket_neighbors, build_and_rank
from .sequential import LIMIT, MIN_CLIENTS, SEQUENTIAL_PURCHASE
from .sequential_experiment import INITIAL, SECOND
from .text_ranking_experiment import COHORTS, Request, fit_ranking_sources, summarize
from .text_reranking import rank_with_text, ranking_features

TEXT_WEIGHT = 0.20
BONUS_WEIGHT = 0.05


def sequence_support(pool: list[dict]) -> dict[str, int]:
    """Read only the train-built directed support in the admitted candidate records."""
    return {
        row["item_id"]: max((signal["score"] for signal in row["historical_signals"]
                             if signal["source"] == SEQUENTIAL_PURCHASE and signal["score"] >= MIN_CLIENTS),
                            default=0)
        for row in pool
    }


def order_with_sequence(features, support: dict[str, int], weight: float) -> list[str]:
    # Reuse the control ordering and tie-break by placing the final scalar in the history slot.
    scale = max(support.values(), default=0) or 1
    combined = []
    for row in features:
        control = row.history + TEXT_WEIGHT * row.text
        bonus = weight * (support.get(row.item_id, 0) / scale)
        combined.append(replace(row, history=control + bonus, text=0.0))
    return rank_with_text(combined, weight=0.0)


def run_fold(data, snapshot, validation):
    cutoff, start, end = [week.isoformat() for week in (validation.fit_end, validation.start, validation.end)]
    index, sequence, text = fit_ranking_sources(data.sales, cutoff)
    targets = _targets(data.sales, index.history, start, end)
    cohorts = cohort_split(targets, index.history, data.profiles)
    groups = {item: meta["product_group"] for item, meta in data.items.items()}
    service = CandidateService(())
    as_of = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    result = {}
    has_signal, changed_top = set(), set()
    for client in cohorts["A / все"]:
        history = tuple(sorted(index.history[client]))
        context = Context(history, client_group=data.profiles[client]["client_group"])
        directed = list(sequence.neighbors(history))
        neighbors = [*basket_neighbors(index, history), *directed, *text.neighbors(history)]
        working = build_and_rank(service, context, neighbors, snapshot, "backtest",
                                 as_of=as_of, purchase_index=index, limit_retrieval=True, text_weight=TEXT_WEIGHT)
        pool = working["ranker_pool"]
        if len(pool) > LIMIT:
            raise ValueError("Unexpected input pool size")
        support = sequence_support(pool)
        expected = dict.fromkeys(support, 0)
        for pair in directed:
            if pair.item_id in expected:
                expected[pair.item_id] = max(expected[pair.item_id], pair.score)
        if support != expected:
            raise ValueError("Directed support differs from the training index")

        features = ranking_features(context, pool, index)
        control = rank_with_text(features, TEXT_WEIGHT)
        if (control != order_with_sequence(features, support, 0.0)
                or control[:TOP_K] != [row["item_id"] for row in working["cards"]]):
            raise ValueError("The zero-weight path diverged from the working control")
        changed = order_with_sequence(features, support, BONUS_WEIGHT)
        if set(changed) != set(control):
            raise ValueError("The ranking bonus changed the input pool")
        if any(support.values()):
            has_signal.add(client)
        if set(control[:TOP_K]) != set(changed[:TOP_K]):
            changed_top.add(client)
        result[client] = Request(targets[client], {groups[item] for item in history}, history,
                                 {0.0: control, BONUS_WEIGHT: changed}, {})

    print(f"## Train по {cutoff}, цели {start}–{end}\n")
    print(f"Нулевой вес переходов сохранил полный контрольный порядок у {len(result)} клиентов.\n")
    metrics = []
    for label in COHORTS:
        clients = set(cohorts[label])
        requests = [result[client] for client in cohorts[label]]
        control, hits_control, *_ = summarize(requests, 0.0, groups)
        modified, hits_modified, new_known, new_group, lost_known, lost_group = summarize(requests, BONUS_WEIGHT, groups)
        delta = (hits_modified - hits_control) / (TOP_K * len(requests))
        metrics.append((label, len(clients), pct(control), pct(modified), f"{100 * delta:+.2f}",
                        f"{hits_control} → {hits_modified}", f"{new_known} / {new_group}",
                        f"{lost_known} / {lost_group}", len(clients & has_signal), len(clients & changed_top)))
    table(("Когорта", "n", "Precision@3 контроль", "Precision@3 + переходы", "Парная Δ, п. п.",
           "Попадания", "Новые знакомые / новые группы", "Потерянные знакомые / новые группы",
           "Клиенты с сигналом", "Изменился набор топ-3"), metrics)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    args = parser.parse_args()
    data = load_purchase_data(args.workbook)
    items = sales_items(data)
    if len(items) != 817:
        raise ValueError("Expected v5 with 817 historical item IDs")
    snapshot = CatalogSnapshot(None, items)
    print("# Переходы A → B как дополнительный сигнал ранжирования\n")
    print(f"Пул 3:1 / K={LIMIT}, контроль TF-IDF {TEXT_WEIGHT:.2f} и параметры {dict(HISTORY_PARAMETERS)}. "
          f"Эксперимент добавляет {BONUS_WEIGHT:.2f} × поддержку из sequential_purchase, "
          "нормированную на максимум в пуле. Precision@3 делится на три слота на клиента. "
          "Изменения попаданий считаются попарно для того же клиента. Фид и официальный test "
          "в сравнении не используются.\n")
    for validation in (SECOND, INITIAL):
        run_fold(data, snapshot, validation)


if __name__ == "__main__":
    main()
