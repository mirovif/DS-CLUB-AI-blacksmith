"""Order already-admitted candidates using catalog and train purchase signals."""

from math import isfinite

from .purchases import SEQUENCE_WEEKS


TOP_K = 3


def _history_score(index, seen, item, smoothing, sequence_weight):
    if index is None or not index.history or item is None:
        return 0.0
    prior = index.popularity[item] / len(index.history)
    scores = []
    for anchor in seen:
        co_buyers = index.buyer_pairs.get(anchor, {}).get(item, 0)
        buyer_score = (co_buyers + smoothing * prior) / (index.popularity[anchor] + smoothing)
        mature = index.mature_buyers[anchor]
        if mature and sequence_weight:
            later = index.later_pairs.get(anchor, {}).get(item, 0)
            later_score = (later + smoothing * prior) / (mature + smoothing)
            buyer_score = (1 - sequence_weight) * buyer_score + sequence_weight * later_score
        scores.append(buyer_score)
    return max(scores, default=0.0)


def purchase_neighbors(index, seen):
    """Expose historical candidate IDs and per-anchor support to catalog matching."""
    seen = set(seen)
    neighbors = []
    for item in sorted(index.neighbors(seen)):
        evidence = []
        for anchor in sorted(seen):
            buyers = index.buyer_pairs.get(anchor, {}).get(item, 0)
            if buyers:
                evidence.append({
                    "anchor_item_id": anchor,
                    "shared_buyers": buyers,
                    "shared_baskets": index.basket_pairs.get(anchor, {}).get(item, 0),
                    "later_buyers": index.later_pairs.get(anchor, {}).get(item, 0),
                    "mature_anchor_buyers": index.mature_buyers[anchor],
                    "sequence_weeks": SEQUENCE_WEEKS,
                })
        neighbors.append({
            "item_id": item,
            "anchor_item_ids": [entry["anchor_item_id"] for entry in evidence],
            "relation_type": "purchase_association",
            "evidence": evidence,
        })
    return neighbors


def rank_candidates(context, candidates, purchase_index=None, *,
                    history_weight=0, smoothing=2, sequence_weight=0):
    """Return up to three unique candidates, preserving their evidence fields.

    context follows the storefront profile shape: purchases contain item_id.
    candidates have item_id and/or offer_id and an optional catalog priority.
    Commercial eligibility and technical compatibility are decided upstream.
    """
    if not 0 <= history_weight <= 1 or not 0 <= sequence_weight <= 1:
        raise ValueError("Ranking weights must be in [0, 1]")
    if not isfinite(smoothing) or smoothing <= 0:
        raise ValueError("Ranking smoothing must be finite and positive")
    seen = {p["item_id"] for p in context.get("purchases", ()) if p.get("item_id")}
    eligible = []
    for candidate in candidates:
        item, offer = candidate.get("item_id"), candidate.get("offer_id")
        if (not item and not offer) or item in seen:
            continue
        priority = candidate.get("priority", 0)
        if not isfinite(priority) or priority < 0:
            raise ValueError("Catalog priority must be finite and nonnegative")
        eligible.append((candidate, priority))

    scale = max(1, max((priority for _, priority in eligible), default=0))

    def sort_key(entry):
        candidate, priority = entry
        item, offer = candidate.get("item_id"), candidate.get("offer_id")
        history = _history_score(purchase_index, seen, item, smoothing, sequence_weight) if history_weight else 0
        score = history_weight * history + (1 - history_weight) * priority / scale
        return -score, -priority, str(offer or item), str(item or "")

    ranked, items, offers = [], set(), set()
    for candidate, _ in sorted(eligible, key=sort_key):
        item, offer = candidate.get("item_id"), candidate.get("offer_id")
        if item in items or offer in offers:
            continue
        ranked.append(candidate)
        if item:
            items.add(item)
        if offer:
            offers.add(offer)
        if len(ranked) == TOP_K:
            break
    return ranked
