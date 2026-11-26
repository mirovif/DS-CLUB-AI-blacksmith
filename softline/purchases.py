"""Normalize the organizer's v5 workbook and build purchase signals as of a week."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import combinations

from .xlsx import read_workbook


SALE_COLUMNS = ("order_id", "client_id", "order_week", "item_id", "sku", "item_name", "product_group")
PROFILE_COLUMNS = ("client_id", "client_group")
PROFILE_OPTIONAL = ("client_type", "industry", "segment", "lk_access")
SEQUENCE_WEEKS = 8


def _normalize_sales(rows):
    for row in rows:
        row = {key: value.strip() for key, value in row.items()}
        if not all(row[key] for key in SALE_COLUMNS[:4]):
            raise ValueError("XLSX sale is missing an order, client, week, or item ID")
        row["order_week"] = date.fromisoformat(row["order_week"]).isoformat()
        row["product_group"] = row["product_group"] or row["item_id"]
        yield row


def load_sales(path):
    """Retain raw sale rows and the SKU, name, and group needed for catalog joins."""
    return list(_normalize_sales(read_workbook(path, {"Продажи": SALE_COLUMNS})["Продажи"]))


@dataclass
class PurchaseData:
    sales: list
    profiles: dict
    items: dict


def load_purchase_data(path):
    """Load full profiles and an item dictionary with observed names and SKU."""
    workbook = read_workbook(
        path, {"Продажи": SALE_COLUMNS, "Клиенты": PROFILE_COLUMNS},
        optional_columns={"Клиенты": PROFILE_OPTIONAL},
    )
    sales = list(_normalize_sales(workbook["Продажи"]))
    profiles = {}
    for row in workbook["Клиенты"]:
        profile = {key: value.strip() or None for key, value in row.items()}
        client = profile["client_id"]
        if not client or profile["client_group"] not in {"B2B", "B2C"}:
            raise ValueError("XLSX profile needs a client ID and a B2B/B2C group")
        if profiles.setdefault(client, profile) != profile:
            raise ValueError(f"Conflicting XLSX profiles for client {client}")

    items, owners = {}, {}
    for row in sales:
        client, item = row["client_id"], row["item_id"]
        if client not in profiles:
            raise ValueError(f"XLSX sale refers to missing client {client}")
        basket = row["order_id"], row["order_week"]
        if owners.setdefault(basket, client) != client:
            raise ValueError(f"XLSX basket {basket} has more than one client")
        group, sku = row["product_group"], row["sku"] or None
        product = items.setdefault(item, {"item_id": item, "sku": sku, "product_group": group, "names": set()})
        if product["product_group"] != group or (sku and product["sku"] and product["sku"] != sku):
            raise ValueError(f"Conflicting XLSX product attributes for item {item}")
        if sku:
            product["sku"] = sku
        if row["item_name"]:
            product["names"].add(row["item_name"])
    for product in items.values():
        product["names"] = sorted(product["names"])
    return PurchaseData(sales, profiles, items)


def _pair_counts(item_sets):
    counts = defaultdict(Counter)
    for items in item_sets:
        for left, right in combinations(items, 2):
            counts[left][right] += 1
            counts[right][left] += 1
    return dict(counts)


@dataclass
class PurchaseIndex:
    history: dict
    baskets: dict
    popularity: Counter
    basket_pairs: dict
    buyer_pairs: dict
    mature_buyers: Counter
    later_pairs: dict

    @classmethod
    def from_sales(cls, sales, train_end):
        """Count at most one directed transition per buyer for each pair."""
        cutoff = date.fromisoformat(train_end)
        horizon = timedelta(weeks=SEQUENCE_WEEKS)
        first_weeks, baskets = defaultdict(dict), defaultdict(set)
        for row in sales:
            week = row["order_week"]
            if week <= train_end:
                item = row["item_id"]
                baskets[(row["order_id"], week)].add(item)
                first = first_weeks[row["client_id"]]
                first[item] = min(first.get(item, week), week)

        history = {client: set(first) for client, first in first_weeks.items()}
        popularity = Counter(item for items in history.values() for item in items)
        mature_buyers, later_pairs = Counter(), defaultdict(Counter)
        for first in first_weeks.values():
            ordered = sorted((date.fromisoformat(week), item) for item, week in first.items())
            for position, (week, anchor) in enumerate(ordered):
                end = week + horizon
                if end > cutoff:
                    break
                mature_buyers[anchor] += 1
                for later_week, item in ordered[position + 1:]:
                    if later_week > end:
                        break
                    if later_week > week:
                        later_pairs[anchor][item] += 1
        return cls(history, dict(baskets), popularity, _pair_counts(baskets.values()),
                   _pair_counts(history.values()), mature_buyers, dict(later_pairs))

    def neighbors(self, seen):
        return {item for anchor in seen for item in self.buyer_pairs.get(anchor, ())} - seen


def summarize_data(data, index, train_end, test_start):
    """Return aggregate diagnostics without client or order identifiers."""
    sales = data.sales
    all_baskets = {(row["order_id"], row["order_week"]) for row in sales}
    counts = Counter(len(items) for items in index.history.values())
    profiles_by_group = {}
    for group in ("B2B", "B2C"):
        profiles = [profile for profile in data.profiles.values() if profile["client_group"] == group]
        profiles_by_group[group] = {
            "profiles": len(profiles),
            "known_industry": sum(profile["industry"] is not None for profile in profiles),
            "known_segment": sum(profile["segment"] is not None for profile in profiles),
        }
    weeks = [row["order_week"] for row in sales]
    return {
        "sales_rows": len(sales),
        "train_rows": sum(week <= train_end for week in weeks),
        "test_rows": sum(week >= test_start for week in weeks),
        "first_week": min(weeks, default=None),
        "last_week": max(weeks, default=None),
        "profiles": len(data.profiles),
        "profiles_by_group": profiles_by_group,
        "baskets": len(all_baskets),
        "train_baskets": len(index.baskets),
        "duplicate_basket_item_rows": len(sales) - len({
            (row["order_id"], row["order_week"], row["item_id"]) for row in sales
        }),
        "items": len(data.items),
        "items_without_sku": sum(item["sku"] is None for item in data.items.values()),
        "product_groups": len({item["product_group"] for item in data.items.values()}),
        "train_items": len(index.popularity),
        "train_clients": len(index.history),
        "train_clients_by_distinct_items": {
            "one": counts[1], "two": counts[2], "three_or_more": sum(n for k, n in counts.items() if k >= 3),
        },
        "train_basket_pairs": sum(map(len, index.basket_pairs.values())) // 2,
        "train_buyer_pairs": sum(map(len, index.buyer_pairs.values())) // 2,
        "train_later_pairs": sum(map(len, index.later_pairs.values())),
    }
