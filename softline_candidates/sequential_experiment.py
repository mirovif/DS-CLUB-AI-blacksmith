"""Compare weekly purchase transitions with co-purchase on the inner v5 split."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from itertools import permutations, product
from pathlib import Path

from . import CandidateService, Context, Neighbor, TRAIN_END
from .catalog import CatalogSnapshot, MOSCOW, SalesItem
from .evaluate import pct, pool_size, recall, table
from .sequential import (
    CO_PURCHASE, LIMIT, MIN_CLIENTS, SEQUENTIAL_PURCHASE, WEEK, WINDOW_WEEKS,
    SequentialIndex, count_transitions, fit_sequential, hybrid_item_order, purchase_item_order,
    supported_counts,
)

FIT_END = date(2026, 7, 6)
VALID_START = date(2026, 7, 13)
WINDOWS = (2, 4, WINDOW_WEEKS)
SUPPORTS = (MIN_CLIENTS, 5)
CUTOFFS = (10, LIMIT, 50)
MAIN_COHORT = "B2B · один товар"


@dataclass(frozen=True)
class Validation:
    fit_end: date
    start: date
    end: date


INITIAL = Validation(FIT_END, VALID_START, TRAIN_END)
SECOND = Validation(date(2026, 5, 11), date(2026, 5, 18), FIT_END)


@dataclass
class Split:
    weeks_by_client: dict[str, dict[date, set[str]]]
    baskets: dict[tuple[str, date], set[str]]
    outcomes: dict[str, set[str]]
    groups: dict[str, str]
    items: list[SalesItem]


def read_split(path: Path, validation: Validation) -> Split:
    from openpyxl import load_workbook

    weeks_by_client = defaultdict(lambda: defaultdict(set))
    baskets = defaultdict(set)
    outcomes = defaultdict(set)
    items = {}
    workbook = load_workbook(path, read_only=True)
    try:
        for order_id, client_id, week, item_id, sku, name, group in workbook["Продажи"].iter_rows(
            min_row=2, values_only=True
        ):
            if week > validation.end.isoformat():
                continue
            week = date.fromisoformat(week)
            if week <= validation.fit_end:
                weeks_by_client[client_id][week].add(item_id)
                baskets[order_id, week].add(item_id)
                items.setdefault(item_id, SalesItem(item_id, sku or "", name or "", group or item_id))
            elif week >= validation.start:
                outcomes[client_id].add(item_id)
        groups = {row[0]: row[1] for row in workbook["Клиенты"].iter_rows(min_row=2, values_only=True)}
    finally:
        workbook.close()
    return Split(weeks_by_client, baskets, outcomes, groups, list(items.values()))


@dataclass(frozen=True)
class Request:
    context: Context
    target: set[str]
    control: tuple[str, ...]


@dataclass(frozen=True)
class Metrics:
    recalls: tuple[float, ...]
    nonempty: float
    median: float
    p95: int
    hits: int
    added: int
    displaced: int


def summarize(requests: list[Request], ranked: Sequence[tuple[str, ...]]) -> Metrics:
    capped = [set(order[:LIMIT]) for order in ranked]
    controls = [set(request.control[:LIMIT]) for request in requests]
    nonempty, _, mid, p95 = pool_size(capped)
    return Metrics(
        tuple(recall((request.target, set(order[:k])) for request, order in zip(requests, ranked, strict=True))
              for k in CUTOFFS),
        nonempty, mid, p95,
        sum(len(request.target & pool) for request, pool in zip(requests, capped, strict=True)),
        sum(len(request.target & (pool - base)) for request, pool, base in zip(requests, capped, controls, strict=True)),
        sum(len(request.target & (base - pool)) for request, pool, base in zip(requests, capped, controls, strict=True)),
    )


def prepare_requests(split: Split, validation: Validation):
    history = {client: set().union(*weeks.values()) for client, weeks in split.weeks_by_client.items()}
    popularity = Counter(item for items in history.values() for item in items)
    copurchase = defaultdict(Counter)
    for basket in split.baskets.values():
        for left, right in permutations(basket, 2):
            copurchase[left][right] += 1

    snapshot = CatalogSnapshot(None, split.items)
    service = CandidateService(())
    as_of = datetime.combine(validation.start, datetime.min.time(), tzinfo=MOSCOW)

    def co_neighbors(context):
        return (Neighbor(anchor, item, count, CO_PURCHASE) for anchor in context.history
                for item, count in copurchase.get(anchor, {}).items())

    def allowed(context, neighbors):
        return service.build_candidates(context, neighbors, snapshot, "backtest", as_of=as_of)["candidates"]

    requests = []
    for client in sorted(split.outcomes.keys() & history.keys()):
        seen = history[client]
        target = split.outcomes[client] - seen
        if target:
            context = Context(tuple(sorted(seen)), client_group=split.groups[client])
            control = purchase_item_order(allowed(context, co_neighbors(context)), popularity, CO_PURCHASE)
            requests.append(Request(context, target, control))

    cohorts = {
        MAIN_COHORT: [req for req in requests if req.context.client_group == "B2B" and len(req.context.history) == 1],
        "Все": requests,
    }
    if not all(cohorts.values()):
        raise ValueError("Expected nonempty overall and B2B single-item validation cohorts")
    def order_with_transitions(requests, index):
        orders = {}
        for req in requests:
            context = req.context
            if context.history in orders:
                continue
            pool = allowed(context, (*co_neighbors(context), *index.neighbors(context.history)))
            orders[context.history] = (purchase_item_order(pool, popularity, SEQUENTIAL_PURCHASE),
                                       hybrid_item_order(pool, popularity))
        return orders

    return cohorts, order_with_transitions


def evaluate(split: Split, validation: Validation, *, fixed: bool):
    cohorts, order_with_transitions = prepare_requests(split, validation)
    if fixed:
        index = fit_sequential(split.weeks_by_client, validation.fit_end)
        mature = index.mature_anchors
        variants = [(WINDOW_WEEKS, MIN_CLIENTS, index)]
    else:
        mature, transitions = count_transitions(split.weeks_by_client, validation.fit_end, WINDOWS)
        variants = [(window, support, SequentialIndex(supported_counts(transitions[window], support), mature))
                    for window, support in product(WINDOWS, SUPPORTS)]

    controls = {name: summarize(reqs, [req.control for req in reqs]) for name, reqs in cohorts.items()}
    rows = []
    for window, support, index in variants:
        pair_count = sum(map(len, index.counts.values()))
        orders = order_with_transitions(cohorts["Все"], index)
        for label, reqs in cohorts.items():
            seq, combined = zip(*(orders[req.context.history] for req in reqs), strict=True)
            rows.append((label, window, support, pair_count, summarize(reqs, seq), summarize(reqs, combined)))
    return cohorts, mature, controls, rows


def report(split: Split, validation: Validation, *, fixed: bool) -> None:
    cohorts, mature, controls, rows = evaluate(split, validation, fixed=fixed)
    print("# Последовательные покупки · внутренняя валидация v5\n")
    print(f"Обучение по {validation.fit_end} включительно, цели {validation.start}–{validation.end}. "
          f"Товаров до отсечения {len(split.items)}. Зрелых якорей (клиент, item_id) {sum(mature.values())}; "
          f"последняя допустимая неделя якоря {validation.fit_end - WINDOW_WEEKS * WEEK}.\n")
    print("Пара считается один раз на клиента и только в более позднюю неделю. Повтор самого якоря "
          "исключён. После генерации модуль исключает все уже купленные item_id. "
          "Оценка удерживает в знаменателе также цели, которых ещё не было к отсечению.\n")
    print("Источники сортируются по сумме счётчиков по якорям, затем по популярности на train и item_id. "
          "Объединение чередует уникальные позиции, начиная с co-purchase; если один список исчерпан, "
          "используется остаток другого. @10/@50 считаются при отдельных общих лимитах, по тому же порядку. "
          "Попадания, добавления и вытеснения считаются по парам (клиент, item_id) при K=20. "
          "Размеры и доля непустых рассчитаны для top-20.\n")
    if fixed:
        print(f"Зафиксировано до второго прогона: окно {WINDOW_WEEKS} недель, поддержка от {MIN_CLIENTS} "
              f"уникальных клиентов на пару, лимит {LIMIT}. Co-purchase использует все корзины "
              "до отсечения.\n")
    headers = ("Окно", "Поддержка", "Пар", "Источник", "R@10", "R@20", "R@50", "Непустые",
               "Медиана / p95", "Попадания", "Новые", "Вытеснены")

    def line(window, support, pairs, name, metrics):
        return (window, support, pairs, name, *map(pct, metrics.recalls), pct(metrics.nonempty),
                f"{metrics.median:g} / {metrics.p95}", metrics.hits, metrics.added, metrics.displaced)

    for label, reqs in cohorts.items():
        print(f"## {label} · {len(reqs)} клиентов\n")
        display = [line("—", "—", "—", "Co-purchase", controls[label])]
        for cohort, window, support, pair_count, seq, hybrid in rows:
            if cohort == label:
                if not fixed:
                    display.append(line(window, support, pair_count, "Переходы", seq))
                display.append(line(window, support, pair_count, "Объединение", hybrid))
        table(headers, display)

    if fixed:
        return

    all_metrics = {(window, support): (seq, hybrid)
                   for label, window, support, _, seq, hybrid in rows if label == "Все"}
    ranked_options = (
        (metrics.recalls[1], -metrics.displaced, all_metrics[window, support][index].recalls[1],
         -window, support, method)
        for label, window, support, _, seq, hybrid in rows if label == MAIN_COHORT
        for index, (method, metrics) in enumerate((("Переходы", seq), ("Объединение", hybrid)))
    )
    best_recall, _, _, neg_window, support, method = max(ranked_options)
    delta = 100 * (best_recall - controls[MAIN_COHORT].recalls[1])
    print("Выбор по Recall@20 в основном срезе, затем по меньшему числу вытеснений, "
          "общему Recall@20, меньшему окну и большей поддержке.")
    print(f"Лучшая конфигурация сетки — {method.lower()}, {-neg_window} нед., поддержка {support}, "
          f"Recall@20 {pct(best_recall)} ({delta:+.2f} п. п. к co-purchase).")
    if delta <= 0:
        print("Оставляем co-purchase: прироста на основном срезе нет.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--second-slice", action="store_true", help="Evaluate only the frozen settings on the second slice")
    args = parser.parse_args()
    validation = SECOND if args.second_slice else INITIAL
    report(read_split(args.workbook, validation), validation, fixed=args.second_slice)


if __name__ == "__main__":
    main()
