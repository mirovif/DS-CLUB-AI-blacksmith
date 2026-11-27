"""Connect the candidate service to the team ranker without changing either entry point."""

from collections.abc import Iterable
from functools import lru_cache
from types import MappingProxyType

from softline.ranking import purchase_neighbors, rank_candidates

from . import CandidateService, Context, Neighbor, TEXT_SOURCE
from .catalog import CatalogSnapshot
from .sequential import CO_PURCHASE, LIMIT, hybrid_item_order
from .text_candidate_experiment import merge_with_text
from .text_search import TfidfIndex

HISTORY_PARAMETERS = MappingProxyType({"history_weight": 1, "smoothing": 10, "sequence_weight": 0})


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


def _top20_retrieval(candidates: list[dict], popularity) -> list[dict]:
    by_item = {candidate["item_id"]: candidate for candidate in candidates}
    historical = hybrid_item_order(candidates, popularity)
    text_scores = {
        item: max(signal["score"] for signal in row["text_signals"])
        for item, row in by_item.items() if row["text_signals"]
    }
    text = sorted(text_scores, key=lambda item: (-text_scores[item], item))
    ordered = merge_with_text(historical, text)
    selected = set(ordered)
    # Keep eligible non-retrieval rules when using the adapter outside this measurement.
    ordered += [item for item in by_item if item not in selected and item not in historical and item not in text_scores]
    return [by_item[item] for item in ordered[:LIMIT]]


def _storefront_card(candidate: dict) -> dict:
    """Expose approved facts in the shape consumed by softline.explanations.explain."""
    currency = candidate["currency"]
    amount = candidate["amount"]
    return candidate | {
        "version": candidate["snapshot_id"],
        "fact": candidate["evidence"][0]["fact"],
        "amount": float(amount),
        "amount_decimal": amount,
        "currency": "RUB" if currency == "RUR" else currency,
        "feed_currency": currency,
    }


def build_and_rank(service: CandidateService, context: Context, neighbors: Iterable[Neighbor],
                   snapshot: CatalogSnapshot, mode: str, *, as_of, purchase_index=None,
                   limit_retrieval: bool = False) -> dict:
    """Run admission, optionally cap historical offline retrieval, then rank it once."""
    result = service.build_candidates(context, neighbors, snapshot, mode, as_of=as_of)
    pool = result["candidates"]
    if limit_retrieval:
        if mode != "backtest":
            raise ValueError("The retrieval limit is defined for the historical experiment only")
        pool = _top20_retrieval(pool, purchase_index.popularity if purchase_index is not None else {})
    rank_context = {"purchases": [{"item_id": item} for item in context.history]}
    ranked = rank_candidates(rank_context, pool, purchase_index,
                             **(HISTORY_PARAMETERS if mode == "backtest" else {}))
    cards = [_storefront_card(row) for row in ranked] if mode == "demo" else ranked
    return result | {"ranker_pool": pool, "cards": cards}
