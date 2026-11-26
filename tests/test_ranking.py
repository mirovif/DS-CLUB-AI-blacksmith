import unittest

from softline.purchases import PurchaseIndex
from softline.ranking import purchase_neighbors, rank_candidates


def sale(client, order, week, item):
    return {"client_id": client, "order_id": order, "order_week": week, "item_id": item}


class RankingTests(unittest.TestCase):
    def test_purchase_evidence_counts_distinct_support_and_respects_cutoff(self):
        first = sale("u1", "order", "2026-06-29", "anchor")
        train_rows = [
            first,
            first.copy(),
            sale("u1", "order", "2026-06-29", "in-basket"),
            sale("u1", "order", "2026-07-06", "later"),
            sale("u1", "order", "2026-07-13", "later"),
            sale("u2", "new", "2026-08-10", "anchor"),
            sale("u2", "new", "2026-08-17", "later"),
            sale("u2", "future", "2026-09-07", "future"),
        ]
        index = PurchaseIndex.from_sales(train_rows, "2026-08-31")
        neighbors = {entry["item_id"]: entry["evidence"][0]
                     for entry in purchase_neighbors(index, {"anchor"})}
        self.assertEqual(set(neighbors), {"in-basket", "later"})
        self.assertEqual(neighbors["in-basket"]["shared_baskets"], 1)
        self.assertEqual(neighbors["in-basket"]["later_buyers"], 0)
        self.assertEqual(neighbors["later"]["shared_baskets"], 0)
        self.assertEqual(neighbors["later"]["shared_buyers"], 2)
        self.assertEqual(neighbors["later"]["later_buyers"], 1)
        self.assertEqual(neighbors["later"]["mature_anchor_buyers"], 1)

    def test_admitted_candidates_keep_evidence_variants_and_catalog_only_offers(self):
        context = {"purchases": [{"item_id": "base", "product_group": "family"}]}
        variant = {"item_id": "variant", "offer_id": "variant-1", "priority": 5,
                   "product_group": "family", "evidence": [{"fact": "example"}]}
        catalog_only = {"offer_id": "catalog-only", "priority": 3}
        ranked = rank_candidates(context, [
            {"item_id": "base", "priority": 10},
            variant,
            {"item_id": "variant", "offer_id": "variant-2", "priority": 4},
            catalog_only,
            {"offer_id": "a", "priority": 2},
            {"offer_id": "b", "priority": 2},
        ])
        self.assertEqual(ranked, [variant, catalog_only, {"offer_id": "a", "priority": 2}])
        self.assertEqual(rank_candidates(context, []), [])

    def test_training_history_can_change_order_with_the_same_candidates(self):
        index = PurchaseIndex.from_sales([
            sale("client", "o", "2026-07-06", "anchor"),
            sale("client", "o", "2026-07-06", "complement"),
        ], "2026-08-31")
        context = {"purchases": [{"item_id": "anchor"}]}
        candidates = [{"offer_id": "a", "priority": 1},
                      {"offer_id": "b", "item_id": "complement", "priority": 1}]
        self.assertEqual(rank_candidates(context, candidates, index)[0]["offer_id"], "a")
        self.assertEqual(rank_candidates(context, candidates, index, history_weight=0.5)[0]["offer_id"], "b")
