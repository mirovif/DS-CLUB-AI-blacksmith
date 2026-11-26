"""Deterministic catalog recommendations for the storefront."""

from collections import defaultdict
from datetime import datetime
from math import isfinite
import re
from urllib.parse import urlsplit


ORGANIZATION_TYPES = {"legal_entity", "sole_proprietor", "individual"}
DEPENDENT_RELATIONS = {"dependent_addon", "compatibility", "compatible_addon"}


def _timestamp(value):
    if not isinstance(value, str):
        return False
    try:
        datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def _source(url):
    if isinstance(url, str) and url:
        if re.fullmatch(r"/evidence/[a-z0-9-]+", url):
            return url
        try:
            parts = urlsplit(url)
            if parts.scheme in {"https", "http"} and parts.hostname:
                return url
        except ValueError:
            pass
    return ""


def _number(value):
    return type(value) is int or (type(value) is float and isfinite(value))


def _offer_reason(offer, profile, purchases, ambiguous):
    if offer is None:
        return "missing_offer"
    if ambiguous:
        return "ambiguous_offer"
    if str(offer.get("item_id")) in purchases:
        return "already_purchased"
    if offer.get("available") is not True:
        return "unavailable"
    organization_type = profile.get("organization_type")
    allowed = offer.get("organization_types")
    if organization_type not in ORGANIZATION_TYPES or not isinstance(allowed, list):
        return "unknown_applicability"
    allowed = ORGANIZATION_TYPES.intersection(value for value in allowed if isinstance(value, str))
    if not allowed:
        return "unknown_applicability"
    if organization_type not in allowed:
        return "wrong_organization_type"
    if "organization_label" in offer:
        required = _normalized(offer["organization_label"])
        actual = _normalized(profile.get("organization_label"))
        if not required or not actual or required == "не определено":
            return "unknown_applicability"
        if required != actual:
            return "wrong_organization_type"
    amount, currency = offer.get("amount"), offer.get("currency")
    if not _number(amount) or amount <= 0 or not re.fullmatch("[A-Z]{3}", str(currency)):
        return "invalid_price"
    if not _timestamp(offer.get("checked_at")) or not offer.get("version"):
        return "missing_offer_snapshot"
    return None


def _normalized(value):
    return " ".join(value.casefold().split()) if isinstance(value, str) else ""


def _compatibility_reason(relation, purchase):
    release, platform = map(_normalized, (relation.get("required_release"), relation.get("required_platform")))
    if relation.get("relation_type") in DEPENDENT_RELATIONS and not (release and platform):
        return "unknown_compatibility"
    actual_release, actual_platform = map(_normalized, (purchase.get("release"), purchase.get("platform")))
    if (release and not actual_release) or (platform and not actual_platform):
        return "unknown_compatibility"
    if release and actual_release != release:
        return "incompatible_release"
    if platform and actual_platform != platform:
        return "incompatible_platform"
    return None


def _relation_reason(relation, purchases):
    if (not _normalized(relation.get("fact")) or not _normalized(relation.get("relation_type"))
            or not _source(relation.get("source_url")) or not _timestamp(relation.get("checked_at"))
            or not _number(relation.get("priority"))):
        return "missing_evidence"
    reasons = {_compatibility_reason(relation, purchase) for purchase in purchases}
    for reason in (None, "unknown_compatibility", "incompatible_release", "incompatible_platform"):
        if reason in reasons:
            return reason


def _relation_order(relation):
    priority = relation.get("priority")
    return (
        -priority if _number(priority) else 0,
        str(relation["anchor_item_id"]),
        str(relation.get("relation_type", "")),
        str(relation.get("source_url", "")),
        str(relation.get("fact", "")),
        str(relation.get("checked_at", "")),
    )


def _ranked_cards(offers, assessments):
    candidates = []
    for offer_id, links in assessments.items():
        verified = [relation for relation, reason in links if reason is None]
        if verified:
            primary = verified[0]
            candidates.append((offer_id, primary, verified))
    candidates.sort(key=lambda candidate: (-candidate[1]["priority"], candidate[0]))

    cards, seen_items, duplicates = [], set(), set()
    for offer_id, primary, verified in candidates:
        offer = offers[offer_id]
        item_id = offer.get("item_id")
        if item_id is not None and str(item_id) in seen_items:
            duplicates.add(offer_id)
            continue
        if item_id is not None:
            seen_items.add(str(item_id))
        if len(cards) < 3:
            cards.append({
                **offer,
                "anchor_item_ids": sorted({str(relation["anchor_item_id"]) for relation in verified}),
                "relation_type": primary["relation_type"],
                "fact": primary["fact"],
                "source_url": primary["source_url"],
            })
    return cards, duplicates


def _build_graph(purchases, offers, assessments, duplicates):
    nodes, edges, rejected = {}, [], []
    for offer_id, links in assessments.items():
        offer_node = f"offer:{offer_id}"
        name = offers.get(offer_id, {}).get("name") or offer_id
        nodes[offer_node] = {"id": offer_node, "label": name, "kind": "offer"}
        reasons = []
        for relation, reason in links:
            if reason is None and offer_id in duplicates:
                reason = "duplicate_item"
            reasons.append(reason)
            anchor = str(relation["anchor_item_id"])
            anchor_node = f"anchor:{anchor}"
            nodes[anchor_node] = {"id": anchor_node, "label": purchases[anchor][0].get("name") or anchor, "kind": "anchor"}
            edge = {
                "from": anchor_node,
                "to": offer_node,
                "label": relation.get("relation_type") or "",
                "source_url": _source(relation.get("source_url")),
                "accepted": reason is None,
            }
            if reason:
                edge["reason_code"] = reason
            else:
                edge.update(fact=relation["fact"], checked_at=relation["checked_at"])
            if edge not in edges:
                edges.append(edge)
        if None not in reasons:
            rejected.append({
                "offer_id": offer_id,
                "name": name,
                "reason_code": "duplicate_item" if offer_id in duplicates else reasons[0],
            })
    return {"nodes": list(nodes.values()), "edges": edges}, rejected


def recommend(profile, offers, relations):
    """Return up to three admissible cards, rejected offers, and their evidence graph."""
    purchases = defaultdict(list)
    for purchase in profile.get("purchases", ()):
        if purchase.get("item_id") is not None:
            purchases[str(purchase["item_id"])].append(purchase)

    offer_index, ambiguous = {}, set()
    for offer in offers:
        if offer.get("offer_id"):
            offer_id = str(offer["offer_id"])
            if offer_index.setdefault(offer_id, offer) != offer:
                ambiguous.add(offer_id)

    grouped = defaultdict(list)
    for relation in relations:
        if str(relation.get("anchor_item_id")) in purchases and relation.get("offer_id"):
            grouped[str(relation["offer_id"])].append(relation)

    assessments = {}
    for offer_id, links in sorted(grouped.items()):
        reason = _offer_reason(offer_index.get(offer_id), profile, purchases, offer_id in ambiguous)
        assessments[offer_id] = [
            (relation, reason or _relation_reason(relation, purchases[str(relation["anchor_item_id"])]))
            for relation in sorted(links, key=_relation_order)
        ]

    cards, duplicates = _ranked_cards(offer_index, assessments)
    graph, rejected = _build_graph(purchases, offer_index, assessments, duplicates)
    return {"cards": cards, "rejected": rejected, "graph": graph}
