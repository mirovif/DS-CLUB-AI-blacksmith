from dataclasses import replace
from datetime import datetime
from decimal import Decimal
import unittest

from softline_candidates import CandidateService, Context
from softline_candidates.catalog import CatalogSnapshot, Offer, SalesItem
from softline_candidates.catalog_search_experiment import FAMILY_GROUP, RULE, check_retrieved, rank_methods


class CatalogSearchTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-11-26T20:00:00+03:00")
        self.context = Context(
            ("CSP",), "B2B", "ЮЛ",
            anchor_attributes={"CSP": {key: allowed[0] for key, allowed in RULE.requirements.items()}},
        )
        self.snapshot = CatalogSnapshot(None, [SalesItem("CSP", "", RULE.anchor_names[0], "csp")])
        self.snapshot.snapshot_at = self.now
        self.snapshot.currencies.add("RUR")
        self.offer = Offer(
            "renamed", "", "https://example.invalid/renamed", RULE.target_vendor,
            "Ключевой USB-C NFC-носитель Актив, исполнение ФСБ", "687", "", {}, True,
            Decimal("1234"), "RUR", None, FAMILY_GROUP,
        )
        self.service = CandidateService((RULE,))

    def check_offer(self, offer, facts):
        self.snapshot.offers[offer.offer_id] = offer
        return check_retrieved(self.service, self.context, self.snapshot, offer,
                               {offer.offer_id: facts}, self.now)

    def test_admission_uses_reviewed_attributes_for_a_renamed_offer(self):
        good = self.check_offer(self.offer, ("USB-C", "ФСБ"))
        self.assertEqual(good["status"], "eligible")
        self.assertIsNone(good["item_id"])
        for values, expected in (
            (("USB-A", "ФСБ"), "incompatible"),
            (("USB-C", "ФСТЭК"), "incompatible"),
            (("USB-C", None), "unknown_compatibility"),
            ((None, None), "unknown_compatibility"),
        ):
            with self.subTest(values=values):
                result = self.check_offer(self.offer, values)
                self.assertEqual(result["reason_code"], expected)
                self.assertIsNone(result["amount"])

    def test_commerce_gates_are_shared(self):
        cases = (
            (replace(self.offer, available=False), "unavailable"),
            (replace(self.offer, amount=None), "unconfirmed_price"),
            (replace(self.offer, params={"Пользователь": ("Физлицо",)}), "wrong_client_type"),
        )
        for offer, expected in cases:
            with self.subTest(expected=expected):
                self.assertEqual(self.check_offer(offer, ("USB-C", "ФСБ"))["reason_code"], expected)

    def test_equal_maximum_and_exact_baseline(self):
        offers = [replace(self.offer, offer_id="exact", name=RULE.target_name), self.offer]
        offers.extend(replace(self.offer, offer_id=f"variant-{i}", name=f"Соседнее исполнение {i}") for i in range(4))
        ranks = rank_methods(offers, {offer.offer_id: 1.0 for offer in offers})
        self.assertEqual(ranks["Точное"], ["exact"])
        for method in ("TF-IDF", "E5", "TF-IDF + E5"):
            self.assertEqual(len(ranks[method]), 4)
            self.assertEqual(len(set(ranks[method])), 4)


if __name__ == "__main__":
    unittest.main()
