"""Evaluate only the frozen 0.20 TF-IDF bonus on the March internal holdout."""

import argparse
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from random import Random
from statistics import mean

from softline.purchases import PurchaseData, load_purchase_data
from softline.ranking import TOP_K

from .catalog import CatalogSnapshot, SalesItem
from .evaluate import pct, table
from .sequential import WINDOW_WEEKS
from .sequential_experiment import Validation
from .text_ranking_experiment import COHORTS, find_requests, fit_ranking_sources, group_changes, summarize

MARCH = Validation(date(2026, 3, 16), date(2026, 3, 23), date(2026, 5, 11))
CHECKED_WEIGHT = 0.20
BOOTSTRAP_DRAWS = 10_000
BOOTSTRAP_SEED = 20260316


def paired_bootstrap(differences, *, draws=BOOTSTRAP_DRAWS, seed=BOOTSTRAP_SEED):
    """Percentile interval for the mean paired precision difference across clients."""
    rng = Random(seed)
    n = len(differences)
    if n == 0:
        raise ValueError("Cannot bootstrap an empty cohort")
    sample_means = sorted(mean(rng.choices(differences, k=n)) for _ in range(draws))

    def percentile(probability):
        index = probability * (len(sample_means) - 1)
        left = int(index)
        fraction = index - left
        return sample_means[left] + fraction * (sample_means[min(left + 1, draws - 1)] - sample_means[left])

    return mean(differences), percentile(0.025), percentile(0.975)


def prepare_holdout(data):
    cutoff, end = MARCH.fit_end.isoformat(), MARCH.end.isoformat()
    train = [row for row in data.sales if row["order_week"] <= cutoff]
    train_items = {}
    history = defaultdict(set)
    baskets = defaultdict(set)
    mature = defaultdict(set)
    last_anchor = (MARCH.fit_end - timedelta(weeks=WINDOW_WEEKS)).isoformat()
    for row in train:
        item, client, week = row["item_id"], row["client_id"], row["order_week"]
        train_items.setdefault(item, SalesItem(item, row["sku"], row["item_name"], row["product_group"]))
        history[client].add(item)
        baskets[row["order_id"], week].add(item)
        if week <= last_anchor:
            mature[client].add(item)
    fitted = fit_ranking_sources(train, cutoff)
    index, sequence, text = fitted
    if index.history != history or index.baskets != baskets:
        raise ValueError("PurchaseIndex does not match the independently filtered training records")
    if index.popularity != Counter(item for owned in history.values() for item in owned):
        raise ValueError("Popularity is inconsistent with training history")
    expected_titles = {item: sale.name for item, sale in train_items.items() if sale.name.strip()}
    if text.titles != expected_titles or sequence.mature_anchors != Counter(
        item for first in mature.values() for item in first
    ):
        raise ValueError("Corpus or mature anchors contain data outside the declared origin")

    snapshot = CatalogSnapshot(None, list(train_items.values()))
    annotated_items = {item: {"product_group": sale.product_group} for item, sale in train_items.items()}
    label_rows = [row for row in data.sales if MARCH.start.isoformat() <= row["order_week"] <= end]
    evaluation_data = PurchaseData(label_rows, data.profiles, annotated_items)
    return evaluation_data, snapshot, fitted, len(train), len(label_rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    args = parser.parse_args()
    original = load_purchase_data(args.workbook)
    if len(original.items) != 817:
        raise ValueError("Expected v5 with 817 historical IDs")
    data, snapshot, fitted, train_rows, validation_rows = prepare_holdout(original)
    requests, cohorts = find_requests(data, snapshot, MARCH, weights=(0.0, CHECKED_WEIGHT), fitted=fitted)
    groups = {item: entry["product_group"] for item, entry in data.items.items()}
    index, sequence, text = fitted
    print("# Мартовская проверка фиксированного веса 0,20\n")
    print("Train по 16.03.2026 включительно, цели 23.03–11.05.2026. "
          "Пул в обеих конфигурациях 3:1 / K=20. При весе 0 полный порядок совпал "
          f"с ранжировщиком Серёжи у всех {len(requests)} клиентов.\n")
    print(f"Проверено происхождение признаков: {train_rows} строк train, "
          f"{len(index.history)} историй, {len(index.baskets)} корзин, {len(text.titles)} названий TF-IDF "
          f"и {sum(sequence.mature_anchors.values())} зрелых пар клиент–якорь. "
          f"Отдельно передано {validation_rows} строк только для целей. "
          "Профиль v5 использован для сегментации. Снимок каталога и цены отсутствуют.\n")
    print("Дельта считается по клиентам, в процентных пунктах. 95% ДИ — парный bootstrap, "
          f"{BOOTSTRAP_DRAWS} выборок, seed {BOOTSTRAP_SEED}. Знакомая группа встречалась в train.\n")
    rows = []
    intervals = {}
    for label in COHORTS:
        cohort = [requests[key] for key in cohorts[label]]
        p_before, hits_before, *_ = summarize(cohort, 0.0, groups)
        p_after, hits_after, add_known, add_new, lost_known, lost_new = summarize(cohort, CHECKED_WEIGHT, groups)
        differences = []
        for request in cohort:
            _, added, lost = group_changes(request, CHECKED_WEIGHT)
            differences.append((len(added) - len(lost)) / TOP_K)
        delta, low, high = paired_bootstrap(differences)
        intervals[label] = (low, high)
        rows.append((label, len(cohort), pct(p_before), pct(p_after), f"{100 * delta:+.2f}",
                     f"[{100 * low:+.2f}; {100 * high:+.2f}]", f"{hits_before} → {hits_after}",
                     f"{add_known} / {add_new}", f"{lost_known} / {lost_new}"))
    table(("Когорта", "n", "P@3 контроль", "P@3 вес 0,20", "Δ п. п.", "95% ДИ",
           "Попадания", "Новые знакомые / новые группы", "Потерянные знакомые / новые группы"), rows)
    for label, (low, high) in intervals.items():
        finding = ("положительный эффект подтверждён" if low > 0 else
                   "отрицательный эффект подтверждён" if high < 0 else "интервал включает ноль")
        print(f"- {label} — {finding}.")
    print()


if __name__ == "__main__":
    main()
