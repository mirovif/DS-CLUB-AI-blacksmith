from types import SimpleNamespace
import unittest

from softline_candidates.gated_e5_catalog_experiment import (
    WEAK_COSINE, lexical_pool, meaningful_description, replace_tail,
)


class GatedE5CatalogTest(unittest.TestCase):
    def test_description_requires_information_after_boilerplate(self):
        short = SimpleNamespace(description="Платформа: Windows • Минимальная покупка: от одной единицы")
        full = SimpleNamespace(description=(
            "Срок действия: 12 мес. • Платформа: Android / Oreo / iOS / Windows / "
            "AstraLinux / Альт / Рабочая станция"
        ))
        self.assertEqual(meaningful_description(short), "")
        self.assertIn("AstraLinux", meaningful_description(full))
        self.assertNotIn("12 мес.", meaningful_description(full))

    def test_gate_requires_weak_match_and_enriched_docs_without_exact_title(self):
        index = SimpleNamespace(scores=lambda _: {"a": WEAK_COSINE - 0.01})
        titles = {"a": "exact product", "b": "different product"}
        self.assertTrue(lexical_pool("vague query", titles, index, {"b": "document"})[-1])
        self.assertFalse(lexical_pool("vague query", titles, index, {})[-1])
        self.assertFalse(lexical_pool("Exact product", titles, index, {"b": "document"})[-1])
        index.scores = lambda _: {"a": WEAK_COSINE}
        self.assertFalse(lexical_pool("vague query", titles, index, {"b": "document"})[-1])

    def test_e5_can_replace_only_the_tail_and_never_duplicates(self):
        baseline = ["a", "b", "c", "d"]
        self.assertEqual(replace_tail(baseline, ["a", "c", "e", "b"]), (["a", "b", "c", "e"], "e"))
        self.assertEqual(replace_tail(baseline, ["a", "b"]), (baseline, None))


if __name__ == "__main__":
    unittest.main()
