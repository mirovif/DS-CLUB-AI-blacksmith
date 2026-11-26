"""Official workbook metrics and a temporal test of catalog and history ranking."""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from itertools import combinations, product
from math import isfinite

from .xlsx import read_workbook


TRAIN_END = "2026-08-31"
TEST_START = "2026-09-07"
VALIDATION_TRAIN_END = "2026-07-27"
MOSCOW = timezone(timedelta(hours=3))
VALIDATION_START = datetime(2026, 8, 3, tzinfo=MOSCOW)
TOP_K = 3
SALE_COLUMNS = ("order_id", "client_id", "order_week", "item_id", "sku", "item_name", "product_group")
CLIENT_COLUMNS = ("client_id", "client_group")
DEFAULT_HISTORY_WEIGHT = 0.50
DEFAULT_SMOOTHING = 2
HISTORY_WEIGHTS = (0.25, 0.50, 0.75)
SMOOTHING_VALUES = (2, 10)


def _sales_rows(rows):
    for row in rows:
        if not all(row[name] for name in SALE_COLUMNS[:4]):
            raise ValueError("XLSX sale is missing an order, client, week, or item ID")
        row["order_week"] = date.fromisoformat(row["order_week"]).isoformat()
        row["product_group"] = row["product_group"] or row["item_id"]
    return rows


def load_sales(path):
    """Load the v5 sales rows and retain SKU, name, and product group for catalog joins."""
    return _sales_rows(read_workbook(path, {"Продажи": SALE_COLUMNS})["Продажи"])


def _split(sales, train_end, evaluation_start):
    history = defaultdict(set)
    future = defaultdict(set)
    baskets = defaultdict(set)
    for row in sales:
        client, item, week = row["client_id"], row["item_id"], row["order_week"]
        if week <= train_end:
            history[client].add(item)
            baskets[(row["order_id"], week)].add(item)
        elif week >= evaluation_start:
            future[client].add(item)
    targets = {client: items - history[client] for client, items in future.items() if client in history}
    return history, {client: items for client, items in targets.items() if items}, baskets


def _pair_counts(item_sets):
    counts = defaultdict(Counter)
    for items in item_sets:
        for left, right in combinations(items, 2):
            counts[left][right] += 1
            counts[right][left] += 1
    return counts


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


def _hybrid_rank(seen, pool, catalog_scores, popularity, buyer_pairs, buyers, weight, smoothing):
    scale = max(1, max(catalog_scores.values(), default=0))

    def score(item):
        prior = popularity[item] / buyers
        history = max(
            (buyer_pairs.get(anchor, {}).get(item, 0) + smoothing * prior)
            / (popularity[anchor] + smoothing)
            for anchor in seen
        )
        return weight * history + (1 - weight) * catalog_scores.get(item, 0) / scale

    return sorted(pool, key=lambda item: (-score(item), -catalog_scores.get(item, 0), item))[:TOP_K]


def _validation(sales, links):
    official_train = [row for row in sales if row["order_week"] <= TRAIN_END]
    first_week = VALIDATION_START.date().isoformat()
    history, targets, _ = _split(official_train, VALIDATION_TRAIN_END, first_week)
    clients = [client for client in targets if len(history[client]) == 1]
    popularity = Counter(item for items in history.values() for item in items)
    catalog = _catalog_index(links, popularity.keys(), before=VALIDATION_START)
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
        "B2_parameters": {"history_weight": DEFAULT_HISTORY_WEIGHT, "smoothing": DEFAULT_SMOOTHING},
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
    buyer_pairs = _pair_counts(history.values())
    best_hits = -1
    for weight, smoothing in product(HISTORY_WEIGHTS, SMOOTHING_VALUES):
        hits = sum(
            len(targets[client].intersection(_hybrid_rank(
                history[client], pool, pool, popularity, buyer_pairs, len(history), weight, smoothing,
            )))
            for client, pool in scores.items()
        )
        parameters = {"history_weight": weight, "smoothing": smoothing}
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
    for client in clients:
        pool, ranked = results[client]
        relevant = targets[client].intersection(ranked)
        owned_groups = {groups[item] for item in history[client]}
        hits += len(relevant)
        variants += sum(groups[item] in owned_groups for item in relevant)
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
    }


