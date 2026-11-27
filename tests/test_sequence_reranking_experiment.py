import unittest

from softline_candidates.sequence_reranking_experiment import (
    BONUS_WEIGHT,
    TEXT_WEIGHT,
    order_with_sequence,
    sequence_support,
)
from softline_candidates.text_reranking import RankFeature, rank_with_text


class SequenceRerankingTest(unittest.TestCase):
    def test_reads_only_supported_directed_pairs_and_takes_maximum_over_anchors(self):
        pool = [
            {"item_id": "a", "historical_signals": [
                {"source": "co_purchase", "score": 60},
                {"source": "sequential_purchase", "score": 2},
                {"source": "sequential_purchase", "score": 5},
            ]},
            {"item_id": "b", "historical_signals": [
                {"source": "sequential_purchase", "score": 1},
            ]},
        ]
        self.assertEqual(sequence_support(pool), {"a": 5, "b": 0})

    def test_bonus_is_additive_normalized_and_preserves_control_at_zero(self):
        features = [
            RankFeature("a", None, 0, 0.76, 0.20),
            RankFeature("b", None, 0, 0.77, 0),
            RankFeature("c", None, 0, 0.76, 0),
        ]
        control = rank_with_text(features, TEXT_WEIGHT)
        self.assertEqual(control, ["a", "b", "c"])
        support = {"a": 0, "b": 10, "c": 4}
        self.assertEqual(order_with_sequence(features, support, 0.0), control)
        self.assertEqual(order_with_sequence(features, {}, BONUS_WEIGHT), control)
        self.assertEqual(order_with_sequence(features, support, BONUS_WEIGHT), ["b", "a", "c"])
