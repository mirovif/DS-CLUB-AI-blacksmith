"""Official workbook metrics and a temporal test of catalog and history ranking."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from itertools import product
from math import isfinite

from .purchases import PurchaseIndex, SEQUENCE_WEEKS, load_purchase_data, load_sales, summarize_data
from .ranking import TOP_K, rank_candidates


TRAIN_END = "2026-08-31"
TEST_START = "2026-09-07"
VALIDATION_TRAIN_END = "2026-07-27"
MOSCOW = timezone(timedelta(hours=3))
VALIDATION_START = datetime(2026, 8, 3, tzinfo=MOSCOW)
DEFAULT_HISTORY_WEIGHT = 0.50
DEFAULT_SMOOTHING = 2
HISTORY_WEIGHTS = (0.25, 0.50, 0.75)
SMOOTHING_VALUES = (2, 10)
PURCHASE_VALIDATION_FOLDS = (
    ("2026-06-29", "2026-07-06", "2026-07-27"),
    (VALIDATION_TRAIN_END, VALIDATION_START.date().isoformat(), TRAIN_END),
)


def _targets(sales, history, evaluation_start, evaluation_end=None):
    future = defaultdict(set)
    for row in sales:
        client, item, week = row["client_id"], row["item_id"], row["order_week"]
        if client in history and week >= evaluation_start and (evaluation_end is None or week <= evaluation_end):
            future[client].add(item)
    targets = {client: items - history[client] for client, items in future.items()}
    return {client: items for client, items in targets.items() if items}


def _timestamp(value):
    if not value:
        return None
    stamp = datetime.fromisoformat(value)
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=MOSCOW)


def _catalog_index(links, universe, before=None):
    index = defaultdict(dict)
    for link in links:
        anchor, item = link["anchor_item_id"], link["item_id"]
        if anchor == item or anchor not in universe or item not in universe:
            continue
        if before is not None:
            known_at = _timestamp(link.get("known_at"))
            effective_at = _timestamp(link.get("effective_at"))
            if not known_at or not effective_at or max(known_at, effective_at) >= before:
                continue
        priority = float(link["priority"])
        if not isfinite(priority) or priority < 0:
            raise ValueError("Catalog priority must be finite and nonnegative")
        index[anchor][item] = max(priority, index[anchor].get(item, 0))
    return index


def _catalog_scores(seen, catalog):
    scores = {}
    for anchor in seen:
        for item, priority in catalog.get(anchor, {}).items():
            if item not in seen:
                scores[item] = max(priority, scores.get(item, 0))
    return scores


def _rank_items(seen, pool, index=None, priorities=None, **parameters):
    priorities = priorities or {}
    context = {"purchases": [{"item_id": item} for item in seen]}
    candidates = ({"item_id": item, "priority": priorities.get(item, 0)} for item in pool)
    return [candidate["item_id"] for candidate in rank_candidates(context, candidates, index, **parameters)]


def _validate_history(sales):
    folds, samples = [], []
    for train_end, start, end in PURCHASE_VALIDATION_FOLDS:
        index = PurchaseIndex.from_sales(sales, train_end)
        targets = _targets(sales, index.history, start, end)
        clients = [client for client in targets if len(index.history[client]) == 1]
        folds.append({"train_end": train_end, "validation_start": start, "validation_end": end,
                      "single_item_clients": len(clients)})
        for client in clients:
            seen = index.history[client]
            samples.append((index, seen, index.neighbors(seen), targets[client]))

    trials = []
    selected = {"smoothing": DEFAULT_SMOOTHING, "sequence_weight": 0}
    best_hits = -1
    for sequence_weight, smoothing in product((0, 0.5, 1), (*SMOOTHING_VALUES, 30)):
        parameters = {"smoothing": smoothing, "sequence_weight": sequence_weight}
        hits = sum(
            len(target.intersection(_rank_items(seen, pool, index, history_weight=1, **parameters)))
            for index, seen, pool, target in samples
        )
        trials.append({**parameters, "hits": hits,
                       "precision_at_3_pct": round(100 * hits / (TOP_K * len(samples)), 2) if samples else None})
        if hits > best_hits:
            selected, best_hits = parameters, hits
    return {"folds": folds, "trials": trials, "selected_parameters": selected}


def _validation(sales, links, history_parameters):
    first_week = VALIDATION_START.date().isoformat()
    index = PurchaseIndex.from_sales(sales, VALIDATION_TRAIN_END)
    history = index.history
    targets = _targets(sales, history, first_week, TRAIN_END)
    clients = [client for client in targets if len(history[client]) == 1]
    catalog = _catalog_index(links, index.popularity.keys(), before=VALIDATION_START)
    scores = {client: _catalog_scores(history[client], catalog) for client in clients}
    total_links = sum(map(len, catalog.values()))
    result = {
        "train_end_week": VALIDATION_TRAIN_END,
        "first_validation_week": first_week,
        "last_validation_week": TRAIN_END,
        "catalog_timestamp_exclusive_cutoff": VALIDATION_START.isoformat(),
        "catalog_as_of_rule": "Both known_at and effective_at must precede the first validation week.",
        "evaluation": "Single-item clients, same historically known catalog candidate pool, fixed denominator 3.",
        "clients": len(clients),
        "clients_with_catalog_candidates": sum(bool(pool) for pool in scores.values()),
        "eligible_links": total_links,
        "selected_mode": "B1",
        "reason": "no_historical_catalog_candidates",
        "B1_precision_at_3_pct": None,
        "B2_precision_at_3_pct": None,
        "B2_parameters": {"history_weight": DEFAULT_HISTORY_WEIGHT, **history_parameters},
        "trials": [],
    }
    if not clients:
        result["reason"] = "no_validation_clients"
    if not any(scores.values()):
        return result

    baseline_hits = sum(
        len(targets[client].intersection(sorted(pool, key=lambda item: (-pool[item], item))[:TOP_K]))
        for client, pool in scores.items()
    )
    best_hits = -1
    for weight, smoothing in product(HISTORY_WEIGHTS, SMOOTHING_VALUES):
        parameters = {**history_parameters, "history_weight": weight, "smoothing": smoothing}
        hits = sum(
            len(targets[client].intersection(_rank_items(
                history[client], pool, index, pool, **parameters,
            )))
            for client, pool in scores.items()
        )
        precision = round(100 * hits / (TOP_K * len(clients)), 2)
        result["trials"].append({**parameters, "precision_at_3_pct": precision})
        if hits > best_hits:
            best_hits = hits
            result["B2_precision_at_3_pct"] = precision
            result["B2_parameters"] = parameters
    result["B1_precision_at_3_pct"] = round(100 * baseline_hits / (TOP_K * len(clients)), 2)
    result["reason"] = "no_precision_gain"
    if best_hits > baseline_hits:
        result["selected_mode"] = "B2"
        result["reason"] = "historical_validation_precision_gain"
    return result


def _metrics(clients, results, targets, history, groups):
    hits = variants = fills = pool_size = 0
    pooled_recall = 0.0
    group_hits = defaultdict(lambda: {"variant_hits": 0, "new_product_hits": 0})
    for client in clients:
        pool, ranked = results[client]
        relevant = targets[client].intersection(ranked)
        owned_groups = {groups[item] for item in history[client]}
        hits += len(relevant)
        for item in relevant:
            group = groups[item]
            variant = group in owned_groups
            variants += variant
            group_hits[group]["variant_hits" if variant else "new_product_hits"] += 1
        fills += bool(ranked)
        pool_size += len(pool)
        pooled_recall += len(targets[client].intersection(pool)) / len(targets[client])
    count = len(clients)
    return {
        "precision_at_3_pct": round(100 * hits / (TOP_K * count), 2) if count else None,
        "fill_rate_pct": round(100 * fills / count, 1) if count else None,
        "candidate_recall_pct": round(100 * pooled_recall / count, 2) if count else None,
        "mean_pool_size": round(pool_size / count, 2) if count else None,
        "hits": hits,
        "variant_hits": variants,
        "new_product_hits": hits - variants,
        "variant_share_pct": round(100 * variants / hits, 1) if hits else None,
        "hits_by_product_group": dict(sorted(group_hits.items())),
    }


def _evaluate(data, index, links, history_parameters, hybrid_parameters):
    history = index.history
    targets = _targets(data.sales, history, TEST_START)
    groups = {item: fields["product_group"] for item, fields in data.items.items()}
    popularity = index.popularity
    popularity_rank = sorted(popularity, key=lambda item: (-popularity[item], item))
    catalog = _catalog_index(links, groups.keys())
    method_names = ("popularity", "copurchase", "history_pool_popularity",
                    "history_only", "B1", "B2", "B1_same_pool", "B2_same_pool")
    methods = {method: {} for method in method_names}
    for client, seen in history.items():
        if client not in targets:
            continue
        pop_pool = [item for item in popularity_rank if item not in seen]
        methods["popularity"][client] = pop_pool, pop_pool[:TOP_K]

        scores = Counter()
        for anchor in seen:
            scores.update(index.basket_pairs.get(anchor, {}))
        co_pool = sorted(scores.keys() - seen, key=lambda item: (-scores[item], -popularity[item], item))
        methods["copurchase"][client] = co_pool, co_pool[:TOP_K]

        priorities = _catalog_scores(seen, catalog)
        catalog_rank = _rank_items(seen, priorities, priorities=priorities)
        history_pool = index.neighbors(seen)
        hybrid_pool = priorities.keys() | history_pool
        history_rank = _rank_items(seen, history_pool, index, history_weight=1, **history_parameters)
        hybrid_rank = _rank_items(seen, hybrid_pool, index, priorities, **hybrid_parameters)
        constrained_rank = _rank_items(seen, priorities, index, priorities, **hybrid_parameters)
        methods["history_pool_popularity"][client] = history_pool, [
            item for item in popularity_rank if item in history_pool
        ][:TOP_K]
        methods["history_only"][client] = history_pool, history_rank
        methods["B1"][client] = methods["B1_same_pool"][client] = (priorities, catalog_rank)
        methods["B2"][client] = hybrid_pool, hybrid_rank
        methods["B2_same_pool"][client] = priorities, constrained_rank

    cohorts = {}
    b_clients = [client for client in targets if len(history[client]) == 1]
    for cohort, members in (("A", targets), ("B", b_clients)):
        cohorts[cohort] = {}
        for segment in ("all", "B2B", "B2C"):
            clients = sorted(client for client in members
                             if segment == "all" or data.profiles[client]["client_group"] == segment)
            cohorts[cohort][segment] = {
                "clients": len(clients),
                "methods": {
                    name: _metrics(clients, rows, targets, history, groups)
                    for name, rows in methods.items()
                },
            }
    return cohorts, len(groups), sum(map(len, catalog.values()))


def run_backtest(path, catalog_links=()):
    """Compare both baselines, catalog ranking, and the hybrid using Excel v5."""
    data = load_purchase_data(path)
    index = PurchaseIndex.from_sales(data.sales, TRAIN_END)
    links = tuple(catalog_links)
    history_validation = _validate_history(data.sales)
    history_parameters = history_validation["selected_parameters"]
    validation = _validation(data.sales, links, history_parameters)
    cohorts, universe, catalog_size = _evaluate(data, index, links, history_parameters, validation["B2_parameters"])
    return {
        "protocol": {
            "version": "v5",
            "train_end_week": TRAIN_END,
            "test_start_week": TEST_START,
            "basket": ["order_id", "order_week"],
            "target": "Distinct test item IDs absent from the client's train history.",
            "precision_denominator": TOP_K,
            "historical_catalog_size": universe,
            "catalog_links_in_report": catalog_size,
            "catalog_checked_at": sorted({str(link["checked_at"]) for link in links if link.get("checked_at")}),
            "catalog_timing_caveat": "Current links are descriptive and may postdate the test. Both timestamps are required for train validation.",
            "profile_timing_caveat": "v5 snapshot published on 2026-11-26. The current B2B/B2C label segments metrics only. No profile fields are used to rank.",
            "history_sequence_weeks": SEQUENCE_WEEKS,
            "end_to_end_pools": {"B1": "catalog", "B2": "catalog plus distinct-buyer train neighbors"},
            "same_pool_ranking": "B1 and B2 both use the catalog pool. History changes the order only.",
            "catalog_pool_ablation": "Compare history_only and B2 candidate recall to isolate the catalog's contribution.",
            "history_same_pool_ranking": "history_pool_popularity and history_only rank identical train buyer pools.",
            "candidate_recall": "Mean fraction of test targets present in each client's pool.",
            "current_block_visit_fill_rate_pct": 55.6,
            "current_block_visit_period": ["2026-10-21", "2026-11-22"],
        },
        "cohorts": cohorts,
        "data_summary": summarize_data(data, index, TRAIN_END, TEST_START),
        "history_validation": history_validation,
        "train_validation": validation,
    }
