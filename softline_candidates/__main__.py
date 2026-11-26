"""Local walkthrough with real catalog data and a synthetic recommendation request."""
import argparse
from collections import defaultdict
from dataclasses import asdict, replace
from datetime import datetime
import json
from pathlib import Path

from openpyxl import load_workbook

from . import CandidateService, Context, Neighbor, TRAIN_END
from .catalog import CatalogSnapshot, FEED_URL, SalesItem
from .rules import CATALOG_RULES, CSP_WORKSTATION_NAMES


def read_v5_sales(book) -> tuple[list[SalesItem], set[str], dict[str, set[str]]]:
    rows = book["Продажи"].values
    if next(rows) != ("order_id", "client_id", "order_week", "item_id", "sku", "item_name", "product_group"):
        raise ValueError("Expected the v5 sales schema")
    metadata = {}
    names = defaultdict(set)
    train_names = defaultdict(set)
    histories = defaultdict(set)
    for _, client_id, week, item_id, sku, name, product_group in rows:
        identity = (sku or "", product_group)
        if identity != metadata.setdefault(item_id, identity):
            raise ValueError(f"Inconsistent SKU or group for {item_id}")
        if name:
            names[item_id].add(name)
        if week <= TRAIN_END.isoformat():
            train_names[item_id].add(name or "")
            histories[client_id].add(item_id)
    items = []
    for item_id, (sku, product_group) in metadata.items():
        labels = sorted(train_names.get(item_id, names[item_id]) - {""})
        items.append(SalesItem(item_id, sku, labels[0] if labels else "", product_group,
                               aliases=tuple(labels[1:])))
    return items, set(train_names), histories


def read_v5(path: Path) -> tuple[list[SalesItem], set[str], Context]:
    book = load_workbook(path, read_only=True)
    try:
        items, train_ids, histories = read_v5_sales(book)
        sample_anchors = {item.item_id for item in items if item.item_id in train_ids
                          and CSP_WORKSTATION_NAMES[0] in item.names()}
        for client_id, group, client_type, industry, segment, _ in book["Клиенты"].iter_rows(
            min_row=2, values_only=True
        ):
            history = histories.get(client_id, set())
            if group == "B2B" and client_type == "ЮЛ" and len(history) == 1 and history <= sample_anchors:
                context = Context(tuple(history), group, client_type, industry=industry, segment=segment)
                return items, train_ids, context
        raise ValueError("No B2B customer with a single CSP workstation purchase in train")
    finally:
        book.close()


def fixture(context: Context, snapshot: CatalogSnapshot, train_ids: set[str]):
    """Simulate the ML inputs and the workstation attributes absent from the workbook."""
    anchor, = context.history
    context = replace(context, anchor_attributes={anchor: {
        "csp_release": "5.0 R3", "platform": "Windows", "signature_key_mode": "non_exportable",
        "usb_connector": "USB-C", "token_certification": "ФСБ",
    }})
    other_ids = sorted(train_ids - {anchor})
    unavailable = next(item_id for item_id in other_ids
                       if (offer_id := snapshot.matches[item_id].offer_id)
                       and snapshot.offers[offer_id].available is False)
    missing = next(item_id for item_id in other_ids if not snapshot.matches[item_id].options)
    relation_unknown = next(item_id for item_id in other_ids
                            if (offer_id := snapshot.matches[item_id].offer_id)
                            and (offer := snapshot.offers[offer_id]).available
                            and offer.amount and not CandidateService._buyer_error(offer, context))
    ids = (anchor, unavailable, missing, relation_unknown, "SYNTHETIC-NOT-IN-SALES")
    neighbors = [Neighbor(anchor, item_id, float(len(ids) - i), "synthetic_co_purchase")
                 for i, item_id in enumerate(ids)]
    return context, neighbors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--as-of", type=datetime.fromisoformat, required=True, help="ISO timestamp with timezone")
    parser.add_argument("--mode", choices=("backtest", "demo", "both"), default="both")
    parser.add_argument("--match-report", type=Path, help="Optional new local JSON report for the closed team")
    args = parser.parse_args()
    items, train_ids, context = read_v5(args.workbook)
    snapshot = CatalogSnapshot(args.feed, items, source_url=FEED_URL)
    context, neighbors = fixture(context, snapshot, train_ids)
    service = CandidateService(CATALOG_RULES)
    if args.match_report:
        with args.match_report.open("x", encoding="utf-8") as out:
            json.dump({
                "snapshot_id": snapshot.snapshot_id,
                "snapshot_at": snapshot.snapshot_at.isoformat(),
                "counts": snapshot.match_counts(),
                "items": {item_id: asdict(match) for item_id, match in snapshot.matches.items()},
            }, out, ensure_ascii=False, indent=2)

    modes = ("backtest", "demo") if args.mode == "both" else (args.mode,)
    results = {mode: service.build_candidates(context, neighbors, snapshot, mode, as_of=args.as_of)
               for mode in modes}
    fresh = [offer for offer in snapshot.offers.values()
             if offer.available is True and offer.amount and offer.currency in snapshot.currencies]
    print(json.dumps({
        "input": "v5 train history and v5 profile; synthetic workstation attributes and neighbors; local snapshot",
        "history_size": len(context.history),
        "sales_universe": len(items),
        "matches": snapshot.match_counts(),
        "offers": len(snapshot.offers),
        "available_with_valid_price": len(fresh),
        "demo": results.get("demo"),
        "backtest": results.get("backtest"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
