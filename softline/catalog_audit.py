"""Audit curated public catalog relations against a local feed and sales IDs."""

from hashlib import file_digest
import json
from pathlib import Path

from .backtest import load_sales
from .catalog import CatalogIndex, read_feed


UNSPECIFIED_USER_LABELS = {"", "не определено", "не указано"}
CURRENT_COMMERCE_ONLY = {"offer_absent", "unavailable", "missing_price_or_currency"}
REPORT_OFFER_FIELDS = (
    "offer_id", "name", "vendor_code", "vendor", "term", "available", "amount",
    "currency", "source_url", "user_label", "organization_types", "organization_label",
)


def _normalized(value):
    return " ".join(str(value or "").casefold().translate(str.maketrans("", "", '\"«»')).split())


def _matching_fields(row, expected):
    return bool(expected) and all(_normalized(row.get(field)) == _normalized(value) for field, value in expected.items())


def _history_ids(sales, selectors):
    return sorted({row["item_id"] for row in sales if any(_matching_fields(row, selector) for selector in selectors)})


def _snapshot_metadata(path):
    sidecar = path.with_name(path.name + ".meta.json")
    if not sidecar.exists():
        return {}
    metadata = json.loads(sidecar.read_text(encoding="utf-8"))
    expected = metadata.get("sha256")
    if not expected:
        raise ValueError("Catalog snapshot metadata has no SHA-256 digest")
    with path.open("rb") as source:
        actual = file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("Catalog snapshot SHA-256 differs from its metadata")
    return metadata


def _find_offers(path, ids):
    date = None
    count = 0
    selected = []
    for offer in read_feed(path):
        count += 1
        date = offer["catalog_date"]
        if offer["offer_id"] in ids:
            selected.append(offer)
    return CatalogIndex(selected), date, count


def _offer_findings(index, target):
    offer_id = str(target["offer_id"])
    match = index.match({"offer_id": offer_id})
    result = {key: target[key] for key in ("offer_id", "terms_source_url")}
    result.update({"offer": None, "offer_status": "suppressed", "eligible_organization_types": [], "reasons": []})
    declared = set(target["organization_types"])
    if not declared:
        result["reasons"].append("organization_scope_unconfirmed")
    if match["status"] != "matched":
        result["reasons"].append("ambiguous_offer" if match["status"] == "ambiguous" else "offer_absent")
        return result

    offer = index.get(offer_id)
    result["offer"] = {field: offer[field] for field in REPORT_OFFER_FIELDS}
    if "platform" in target:
        result["platform"] = target["platform"]
    if not _matching_fields(offer, target["expected_feed"]):
        result["reasons"].append("offer_identity_mismatch")
    if not offer["available"]:
        result["reasons"].append("unavailable")
    if offer["amount"] is None or not offer["currency"]:
        result["reasons"].append("missing_price_or_currency")

    feed_scope = set(offer["organization_types"])
    if declared and feed_scope and not declared & feed_scope:
        result["reasons"].append("organization_scope_conflict")
    elif not feed_scope and _normalized(offer["user_label"]) not in UNSPECIFIED_USER_LABELS:
        result["reasons"].append("organization_scope_unparsed")
    else:
        result["eligible_organization_types"] = sorted(declared & feed_scope if feed_scope else declared)

    if not result["reasons"]:
        result["offer_status"] = "verified"
    return result


def _backtest_status(finding, anchors, historical_items, required_context):
    if set(finding["reasons"]) - CURRENT_COMMERCE_ONLY:
        return "offer_suppressed"
    if not anchors:
        return "anchor_not_in_sales"
    if required_context:
        return "anchor_context_unavailable_in_v5"
    if not historical_items:
        return "target_not_in_sales"
    if len(historical_items) > 1:
        return "target_ambiguous_in_sales"
    if all(anchor == historical_items[0] for anchor in anchors):
        return "same_historical_item"
    return "current_catalog_link"


def audit_catalog(xlsx_path, snapshot_path, manifest_path):
    """Check public evidence locally and return descriptive current links for v5."""
    snapshot_path = Path(snapshot_path)
    metadata = _snapshot_metadata(snapshot_path)
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
    relations = manifest["relations"]
    tracked_ids = {str(target["offer_id"]) for relation in relations for target in relation["targets"]}
    index, catalog_date, count = _find_offers(snapshot_path, tracked_ids)
    sales = load_sales(xlsx_path)
    report = {
        "catalog_snapshot": {**metadata, "catalog_date": catalog_date, "offers_scanned": count},
        "relations": [],
        "catalog_links": [],
    }
    for relation in relations:
        anchors = _history_ids(sales, relation["anchors"])
        required_context = relation.get("required_anchor_context", {})
        row = {
            key: relation[key]
            for key in ("id", "label", "relation_type", "fact", "source_checked_at", "sources")
        }
        row.update({"anchor_count_in_v5": len(anchors), "required_anchor_context": required_context, "targets": []})
        report["relations"].append(row)
        for target in relation["targets"]:
            finding = _offer_findings(index, target)
            historical_items = _history_ids(sales, target["historical_items"])
            finding["target_count_in_v5"] = len(historical_items)
            finding["backtest_status"] = _backtest_status(finding, anchors, historical_items, required_context)
            row["targets"].append(finding)
            if finding["backtest_status"] == "current_catalog_link":
                item_id = historical_items[0]
                report["catalog_links"].extend({
                    "anchor_item_id": anchor,
                    "item_id": item_id,
                    "priority": relation["priority"],
                    "checked_at": metadata.get("checked_at"),
                    "source_checked_at": relation["source_checked_at"],
                } for anchor in anchors if anchor != item_id)
    return report
