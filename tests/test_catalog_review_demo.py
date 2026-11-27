from copy import copy
from dataclasses import replace
from datetime import timedelta
import os
from unittest import TestCase
from unittest.mock import patch

from softline.__main__ import service
from softline.explanations import ModelResult, allowed_templates, explain


class CatalogReviewDemoTests(TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"DATABASE_URL": "", "SOFTLINE_CATALOG_REVIEW": "1"}):
            self.app = service(False)

    def test_new_links_and_windows_control_keep_verified_catalog_admission(self):
        for name, offer_id, sku in (("ocr-ok", "324028", "CR15-2S1W01"),
                                    ("mail-ok", "3846", "KL4313RAKFS"),
                                    ("windows-control", "416861", "KL1041ROCFS")):
            with self.subTest(profile=name):
                session = self.app.open_session(name)
                card, = self.app.recommendations(session)["cards"]
                self.assertEqual((card["offer_id"], card["sku"], card["item_id"]), (offer_id, sku, None))
                self.assertIn(card["fact"], self.app.explanation(session, card["offer_ref"], "why")["text"])

        for name, reason in (("ocr-mac", "incompatible"), ("ocr-government", "wrong_organization_type"),
                             ("mail-unknown", "unknown_compatibility"), ("mail-personal", "wrong_client_type")):
            with self.subTest(profile=name):
                session = self.app.open_session(name)
                result = self.app.recommendations(session)
                self.assertEqual(result["cards"], [])
                self.assertEqual([row["reason_code"] for row in result["rejected"]], [reason])

    def test_mail_uses_the_same_address_unit_on_offer_check_and_both_why_templates(self):
        profile = self.app.profile("mail-ok")
        session = self.app.open_session("mail-ok")
        card, = self.app.recommendations(session)["cards"]
        live = self.app.catalog.read_offer(profile, {}, card)
        self.assertEqual((live["amount_decimal"], live["amount_unit"]), ("2496.33", "address"))
        for template in ("why", "why_compact"):
            def model(facts, intent):
                return ModelResult({"template_id": template, "evidence_ids": [facts[0]["id"]]}, [])
            with self.subTest(template=template):
                answer = explain([card], "why", model=model)
                self.assertIn("2496.33 RUB за адрес", answer["text"])
                self.assertIn("10 почтовых адресов", answer["text"])
        self.assertNotIn("compare_by_price", allowed_templates(
            "compare", [{"currency": "RUB", "amount_unit": "address"}, {"currency": "RUB"}]))

    def test_stock_price_and_freshness_guards_still_apply_to_new_links(self):
        catalog = self.app.catalog
        for name, offer_id in (("ocr-ok", "324028"), ("mail-ok", "3846")):
            context = catalog.context(self.app.profile(name))
            for change, reason in (({"available": False}, "unavailable"), ({"amount": None}, "unconfirmed_price")):
                snapshot = copy(catalog.snapshot)
                snapshot.offers = snapshot.offers | {offer_id: replace(snapshot.offers[offer_id], **change)}
                with self.subTest(profile=name, reason=reason):
                    record = catalog.candidates.check_offer(offer_id, context, snapshot, as_of=catalog.as_of)
                    self.assertEqual(record["reason_code"], reason)
            expired = catalog.snapshot.snapshot_at + timedelta(hours=24, seconds=1)
            record = catalog.candidates.check_offer(offer_id, context, catalog.snapshot, as_of=expired)
            self.assertEqual(record["reason_code"], "stale_snapshot")
