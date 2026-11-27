from datetime import datetime
from unittest.mock import patch
import unittest

from softline.explanations import explain
from softline.purchases import PurchaseIndex
from softline.ranking import rank_candidates

from softline_candidates import CandidateService, Context, Neighbor, TEXT_SOURCE
from softline_candidates.catalog import CatalogSnapshot, SalesItem
from softline_candidates.ranking_adapter import TitleNeighbors, basket_neighbors, build_and_rank, fit_retrieval_sources
from softline_candidates.synthetic_demo import AS_OF, make_example


def sale(client, order, item):
    return {"client_id": client, "order_id": order, "order_week": "2026-05-04", "item_id": item}


class RankingIntegrationTest(unittest.TestCase):
    def test_ranker_sees_entire_external_pool_and_all_signals(self):
        names = ("a", "shared", "late", "lexical", "fourth")
        snapshot = CatalogSnapshot(None, [SalesItem(key, "", key, key) for key in names])
        index = PurchaseIndex.from_sales([
            sale("u1", "basket", "a"), sale("u1", "basket", "shared"), sale("u1", "different", "late"),
        ], "2026-07-06")
        neighbors = basket_neighbors(index, ("a",))
        self.assertEqual(neighbors, [Neighbor("a", "shared", 1, "co_purchase")])
        neighbors.extend([
            Neighbor("a", "shared", 2, "sequential_purchase"), Neighbor("a", "shared", 0.5, TEXT_SOURCE),
            Neighbor("a", "late", 3, "sequential_purchase"), Neighbor("a", "lexical", 0.8, TEXT_SOURCE),
            Neighbor("a", "fourth", 0.2, TEXT_SOURCE), Neighbor("a", "other", 1, TEXT_SOURCE),
        ])
        with patch("softline_candidates.ranking_adapter.rank_candidates", wraps=rank_candidates) as ranker:
            result = build_and_rank(CandidateService(()), Context(("a",)), neighbors, snapshot, "backtest",
                                    as_of=datetime.fromisoformat("2026-07-13T00:00:00+03:00"),
                                    purchase_index=index)
        self.assertEqual(len(ranker.call_args.args[1]), 4)
        self.assertEqual(len(result["cards"]), 3)
        self.assertTrue({row["item_id"] for row in result["cards"]} <= set(names) - {"a"})
        shared = next(row for row in result["ranker_pool"] if row["item_id"] == "shared")
        self.assertEqual(shared["anchor_item_ids"], ["a"])
        self.assertEqual([signal["score"] for signal in shared["historical_signals"]], [1, 2])
        self.assertEqual([signal["score"] for signal in shared["text_signals"]], [0.5])
        lexical = next(row for row in result["ranker_pool"] if row["item_id"] == "lexical")
        self.assertFalse(lexical["historical_support"])
        self.assertEqual(lexical["evidence"], [])
        self.assertEqual(result["excluded"][0]["reason_code"], "outside_sales_universe")

    def test_text_neighbor_keeps_only_new_items_and_provenance(self):
        index = TitleNeighbors({"a": "Agent 10 seats", "b": "Agent 20 seats", "c": "unrelated"})
        rows = index.neighbors(("a",))
        self.assertNotIn("a", {row.item_id for row in rows})
        self.assertEqual(rows[0].anchor_item_id, "a")
        self.assertEqual(rows[0].item_id, "b")
        self.assertEqual(rows[0].source, TEXT_SOURCE)

    def test_public_sources_build_same_three_to_one_top20_with_both_weights(self):
        history_ids = [f"h{i:02}" for i in range(16)]
        text_ids = [f"t{i:02}" for i in range(6)]
        ids = ["anchor", *history_ids, *text_ids, "future"]
        snapshot = CatalogSnapshot(None, [SalesItem(item, "", item, item) for item in ids])
        sales = [sale("u1", "basket", "anchor") | {"item_name": "Agent 10 seats"}]
        sales += [sale("u1", "basket", item) | {"item_name": f"hardware{item}"} for item in history_ids]
        sales += [sale("u2", "other", item) | {"item_name": "Agent 10 seats"} for item in text_ids]
        sales.append(sale("u2", "future", "future") | {
            "item_name": "Agent 10 seats", "order_week": "2026-07-13",
        })
        cutoff = "2026-07-06"
        index = PurchaseIndex.from_sales(sales, cutoff)
        transitions, title_index = fit_retrieval_sources(sales, cutoff)
        self.assertNotIn("future", title_index.titles)
        context = Context(("anchor",))
        history = context.history
        neighbors = [*basket_neighbors(index, history), *transitions.neighbors(history),
                     *title_index.neighbors(history)]

        expected = []
        for slot, item in enumerate(text_ids[:5]):
            expected.extend(history_ids[slot * 3:slot * 3 + 3])
            expected.append(item)
        for weight in (0.0, 0.20):
            with self.subTest(weight=weight):
                result = build_and_rank(CandidateService(()), context, neighbors, snapshot, "backtest",
                                        as_of=AS_OF, purchase_index=index, limit_retrieval=True,
                                        text_weight=weight)
                self.assertEqual([row["item_id"] for row in result["ranker_pool"]], expected)
                lexical = result["ranker_pool"][3]
                text_signal, = lexical["text_signals"]
                self.assertEqual(text_signal["anchor_item_id"], "anchor")
                self.assertGreater(text_signal["score"], 0)

    def test_text_weight_reorders_only_the_assembled_historical_pool(self):
        history = ("anchor",)
        ids = (*history, "a", "b", "c", "d")
        snapshot = CatalogSnapshot(None, [SalesItem(item, "", item, item) for item in ids])
        context = Context(history)
        service = CandidateService(())
        neighbors = [Neighbor("anchor", item, 1, "co_purchase") for item in ids[1:]]
        neighbors.append(Neighbor("anchor", "d", 0.8, TEXT_SOURCE))
        options = {"as_of": AS_OF, "limit_retrieval": True}
        default = build_and_rank(service, context, neighbors, snapshot, "backtest", **options)
        zero = build_and_rank(service, context, neighbors, snapshot, "backtest", text_weight=0, **options)
        reranked = build_and_rank(service, context, neighbors, snapshot, "backtest", text_weight=0.20, **options)
        self.assertEqual(default, zero)
        self.assertEqual(reranked["ranker_pool"], zero["ranker_pool"])
        self.assertEqual(reranked["candidates"], zero["candidates"])
        self.assertEqual([row["item_id"] for row in zero["cards"]], ["a", "b", "c"])
        self.assertEqual([row["item_id"] for row in reranked["cards"]], ["d", "a", "b"])
        self.assertEqual(reranked["cards"][0]["text_signals"][0]["score"], 0.8)

    def test_rejects_invalid_explicit_text_weights(self):
        snapshot = CatalogSnapshot(None, [])
        for weight in (-0.01, 1.01, float("nan"), float("inf")):
            with self.subTest(weight=weight), self.assertRaisesRegex(ValueError, "text_weight"):
                build_and_rank(CandidateService(()), Context(()), (), snapshot, "backtest",
                               as_of=AS_OF, text_weight=weight)

    def test_catalog_only_result_survives_ranking_and_explanation(self):
        service, context, snapshot, neighbors = make_example()
        result = build_and_rank(service, context, neighbors, snapshot, "demo", as_of=AS_OF)
        cards = {card["offer_id"]: card for card in result["cards"]}
        with_weight = build_and_rank(service, context, neighbors, snapshot, "demo",
                                     as_of=AS_OF, text_weight=0.20)
        self.assertEqual(with_weight, result)
        outside_sales = cards["demo-alt"]
        self.assertIsNone(outside_sales["item_id"])
        self.assertEqual((outside_sales["amount_decimal"], outside_sales["currency"]), ("1900", "RUB"))
        self.assertEqual(outside_sales["feed_currency"], "RUR")
        self.assertTrue(explain([outside_sales], "why")["evidence_ids"])
        self.assertEqual(result["excluded"][0]["reason_code"], "incompatible")
        for weight in (0.0, 0.20):
            empty = build_and_rank(service, Context(()), (), snapshot, "demo",
                                   as_of=AS_OF, text_weight=weight)
            self.assertEqual((empty["ranker_pool"], empty["cards"]), ([], []))


if __name__ == "__main__":
    unittest.main()