def _evaluate(sales, segments, links, parameters):
    history, targets, baskets = _split(sales, TRAIN_END, TEST_START)
    groups = {row["item_id"]: row["product_group"] for row in sales}
    popularity = Counter(item for items in history.values() for item in items)
    popularity_rank = sorted(popularity, key=lambda item: (-popularity[item], item))
    basket_pairs = _pair_counts(baskets.values())
    buyer_pairs = _pair_counts(history.values())
    catalog = _catalog_index(links, groups.keys())
    weight, smoothing = parameters["history_weight"], parameters["smoothing"]
    method_names = ("popularity", "copurchase", "history_only", "B1", "B2", "B1_same_pool", "B2_same_pool")
    methods = {method: {} for method in method_names}
    for client, seen in history.items():
        if client not in targets:
            continue
        pop_pool = [item for item in popularity_rank if item not in seen]
        methods["popularity"][client] = pop_pool, pop_pool[:TOP_K]

        scores = Counter()
        for anchor in seen:
            scores.update(basket_pairs.get(anchor, {}))
        co_pool = sorted(scores.keys() - seen, key=lambda item: (-scores[item], -popularity[item], item))
        methods["copurchase"][client] = co_pool, co_pool[:TOP_K]

        priorities = _catalog_scores(seen, catalog)
        catalog_rank = sorted(priorities, key=lambda item: (-priorities[item], item))[:TOP_K]
        history_pool = {item for anchor in seen for item in buyer_pairs.get(anchor, {}) if item not in seen}
        hybrid_pool = priorities.keys() | history_pool
        history_rank = _hybrid_rank(seen, history_pool, {}, popularity, buyer_pairs, len(history), 1, smoothing)
        hybrid_rank = _hybrid_rank(seen, hybrid_pool, priorities, popularity, buyer_pairs, len(history), weight, smoothing)
        constrained_rank = _hybrid_rank(seen, priorities, priorities, popularity, buyer_pairs, len(history), weight, smoothing)
        methods["history_only"][client] = history_pool, history_rank
        methods["B1"][client] = methods["B1_same_pool"][client] = (priorities, catalog_rank)
        methods["B2"][client] = hybrid_pool, hybrid_rank
        methods["B2_same_pool"][client] = priorities, constrained_rank

    cohorts = {}
    b_clients = [client for client in targets if len(history[client]) == 1]
    for cohort, members in (("A", targets), ("B", b_clients)):
        cohorts[cohort] = {}
        for segment in ("all", "B2B", "B2C"):
            clients = sorted(client for client in members if segment == "all" or segments.get(client) == segment)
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
    workbook = read_workbook(path, {"Продажи": SALE_COLUMNS, "Клиенты": CLIENT_COLUMNS})
    sales = _sales_rows(workbook["Продажи"])
    segments = {row["client_id"]: row["client_group"] for row in workbook["Клиенты"]}
    links = tuple(catalog_links)
    validation = _validation(sales, links)
    cohorts, universe, catalog_size = _evaluate(sales, segments, links, validation["B2_parameters"])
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
            "end_to_end_pools": {"B1": "catalog", "B2": "catalog plus distinct-buyer train neighbors"},
            "same_pool_ranking": "B1 and B2 both use the catalog pool. History changes the order only.",
            "catalog_pool_ablation": "Compare history_only and B2 candidate recall to isolate the catalog's contribution.",
            "candidate_recall": "Mean fraction of test targets present in each client's pool.",
            "current_block_visit_fill_rate_pct": 55.6,
            "current_block_visit_period": ["2026-10-21", "2026-11-22"],
        },
        "cohorts": cohorts,
        "train_validation": validation,
    }
