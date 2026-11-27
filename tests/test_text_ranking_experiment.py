import unittest

from softline.purchases import PurchaseIndex
from softline_candidates import Context
from softline_candidates.text_ranking_experiment import (
    MODERATE_WEIGHT, RankFeature, Request, complete_control_order, rank_with_text, ranking_features, summarize,
)


class TextRankingExperimentTest(unittest.TestCase):
    def test_zero_weight_preserves_all_positions_and_missing_text_is_zero(self):
        context = Context(("anchor",))
        sales = [
            {"client_id": "u", "order_id": "o", "order_week": "2026-05-04", "item_id": item}
            for item in ("anchor", "associated")
        ]
        index = PurchaseIndex.from_sales(sales, "2026-07-06")
        pool = [
            {"item_id": "other", "offer_id": None, "text_signals": [{"score": 0.2}, {"score": 0.8}]},
            {"item_id": "associated", "offer_id": None, "text_signals": []},
            {"item_id": "another", "offer_id": None, "text_signals": []},
            {"item_id": "fourth", "offer_id": None, "text_signals": []},
        ]
        features = ranking_features(context, pool, index)
        by_item = {row.item_id: row for row in features}
        self.assertEqual(by_item["other"].text, 0.8)
        self.assertEqual((by_item["associated"].history, by_item["associated"].text), (1.0, 0.0))
        self.assertEqual(rank_with_text(features, 0), complete_control_order(context, pool, index))

    def test_metrics_count_the_new_and_displaced_targets_separately(self):
        features = [
            RankFeature("first", None, 0, 1.0, 0),
            RankFeature("second", None, 0, 0.9, 0),
            RankFeature("known", None, 0, 0.8, 0),
            RankFeature("novel", None, 0, 0.7, 1.0),
        ]
        order = {weight: rank_with_text(features, weight) for weight in (0.0, MODERATE_WEIGHT)}
        req = Request({"known", "novel"}, {"g1"}, ("anchor",), order, {row.item_id: row for row in features})
        self.assertEqual(summarize([req], MODERATE_WEIGHT, {"known": "g1", "novel": "g2"}),
                         (1 / 3, 1, 0, 1, 1, 0))


if __name__ == "__main__":
    unittest.main()
