"""Measure a fixed group-transition bonus on unchanged internal candidate pools."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path

from softline.backtest import _targets
from softline.purchases import SALE_COLUMNS, load_purchase_data
from softline.ranking import TOP_K
from softline.xlsx import read_workbook

from . import CandidateService, Context
from .catalog import CatalogSnapshot, MOSCOW
from .evaluate import pct, table
from .integration_experiment import cohort_split, sales_items
from .ranking_adapter import basket_neighbors, build_and_rank
from .sequence_reranking_experiment import TEXT_WEIGHT, order_with_sequence
from .sequential import LIMIT, WINDOW_WEEKS, count_transitions, supported_counts
from .sequential_experiment import INITIAL, SECOND
from .text_ranking_experiment import COHORTS, fit_ranking_sources
from .text_reranking import rank_with_text, ranking_features

MIN_GROUP_CLIENTS = 5
GROUP_WEIGHT = 0.05


def fit_group_transitions(raw_sales, cutoff):
    train = [row for row in raw_sales if date.fromisoformat(row["order_week"].strip()) <= cutoff]
    observed = defaultdict(set)
    missing_rows = 0
    for row in train:
        group = row["product_group"].strip()
        item_groups = observed[row["item_id"].strip()]
        if group:
            item_groups.add(group)
        else:
            missing_rows += 1
    groups = {item: next(iter(values)) for item, values in observed.items() if len(values) == 1}
    audit = (missing_rows, sum(not values for values in observed.values()),
             sum(len(values) > 1 for values in observed.values()))
    weeks = defaultdict(lambda: defaultdict(set))
    for row in train:
        item = row["item_id"].strip()
        if row["product_group"].strip() and item in groups:
            week = date.fromisoformat(row["order_week"].strip())
            weeks[row["client_id"].strip()][week].add(groups[item])
    _, transitions = count_transitions(weeks, cutoff, (WINDOW_WEEKS,))
    return groups, supported_counts(transitions[WINDOW_WEEKS], MIN_GROUP_CLIENTS), audit


def new_group_items(items, history, groups):
    if any(anchor not in groups for anchor in history):
        return set()
    known = {groups[anchor] for anchor in history}
    return {item for item in items if item in groups and groups[item] not in known}


def group_signals(items, history, groups, transitions, exact):
    result = {}
    anchors = sorted({groups[item] for item in history if item in groups})
    for item in sorted(new_group_items(items, history, groups) - exact):
        if anchors:
            anchor = max(anchors, key=lambda key: transitions.get(key, {}).get(groups[item], 0))
            support = transitions.get(anchor, {}).get(groups[item], 0)
            if support >= MIN_GROUP_CLIENTS:
                result[item] = (support, anchor)
    return result


def run_fold(data, raw_sales, snapshot, validation):
    cutoff, start, end = (day.isoformat() for day in (validation.fit_end, validation.start, validation.end))
    index, sequence, text = fit_ranking_sources(data.sales, cutoff)
    groups, transitions, audit = fit_group_transitions(raw_sales, validation.fit_end)
    targets = _targets(data.sales, index.history, start, end)
    cohorts = cohort_split(targets, index.history, data.profiles)
    as_of = datetime.fromisoformat(start).replace(tzinfo=MOSCOW)
    service = CandidateService(())
    metrics = {}
    example = None
    for client in cohorts["A / все"]:
        history = tuple(sorted(index.history[client]))
        context = Context(history, client_group=data.profiles[client]["client_group"])
        directed = list(sequence.neighbors(history))
        neighbors = [*basket_neighbors(index, history), *directed, *text.neighbors(history)]
        working = build_and_rank(service, context, neighbors, snapshot, "backtest",
                                 as_of=as_of, purchase_index=index, limit_retrieval=True, text_weight=TEXT_WEIGHT)
        pool = working["ranker_pool"]
        features = ranking_features(context, pool, index)
        control = rank_with_text(features, TEXT_WEIGHT)
        signals = group_signals(control, history, groups, transitions, {pair.item_id for pair in directed})
        support = {item: value for item, (value, _) in signals.items()}
        if (control != order_with_sequence(features, support, 0.0)
                or control[:TOP_K] != [row["item_id"] for row in working["cards"]]):
            raise ValueError("The zero-weight order diverged from the working control")
        ranked = order_with_sequence(features, support, GROUP_WEIGHT)
        if len(control) > LIMIT or sorted(control) != sorted(ranked):
            raise ValueError("The experiment changed the fixed candidate pool")

        before, after = set(control[:TOP_K]), set(ranked[:TOP_K])
        hits_before, hits_after = targets[client] & before, targets[client] & after
        added, lost = hits_after - hits_before, hits_before - hits_after
        new = new_group_items(hits_before | hits_after, history, groups)
        metrics[client] = Counter(
            before=len(hits_before), after=len(hits_after), added=len(added), lost=len(lost),
            new_before=len(hits_before & new), new_after=len(hits_after & new),
            new_added=len(added & new), new_lost=len(lost & new),
            has_signal=bool(signals), changed=before != after,
        )
        for item in sorted(targets[client] & signals.keys()):
            before_rank, after_rank = control.index(item) + 1, ranked.index(item) + 1
            if after_rank >= before_rank:
                continue
            if example is None or (after_rank <= TOP_K < before_rank):
                value, anchor = signals[item]
                scale = max(support.values())
                example = (cutoff, anchor, groups[item], item, before_rank, after_rank,
                           f"{value} / {scale}", f"{GROUP_WEIGHT * value / scale:.4f}")

    print(f"## Train по {cutoff}, цели {start}–{end}\n")
    print(f"Определены группы {len(groups)} товаров. Строк без группы — {audit[0]}, "
          f"товаров без группы — {audit[1]}, с неоднозначной группой — {audit[2]}. "
          f"Направленных пар групп с поддержкой от 5 клиентов — {sum(map(len, transitions.values()))}. "
          f"При нулевом весе полный порядок совпал у всех {len(metrics)} клиентов.\n")
    rows = []
    for label in COHORTS:
        clients = cohorts[label]
        total = Counter()
        for client in clients:
            total.update(metrics[client])
        slots = TOP_K * len(clients)
        rows.append((label, len(clients), f"{pct(total['before'] / slots)} → {pct(total['after'] / slots)}",
                     f"{100 * (total['after'] - total['before']) / slots:+.2f}",
                     f"{total['before']} → {total['after']}", total["added"], total["lost"],
                     f"{total['new_before']} → {total['new_after']}", total["new_added"], total["new_lost"],
                     total["has_signal"], total["changed"]))
    table(("Когорта", "n", "Precision@3", "Δ, п. п.", "Попадания", "Добавлено", "Потеряно",
           "Попадания в новые группы", "Из них добавлено", "Из них потеряно",
           "Клиенты с сигналом", "Изменился состав топ-3"), rows)
    return example


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    args = parser.parse_args()
    data = load_purchase_data(args.workbook)
    items = sales_items(data)
    if len(items) != 817:
        raise ValueError("Expected v5 with 817 historical item IDs")
    raw_sales = read_workbook(args.workbook, {"Продажи": SALE_COLUMNS})["Продажи"]
    snapshot = CatalogSnapshot(None, items)
    print("# Переходы между product_group как дополнительный сигнал ранжирования\n")
    print("Один пул 3:1 / K=20 на клиента, контроль с TF-IDF 0.20. "
          "Прибавка 0.05 использует только новые группы без подтверждённого точного перехода. "
          "Столбцы с изменениями показывают парные изменения попаданий. B / B2B — B2B с одним товаром.\n")
    examples = [run_fold(data, raw_sales, snapshot, fold) for fold in (SECOND, INITIAL)]
    example = next((value for value in examples if value and value[5] <= TOP_K < value[4]), None)
    example = example or next((value for value in examples if value), None)
    if example:
        print("## Пример целевого товара, поднятого сигналом\n")
        table(("Отсечение", "Группа якоря", "Целевая группа", "item_id", "Место контроля",
               "Место с сигналом", "Поддержка / максимум пула", "Прибавка к скору"), [example])


if __name__ == "__main__":
    main()
