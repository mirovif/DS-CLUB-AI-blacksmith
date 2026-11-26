from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from softline_candidates import CandidateService
from softline_candidates.catalog import CatalogSnapshot, SalesItem
from softline_candidates.rules import CATALOG_RULES, WINDOWS_KASPERSKY_RULE, WINDOWS_NAME, WINDOWS_SKU
from softline_candidates.second_catalog_experiment import demo_context


class SecondCatalogRuleTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime.fromisoformat("2026-11-26T20:00:00+03:00")
        self.context = demo_context()
        self.service = CandidateService(CATALOG_RULES)
        self.rule = WINDOWS_KASPERSKY_RULE
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "catalog.xml"
        offer = f"""
        <name>{self.rule.target_name}</name><vendor>{self.rule.target_vendor}</vendor>
        <vendorCode>KL1041ROCFS</vendorCode>
        <description>Срок действия: 12 мес. • Платформа: Android/Windows 11 • Тип лицензии: полная версия</description>
        <price>1200</price><currencyId>RUR</currencyId>
        <param name="Тип лицензии">Полная версия</param><param name="Срок действия">12 мес.</param>
        <param name="Пользователь">Физлицо</param><param name="Тип организации">Для дома</param>
        """
        path.write_text(f"""<yml_catalog date="2026-11-26 18:31"><shop>
            <currencies><currency id="RUR" rate="1"/></currencies><offers>
            <offer id="scoped" group_id="{self.rule.target_group_id}" available="true">{offer}</offer>
            <offer id="unrelated" group_id="other" available="true">{offer}</offer>
            </offers></shop></yml_catalog>""", encoding="utf-8")
        self.snapshot = CatalogSnapshot(path, [SalesItem(WINDOWS_SKU, WINDOWS_SKU, WINDOWS_NAME, "os")])

    def test_standard_demo_joins_anchor_and_family_and_returns_evidence(self):
        result = self.service.build_candidates(self.context, (), self.snapshot, "demo", as_of=self.now)
        (card,) = result["candidates"]
        self.assertEqual((card["offer_id"], card["item_id"], card["amount"]), ("scoped", None, "1200"))
        self.assertEqual(card["evidence"][0]["verified_offer_attributes"]["Платформа"], ("Windows 11",))
        explanation = self.service.get_offer_evidence("scoped", self.context, self.snapshot, as_of=self.now)
        self.assertEqual(explanation["evidence"], card["evidence"])
        historical = self.service.build_candidates(self.context, (), self.snapshot, "backtest", as_of=self.now)
        self.assertEqual(historical["candidates"], [])

    def test_direct_admission_accepts_renames_and_fails_closed(self):
        original = self.snapshot.offers["scoped"]
        renamed = replace(original, name="Другой заголовок")
        cases = (
            (renamed, None),
            (replace(renamed, description="Платформа: Android/iOS"), "incompatible"),
            (replace(renamed, description="Платформа: не определено"), "unknown_compatibility"),
            (replace(renamed, description="Отзывы: работает на Windows 11"), "unknown_compatibility"),
            (replace(renamed, vendor_code=""), "unknown_compatibility"),
            (replace(renamed, available=False), "unavailable"),
            (replace(renamed, amount=None), "unconfirmed_price"),
        )
        for offer, expected in cases:
            with self.subTest(expected=expected, description=offer.description):
                self.snapshot.offers[offer.offer_id] = offer
                evidence = self.service._offer_evidence(self.context, WINDOWS_SKU, self.rule, offer)
                card = self.service._demo_offer(offer.offer_id, self.context, self.snapshot, self.now, [evidence])
                self.assertEqual(card["reason_code"], expected)

    def test_buyer_and_anchor_context_restrictions(self):
        cases = (
            (replace(self.context, client_type="ЮЛ", client_group="B2B"), "wrong_client_type"),
            (replace(self.context, anchor_attributes={}), "unknown_compatibility"),
        )
        for context, expected in cases:
            with self.subTest(expected=expected):
                result = self.service.build_candidates(context, (), self.snapshot, "demo", as_of=self.now)
                self.assertEqual(result["candidates"], [])
                self.assertEqual(result["excluded"][0]["reason_code"], expected)


if __name__ == "__main__":
    unittest.main()
