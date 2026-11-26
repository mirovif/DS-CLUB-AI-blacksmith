import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from softline.catalog_audit import audit_catalog
from test_backtest import purchase, sample_book


class CatalogAuditTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        self.xlsx_path = folder / "sales.xlsx"
        self.feed_path = folder / "catalog.yml"
        self.manifest_path = folder / "public.json"
        sample_book(self.xlsx_path, [
            purchase("o1", "u1", "2026-08-31", "anchor"),
            purchase("o2", "u2", "2026-08-31", "target"),
        ], [("u1", "B2B", "true"), ("u2", "B2B", "true")])

    def audit(self, *, user_label="не определено", available=True, historical_sku="SKU-target",
              duplicate=False, absent=False, price="3100"):
        target = f"""<offer id="42" available="{str(available).lower()}">
          <name>Target edition</name><vendorCode>SKU-target</vendorCode><price>{price}</price><currencyId>RUR</currencyId>
          <url>https://store.softline.ru/vendor/target-42/</url><param name="Пользователь">{user_label}</param>
        </offer>"""
        duplicate_offer = target.replace("3100", "3200") if duplicate else ""
        if absent:
            target = ""
        self.feed_path.write_text(f"""<yml_catalog date="2026-11-26 18:00"><shop><offers>
          {target}{duplicate_offer}</offers></shop></yml_catalog>""", encoding="utf-8")
        digest = hashlib.sha256(self.feed_path.read_bytes()).hexdigest()
        self.feed_path.with_name(self.feed_path.name + ".meta.json").write_text(json.dumps({
            "sha256": digest, "checked_at": "2026-11-26T18:10:00+00:00", "url": "https://example.com/yml",
        }), encoding="utf-8")
        self.manifest_path.write_text(json.dumps({"relations": [{
            "id": "aid", "label": "Public pair", "relation_type": "complement", "priority": 2,
            "source_checked_at": "2026-11-25", "fact": "Target assists a documented workflow.",
            "sources": ["https://example.com/evidence"], "anchors": [{"sku": "SKU-anchor"}],
            "targets": [{
                "offer_id": "42", "expected_feed": {"vendor_code": "SKU-target"},
                "historical_items": [{"sku": historical_sku}], "organization_types": ["legal_entity"],
                "terms_source_url": "https://store.softline.ru/vendor/target-42/",
            }],
        }]}), encoding="utf-8")
        return audit_catalog(self.xlsx_path, self.feed_path, self.manifest_path)

    def test_verified_link_uses_current_timestamps_without_historical_knowledge(self):
        result = self.audit()
        self.assertEqual(result["catalog_snapshot"]["catalog_date"], "2026-11-26 18:00")
        self.assertEqual(result["catalog_links"], [{
            "anchor_item_id": "anchor", "item_id": "target", "priority": 2,
            "checked_at": "2026-11-26T18:10:00+00:00", "source_checked_at": "2026-11-25",
        }])
        self.assertEqual(result["relations"][0]["targets"][0]["offer"]["currency"], "RUB")

    def test_public_offer_without_v5_target_is_reported_but_skips_backtest(self):
        result = self.audit(historical_sku="SKU-not-in-sales")
        self.assertEqual(result["catalog_links"], [])
        target = result["relations"][0]["targets"][0]
        self.assertEqual(target["offer_status"], "verified")
        self.assertEqual(target["backtest_status"], "target_not_in_sales")

    def test_feed_user_scope_conflict_suppresses_the_offer(self):
        result = self.audit(user_label="Физлицо")
        self.assertEqual(result["catalog_links"], [])
        target = result["relations"][0]["targets"][0]
        self.assertEqual(target["offer_status"], "suppressed")
        self.assertIn("organization_scope_conflict", target["reasons"])

    def test_unavailable_offer_keeps_confirmed_historical_link(self):
        result = self.audit(available=False)
        self.assertEqual(result["catalog_links"][0]["item_id"], "target")
        target = result["relations"][0]["targets"][0]
        self.assertEqual(target["offer_status"], "suppressed")
        self.assertIn("unavailable", target["reasons"])
        self.assertFalse(target["offer"]["available"])

    def test_missing_commerce_data_cannot_remove_confirmed_historical_link(self):
        for changes in ({"absent": True}, {"price": ""}):
            with self.subTest(**changes):
                result = self.audit(**changes)
                self.assertEqual(result["catalog_links"][0]["item_id"], "target")
                self.assertEqual(result["relations"][0]["targets"][0]["offer_status"], "suppressed")

    def test_conflicting_feed_rows_do_not_prove_one_offer(self):
        result = self.audit(duplicate=True)
        self.assertEqual(result["catalog_links"], [])
        target = result["relations"][0]["targets"][0]
        self.assertIn("ambiguous_offer", target["reasons"])
