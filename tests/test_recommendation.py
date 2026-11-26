import unittest

from softline.recommendation import recommend


PROFILE = {
    "organization_type": "legal_entity",
    "purchases": [
        {"item_id": "owned", "name": "Base software", "release": "5.0 R2", "platform": "Windows"},
        {"item_id": "admin", "name": "Admin software"},
    ],
}


def make_offer(offer_id="candidate", **fields):
    return {
        "offer_id": offer_id,
        "name": offer_id,
        "sku": offer_id,
        "product_group": "Base software",
        "available": True,
        "amount": 500,
        "currency": "RUB",
        "organization_types": ["legal_entity"],
        "checked_at": "2026-11-25T12:00:00+00:00",
        "version": "v1",
        **fields,
    }


def make_relation(offer_id="candidate", **fields):
    return {
        "anchor_item_id": "owned",
        "offer_id": offer_id,
        "relation_type": "independent_addon",
        "priority": 0.5,
        "fact": "Adds audit reports for a relevant workflow.",
        "source_url": "https://example.com/relation",
        "checked_at": "2026-11-25",
        **fields,
    }


class RecommendationTests(unittest.TestCase):
    def test_rejects_owned_item_and_accepts_another_item_in_its_group(self):
        offers = [make_offer("repeat", item_id="owned"), make_offer("variant", item_id="variant-2")]
        relations = [make_relation("repeat"), make_relation("variant")]

        result = recommend(PROFILE, offers, relations)

        self.assertEqual([card["offer_id"] for card in result["cards"]], ["variant"])
        self.assertEqual(result["rejected"], [{"offer_id": "repeat", "name": "repeat", "reason_code": "already_purchased"}])

    def test_uses_distinct_valid_evidence_and_keeps_one_card_per_item(self):
        offers = [make_offer("duplicate", item_id="new"), make_offer("candidate", item_id="new")]
        primary = make_relation(priority=0.9)
        another_anchor = make_relation(anchor_item_id="admin", source_url="https://example.com/admin")
        relations = [primary, primary.copy(), another_anchor, make_relation("duplicate")]

        result = recommend(PROFILE, offers, relations)

        self.assertEqual([card["offer_id"] for card in result["cards"]], ["candidate"])
        self.assertEqual(result["cards"][0]["anchor_item_ids"], ["admin", "owned"])
        self.assertEqual(result["cards"][0]["source_url"], "https://example.com/relation")
        self.assertEqual({edge["source_url"] for edge in result["graph"]["edges"] if edge["accepted"]}, {
            "https://example.com/relation", "https://example.com/admin",
        })
        self.assertEqual(len(result["graph"]["edges"]), 3)
        self.assertEqual(result["rejected"][0]["reason_code"], "duplicate_item")

    def test_caps_output_at_three_and_sorts_ties_by_offer_id(self):
        offer_ids = ["b", "c", "a", "d"]
        relations = [make_relation(offer_id, priority=0.9 if offer_id == "d" else 0.5) for offer_id in offer_ids]

        cards = recommend(PROFILE, [make_offer(offer_id) for offer_id in offer_ids], relations)["cards"]

        self.assertEqual([card["offer_id"] for card in cards], ["d", "a", "b"])
        self.assertTrue(all("item_id" not in card for card in cards))

    def test_missing_unknown_or_mismatched_commercial_facts_reject_offer(self):
        cases = [
            ({"organization_types": []}, "unknown_applicability"),
            ({"organization_types": ["individual"]}, "wrong_organization_type"),
            ({"available": False}, "unavailable"),
            ({"available": "false"}, "unavailable"),
            ({"amount": None}, "invalid_price"),
            ({"amount": True}, "invalid_price"),
            ({"amount": float("nan")}, "invalid_price"),
            ({"currency": ""}, "invalid_price"),
        ]
        for fields, reason in cases:
            with self.subTest(fields=fields):
                result = recommend(PROFILE, [make_offer(**fields)], [make_relation()])
                self.assertEqual(result["cards"], [])
                self.assertEqual(result["rejected"][0]["reason_code"], reason)
                self.assertFalse(result["graph"]["edges"][0]["accepted"])

    def test_dependent_offer_checks_release_platform_and_unknown_compatibility(self):
        cases = [
            ({"required_release": "5.0 R3", "required_platform": "Windows"}, "incompatible_release"),
            ({"required_release": "5.0 R2", "required_platform": "Linux"}, "incompatible_platform"),
            ({"required_release": "5.0 R2"}, "unknown_compatibility"),
            ({"required_release": "5.0 R2", "required_platform": "windows"}, None),
        ]
        for fields, reason in cases:
            with self.subTest(fields=fields):
                relation = make_relation(relation_type="dependent_addon", **fields)
                result = recommend(PROFILE, [make_offer()], [relation])
                if reason is None:
                    self.assertEqual([card["offer_id"] for card in result["cards"]], ["candidate"])
                else:
                    self.assertEqual(result["rejected"][0]["reason_code"], reason)

    def test_catalog_organization_restriction_requires_a_confirmed_subtype(self):
        offer = make_offer(organization_label="Коммерческая")

        unknown = recommend(PROFILE, [offer], [make_relation()])
        wrong = recommend({**PROFILE, "organization_label": "Государственная"}, [offer], [make_relation()])
        applicable = recommend({**PROFILE, "organization_label": "Коммерческая"}, [offer], [make_relation()])

        self.assertEqual([rejection["reason_code"] for rejection in unknown["rejected"]], ["unknown_applicability"])
        self.assertEqual([rejection["reason_code"] for rejection in wrong["rejected"]], ["wrong_organization_type"])
        self.assertEqual([card["offer_id"] for card in applicable["cards"]], ["candidate"])

    def test_a_valid_relationship_cannot_be_outranked_by_unconfirmed_evidence(self):
        relations = [
            make_relation(priority=1, fact="", source_url="https://example.com/unconfirmed"),
            make_relation(priority=0.1, fact="Validated evidence"),
        ]

        result = recommend(PROFILE, [make_offer()], relations)

        self.assertEqual(result["cards"][0]["fact"], "Validated evidence")
        self.assertEqual(result["rejected"], [])
        self.assertEqual([edge["reason_code"] for edge in result["graph"]["edges"] if not edge["accepted"]], ["missing_evidence"])

    def test_context_without_a_matching_purchase_has_a_blank_graph_of_offers(self):
        result = recommend({**PROFILE, "purchases": []}, [make_offer()], [make_relation()])

        self.assertEqual(result, {"cards": [], "rejected": [], "graph": {"nodes": [], "edges": []}})

    def test_accepts_only_well_formed_local_evidence_links(self):
        for source, accepted in [("/evidence/audit-2", True), ("/evidence/../unsafe", False)]:
            with self.subTest(source=source):
                result = recommend(PROFILE, [make_offer()], [make_relation(source_url=source)])
                self.assertEqual(bool(result["cards"]), accepted)
                self.assertEqual(result["graph"]["edges"][0]["source_url"], source if accepted else "")

    def test_conflicting_rows_for_the_same_offer_id_are_ambiguous(self):
        offers = [make_offer(), make_offer(amount=510)]

        result = recommend(PROFILE, offers, [make_relation()])

        self.assertEqual(result["cards"], [])
        self.assertEqual(result["rejected"][0]["reason_code"], "ambiguous_offer")


if __name__ == "__main__":
    unittest.main()
