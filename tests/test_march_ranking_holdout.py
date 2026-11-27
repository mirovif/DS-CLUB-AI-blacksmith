import unittest

from softline.purchases import PurchaseData
from softline_candidates.march_ranking_holdout import paired_bootstrap, prepare_holdout


def sale(week, item_id, title):
    return {"order_id": week, "client_id": "u", "order_week": week, "item_id": item_id,
            "sku": item_id, "item_name": title, "product_group": item_id}


class MarchRankingHoldoutTest(unittest.TestCase):
    def test_pairing_and_seed(self):
        self.assertEqual(paired_bootstrap([0.0, 0.0], draws=30), (0.0, 0.0, 0.0))
        diffs = [1 / 3, 0.0, 1 / 3, -1 / 3]
        first = paired_bootstrap(diffs, draws=80, seed=17)
        self.assertEqual(first, paired_bootstrap(diffs, draws=80, seed=17))
        self.assertAlmostEqual(first[0], 1 / 12)
        self.assertLess(first[1], 0)
        self.assertGreater(first[2], 0)

    def test_builds_indexes_before_cutoff_and_separates_labels(self):
        data = PurchaseData([
            sale("2026-01-19", "anchor", "Training title"),
            sale("2026-03-16", "known", "Other training title"),
            sale("2026-03-23", "anchor", "Later name cannot enter the corpus"),
            sale("2026-05-11", "target", "Validation only"),
            sale("2026-05-18", "after", "Outside validation"),
        ], {"u": {"client_group": "B2B"}}, {})
        labels, snapshot, (index, sequence, text), train_rows, label_rows = prepare_holdout(data)
        self.assertEqual((train_rows, label_rows), (2, 2))
        self.assertEqual(set(snapshot.sales), {"anchor", "known"})
        self.assertEqual(text.titles, {"anchor": "Training title", "known": "Other training title"})
        self.assertEqual(index.history, {"u": {"anchor", "known"}})
        self.assertEqual(sequence.mature_anchors, {"anchor": 1})
        self.assertEqual({row["item_id"] for row in labels.sales}, {"anchor", "target"})


if __name__ == "__main__":
    unittest.main()
