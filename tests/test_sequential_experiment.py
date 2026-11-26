from collections import Counter
import unittest

from softline_candidates import CandidateService, Context, Neighbor
from softline_candidates.catalog import CatalogSnapshot, SalesItem
from softline_candidates.sequential import WEEK, count_transitions, fit_sequential, interleave, select_top20
from softline_candidates.sequential_experiment import FIT_END, WINDOWS, Request, summarize


class SequentialExperimentTest(unittest.TestCase):
    def test_same_mature_anchors_and_unique_client_support(self):
        anchor_week = FIT_END - 8 * WEEK
        weeks = {
            "one": {
                anchor_week: {"anchor", "same_week"},
                anchor_week + WEEK: {"anchor", "fast", "late_anchor"},
                anchor_week + 2 * WEEK: {"fast"},
                anchor_week + 4 * WEEK: {"middle"},
                FIT_END: {"edge"},
                FIT_END + WEEK: {"future"},
            },
            "two": {
                anchor_week - WEEK: {"fast"},
                anchor_week: {"anchor"},
                anchor_week + 2 * WEEK: {"fast"},
                anchor_week + 3 * WEEK: {"fast"},
            },
        }

        mature, pairs = count_transitions(weeks, FIT_END, WINDOWS)

        self.assertEqual(mature, Counter(anchor=2, same_week=1, fast=1))
        self.assertEqual(pairs[2]["anchor"], Counter(fast=2, late_anchor=1))
        self.assertEqual(pairs[4]["anchor"], Counter(fast=2, late_anchor=1, middle=1))
        self.assertEqual(pairs[8]["anchor"], Counter(fast=2, late_anchor=1, middle=1, edge=1))
        self.assertEqual(pairs[2]["fast"]["anchor"], 1)
        self.assertNotIn("late_anchor", pairs[2])

    def test_frozen_fit_and_combined_pool_preserve_both_sources_at_limit(self):
        old_week = FIT_END - 8 * WEEK
        history = ("anchor",)
        weeks = {
            "one": {old_week: {"anchor"}, FIT_END: {"shared", "seq-only", "rare"}},
            "two": {old_week: {"anchor"}, FIT_END: {"shared", "seq-only"}},
            "late": {old_week + WEEK: {"anchor"}, FIT_END: {"rare"}},
        }
        signals = list(fit_sequential(weeks, FIT_END).neighbors(history))
        self.assertEqual(signals, [Neighbor("anchor", "seq-only", 2, "sequential_purchase"),
                                   Neighbor("anchor", "shared", 2, "sequential_purchase")])
        co = [Neighbor("anchor", "shared", 50)]
        co.extend(Neighbor("anchor", f"co-{position:02d}", 30 - position) for position in range(25))
        item_ids = {"anchor", "shared", "seq-only"} | {signal.item_id for signal in co}
        snapshot = CatalogSnapshot(None, [SalesItem(item, "", item, item) for item in item_ids])

        result = CandidateService(()).build_candidates(Context(history), [*co, *signals], snapshot, "backtest")
        selected = select_top20(result["candidates"], {})

        self.assertEqual(len(selected), 20)
        self.assertEqual([row["item_id"] for row in selected[:3]], ["shared", "seq-only", "co-00"])
        self.assertEqual(selected[0]["sources"], ["co_purchase", "sequential_purchase"])

    def test_interleave_skips_duplicates_and_fills_after_exhaustion(self):
        self.assertEqual(interleave(("a", "b", "c", "d"), ("a", "e", "b", "f")),
                         ("a", "e", "b", "f", "c", "d"))
        self.assertEqual(interleave((), ("a", "a", "b")), ("a", "b"))

    def test_metrics_count_replacements_per_client_at_twenty(self):
        prefix = tuple(f"filler-{position}" for position in range(19))
        requests = [Request(Context(("a",)), {"old-hit", "new-hit"}, (*prefix, "old-hit"))]
        metrics = summarize(requests, [(*prefix, "new-hit", "old-hit")])
        self.assertEqual(metrics.recalls, (0.0, 0.5, 1.0))
        self.assertEqual((metrics.hits, metrics.added, metrics.displaced), (1, 1, 1))


if __name__ == "__main__":
    unittest.main()
