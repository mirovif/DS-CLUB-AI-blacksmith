from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from softline_candidates import Context
from softline_candidates.sequential_experiment import SECOND, Request, read_split
from softline_candidates.text_candidate_experiment import merge_with_text, summarize
from softline_candidates.text_search import TfidfIndex, reciprocal_rank_fusion


class TextCandidateExperimentTest(unittest.TestCase):
    def test_merge_uses_three_to_one_and_skips_duplicates_without_losing_quota(self):
        history = tuple(f"h{i}" for i in range(25))
        merged = merge_with_text(history, ["h0", "x", "h3", "y"])
        self.assertEqual(merged[:8], ["h0", "h1", "h2", "x", "h3", "h4", "h5", "y"])
        self.assertEqual(len(merged), 20)
        self.assertEqual(len(set(merged)), 20)
        self.assertEqual(merge_with_text(("a",), ["a", "b", "c"]), ["a", "b", "c"])
        self.assertEqual(merge_with_text(history, []), list(history[:20]))

    def test_metrics_distinguish_reranked_hits_from_coverage_gains(self):
        history_key = ("anchor",)
        history = (*[f"h{i}" for i in range(19)], "old", "reshuffle")
        target = {"old", "reshuffle", "variant", "novel", "not-delivered"}
        request = Request(Context(history_key), target, ())
        text = ["variant", "reshuffle", "novel", "filler", "other-filler", "not-delivered"]
        groups = {"anchor": "known", "variant": "known", "novel": "new", "reshuffle": "other"}
        result = summarize([request], {history_key: history}, {history_key: text}, groups)
        self.assertEqual((result.hits, result.variants, result.new_groups, result.displaced), (3, 1, 2, 1))
        self.assertEqual((result.text_beyond_history, result.delivered_beyond_history), (3, 2))
        self.assertEqual(result.recall_at_20, 0.6)

    def test_corpus_names_use_only_rows_on_or_before_fit_end(self):
        sales = [
            ("o1", "c", "2026-05-11", "anchor", "anchor", "Old title", "g"),
            ("o2", "c", "2026-05-18", "anchor", "anchor", "Later title", "g"),
            ("o2", "c", "2026-05-18", "target", "target", "Target title", "g"),
            ("o3", "c", "2026-07-13", "later", "later", "Outside validation", "later"),
        ]

        def sheet(rows):
            return SimpleNamespace(iter_rows=lambda **_: iter(rows))

        class Workbook(dict):
            def close(self):
                pass

        book = Workbook({"Продажи": sheet(sales), "Клиенты": sheet([("c", "B2B")])})
        with patch.dict("sys.modules", {"openpyxl": SimpleNamespace(load_workbook=lambda *_, **__: book)}):
            split = read_split(Path("synthetic.xlsx"), SECOND)
        self.assertEqual([(item.item_id, item.name) for item in split.items], [("anchor", "Old title")])
        self.assertEqual(split.outcomes["c"], {"anchor", "target"})

    def test_index_and_fusion_preserve_lexical_ranking_and_break_ties_by_id(self):
        index = TfidfIndex({"b": "Защита Linux", "a": "Защита Windows", "c": "Архив"})
        scores = index.scores("Защита Windows")
        self.assertGreater(scores["a"], scores["b"])
        self.assertNotIn("c", scores)
        self.assertEqual(reciprocal_rank_fusion(["b", "a"], ["a", "b"]), ["a", "b"])


if __name__ == "__main__":
    unittest.main()
