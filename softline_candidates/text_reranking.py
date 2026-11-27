"""Shared historical and TF-IDF ranking score validated on the March holdout."""

from dataclasses import dataclass
from types import MappingProxyType

from softline.ranking import _history_score

HISTORY_PARAMETERS = MappingProxyType({"history_weight": 1, "smoothing": 10, "sequence_weight": 0})


@dataclass(frozen=True)
class RankFeature:
    item_id: str
    offer_id: str | None
    priority: float
    history: float
    text: float


def ranking_features(context, pool, index) -> list[RankFeature]:
    if HISTORY_PARAMETERS["history_weight"] != 1:
        raise ValueError("Text reranking assumes the historical scoring policy")
    history = {row["item_id"]: _history_score(
        index, context.history, row["item_id"],
        HISTORY_PARAMETERS["smoothing"], HISTORY_PARAMETERS["sequence_weight"],
    ) for row in pool}
    scale = max(history.values(), default=0) or 1
    features = []
    for row in pool:
        item = row["item_id"]
        best_cosine = max((signal["score"] for signal in row["text_signals"]), default=0.0)
        text = min(1.0, max(0.0, best_cosine))
        features.append(RankFeature(item, row["offer_id"], row.get("priority", 0), history[item] / scale, text))
    return features


def rank_with_text(features: list[RankFeature], weight: float) -> list[str]:
    ordered = sorted(features, key=lambda row: (
        -(row.history + weight * row.text), -row.priority,
        str(row.offer_id or row.item_id), str(row.item_id or ""),
    ))
    return [row.item_id for row in ordered]
