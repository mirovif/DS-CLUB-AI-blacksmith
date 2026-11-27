"""Connect the candidate service to the team ranker without changing either entry point."""

from collections import defaultdict, deque
from collections.abc import Iterable
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite

from softline.ranking import TOP_K, purchase_neighbors, rank_candidates

from . import CandidateService, Context, Neighbor, TEXT_SOURCE
from .catalog import CatalogSnapshot
from .sequential import CO_PURCHASE, LIMIT, SequentialIndex, fit_sequential, hybrid_item_order
from .text_reranking import HISTORY_PARAMETERS, rank_with_text, ranking_features
from .text_search import TfidfIndex


HISTORICAL_SLOTS = 3


def basket_neighbors(index, history) -> list[Neighbor]:
    """Adapt Sergey's per-anchor basket counts to the candidate service."""
    return [
        Neighbor(fact["anchor_item_id"], item["item_id"], fact["shared_baskets"], CO_PURCHASE)
        for item in purchase_neighbors(index, history)
        for fact in item["evidence"] if fact["shared_baskets"] > 0
    ]


class TitleNeighbors:
    def __init__(self, titles: dict[str, str]):
        self.titles = {key: title for key, title in titles.items() if title.strip()}
        corpus = TfidfIndex(self.titles)
        self.scores = lru_cache(maxsize=len(self.titles))(corpus.scores)

    def neighbors(self, history: tuple[str, ...]) -> list[Neighbor]:
        owned = set(history)
        per_anchor = {anchor: self.scores(self.titles[anchor])
                      for anchor in sorted(owned & self.titles.keys())}
        maxima = {}
        for scores in per_anchor.values():
            for item, score in scores.items():
                if item not in owned:
                    maxima[item] = max(maxima.get(item, 0), score)
        selected = sorted(maxima, key=lambda item: (-maxima[item], item))[:LIMIT]
        return [Neighbor(anchor, item, scores[item], TEXT_SOURCE)
                for item in selected for anchor, scores in per_anchor.items() if item in scores]


def fit_retrieval_sources(sales, cutoff: str) -> tuple[SequentialIndex, TitleNeighbors]:
    """Build reusable weekly transition and title TF-IDF indexes through an ISO date."""
    weeks_by_client = defaultdict(lambda: defaultdict(set))
    titles = {}
    for row in sales:
        if row["order_week"] <= cutoff:
            item = row["item_id"]
            week = datetime.fromisoformat(row["order_week"]).date()
            weeks_by_client[row["client_id"]][week].add(item)
            titles.setdefault(item, row["item_name"])
    return fit_sequential(weeks_by_client, datetime.fromisoformat(cutoff).date()), TitleNeighbors(titles)


def merge_with_text(history: tuple[str, ...], text: list[str], *,
                    historical_slots: int = HISTORICAL_SLOTS, limit: int | None = LIMIT) -> list[str]:
    """Alternate unique IDs with the given history quota and an optional total limit."""
    if historical_slots < 1 or (limit is not None and limit < 0):
        raise ValueError("Invalid retrieval quota or limit")
    streams = deque(((iter(history), historical_slots), (iter(text), 1)))
    selected = []
    seen = set()
    while streams and (limit is None or len(selected) < limit):
        stream, quota = streams.popleft()
        added = 0
        for item in stream:
            if item in seen:
                continue
            seen.add(item)
            selected.append(item)
            added += 1
            if added == quota or len(selected) == limit:
                streams.append((stream, quota))
                break
    return selected


def assemble_retrieval_pool(candidates: list[dict], popularity, *,
                            historical_slots: int = HISTORICAL_SLOTS, limit: int | None = LIMIT,
                            identity: str = "item_id") -> list[dict]:
    """Assemble the admitted pool, using the offer ID for storefront candidates."""
    by_id = {candidate[identity]: candidate for candidate in candidates}
    if identity == "offer_id":
        popularity = {key: popularity.get(row["item_id"], 0) for key, row in by_id.items()}
    historical = hybrid_item_order(candidates, popularity, identity=identity)
    text_scores = {
        item: max(signal["score"] for signal in row["text_signals"])
        for item, row in by_id.items() if row["text_signals"]
    }
    text = sorted(text_scores, key=lambda item: (-text_scores[item], item))
    ordered = merge_with_text(historical, text, historical_slots=historical_slots, limit=limit)
    selected = set(ordered)
    # Keep eligible non-retrieval rules when using the adapter outside this measurement.
    ordered += [item for item in by_id if item not in selected and item not in historical and item not in text_scores]
    return [by_id[item] for item in ordered[:limit]]


def storefront_card(candidate: dict) -> dict:
    """Expose approved facts in the shape consumed by softline.explanations.explain."""
    currency = candidate["currency"]
    amount = candidate["amount"]
    evidence = sorted(candidate["evidence"], key=lambda fact: (-fact.get("priority", 0), fact["evidence_id"]))
    primary = evidence[0]
    version_data = (candidate["snapshot_id"], amount, currency, evidence)
    version = sha256(json.dumps(version_data, sort_keys=True).encode()).hexdigest()
    return candidate | {
        "version": version,
        "evidence": evidence,
        "fact": primary["fact"],
        "source_url": primary["source_url"],
        "relation_type": primary["relation_type"],
        "amount": float(amount),
        "amount_decimal": amount,
        "currency": "RUB" if currency == "RUR" else currency,
        "feed_currency": currency,
    }


def rank_admitted(context: Context, pool: list[dict], mode: str, purchase_index=None, *,
                  text_weight: float = 0.0) -> list[dict]:
    """Rank the admitted historical pool or render the eligible demo offers."""
    if not isfinite(text_weight) or not 0 <= text_weight <= 1:
        raise ValueError("text_weight must be finite and in [0, 1]")
    if mode == "backtest" and text_weight and any(row["text_signals"] for row in pool):
        by_item = {row["item_id"]: row for row in pool}
        features = ranking_features(context, pool, purchase_index)
        return [by_item[item] for item in rank_with_text(features, text_weight)[:TOP_K]]
    rank_context = {"purchases": [{"item_id": item} for item in context.history]}
    if mode == "demo":
        pool = [row | {"priority": max(fact.get("priority", 0) for fact in row["evidence"])} for row in pool]
    ranked = rank_candidates(rank_context, pool, purchase_index,
                             **(HISTORY_PARAMETERS if mode == "backtest" else {}))
    return [storefront_card(row) for row in ranked] if mode == "demo" else ranked


def build_and_rank(service: CandidateService, context: Context, neighbors: Iterable[Neighbor],
                   snapshot: CatalogSnapshot, mode: str, *, as_of, purchase_index=None,
                   limit_retrieval: bool = False, text_weight: float = 0.0) -> dict:
    """Admit candidates, assemble the pool, and optionally add a historical TF-IDF bonus."""
    result = service.build_candidates(context, neighbors, snapshot, mode, as_of=as_of)
    pool = result["candidates"]
    if limit_retrieval:
        popularity = purchase_index.popularity if purchase_index is not None else {}
        identity = "offer_id" if mode == "demo" else "item_id"
        pool = assemble_retrieval_pool(pool, popularity, identity=identity)
    cards = rank_admitted(context, pool, mode, purchase_index, text_weight=text_weight)
    return result | {"ranker_pool": pool, "cards": cards}
