import unittest

from softline_candidates.pool_assembly_experiment import Outcome, summarize
from softline_candidates.text_candidate_experiment import merge_with_text


class PoolAssemblyExperimentTest(unittest.TestCase):
    def test_limits_use_prefixes_of_full_deduplicated_pool(self):
        historical = tuple(f"h-{i}" for i in range(70))
        text = ["h-0", "new", "h-3", "other"]
        full = merge_with_text(historical, text, limit=None)
        self.assertEqual(set(full), set(historical) | set(text))
        self.assertEqual(len(full), len(set(full)))
        self.assertEqual(merge_with_text(historical, text), full[:20])
        self.assertEqual(merge_with_text(historical, text, limit=50), full[:50])
        self.assertEqual(merge_with_text(historical, text, historical_slots=1)[:4],
                         ["h-0", "new", "h-1", "h-3"])

    def test_ceiling_is_clipped_per_client_and_changes_are_paired(self):
        targets = {"u1": {"a", "b", "c", "d", "e"}, "u2": {"x", "y"}}
        baseline = {
            "u1": Outcome({"a", "d"}, {"a", "d"}),
            "u2": Outcome({"y"}, {"y"}),
        }
        variant = {
            "u1": Outcome(set(targets["u1"]), {"a", "c"}),
            "u2": Outcome({"x", "z"}, {"x"}),
        }

        scores = summarize(["u1", "u2"], variant, baseline, targets)
        self.assertEqual(scores, (3 / 6, 4 / 6, 0.75, 3.5, 5, 2, 2))


if __name__ == "__main__":
    unittest.main()
