from dataclasses import replace
from datetime import date, datetime, timedelta
import gzip
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from softline_candidates import CandidateService, Context, Neighbor, Rule
from softline_candidates.catalog import CatalogSnapshot, SalesItem

AS_OF = datetime.fromisoformat("2026-11-26T20:00:00+03:00")
ITEMS = [
    SalesItem("A", "A", "Product", "family"), SalesItem("B", "CNX-02", "Addon", "family"),
    SalesItem("U", "U", "Not in stock", "unavailable"), SalesItem("M", "M", "Missing", "missing"),
    SalesItem("X", "X-00", "Collision", "conflict"), SalesItem("N-proven", "", "Same name", "name",
              {"Версия": "2.0", "Тип лицензии": "Полная версия", "Срок действия": "12 мес."}),
    SalesItem("N-weak", "", "Weak name", "name"),
]
XML = """<yml_catalog date="2026-11-26 18:31"><shop>
<currencies><currency id="RUR" rate="1"/></currencies>
<categories><category id="1">Example</category></categories><offers>
<offer id="1" available="true"><vendorCode>A</vendorCode><name>Product</name></offer>
<offer id="2" available="true"><url>https://store.softline.ru/demo/cnx-02-2/</url>
<name>Addon</name><vendor>Example</vendor><price>1200</price><oldprice>1400</oldprice><currencyId>RUR</currencyId>
<param name="Пользователь">Юрлицо</param><param name="Тип организации">Коммерческая</param></offer>
<offer id="3" available="false"><vendorCode>U</vendorCode><name>Not in stock</name>
<price>850</price><currencyId>RUR</currencyId></offer>
<offer id="4" available="true"><vendor>Example</vendor><name>New catalog offer</name>
<price>900</price><currencyId>RUR</currencyId></offer>
<offer id="5" available="true"><vendor>Example</vendor><name>Old connector</name>
<price>800</price><currencyId>RUR</currencyId></offer>
<offer id="6" available="true"><vendorCode>X00</vendorCode></offer>
<offer id="7" available="true"><url>https://store.softline.ru/demo/x-00-7/</url></offer>
<offer id="8"><url>https://store.softline.ru/demo/cnx-02-99999/</url></offer>
<offer id="9"><name>Same name</name><param name="Версия">1.0</param>
<param name="Тип лицензии">Полная версия</param><param name="Срок действия">12 мес.</param></offer>
<offer id="10"><name>Same name</name><param name="Версия">2.0</param>
<param name="Тип лицензии">Полная версия</param><param name="Срок действия">12 мес.</param></offer>
<offer id="11"><name>Weak name</name></offer>
<offer id="12" available="true"><vendor>Example</vendor><name>Unknown model addon</name>
<price>100</price><currencyId>RUR</currencyId></offer>
</offers></shop></yml_catalog>"""


def rule(rule_id, relation_type="dependent_addon", **kwargs):
    return Rule(rule_id, ("Product",), relation_type, "Synthetic verified fact.",
                "https://example.invalid/manual", date(2026, 11, 26), **kwargs)


class CandidatesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.snapshot = self.load(XML)
        self.context = Context(("A",), "B2B", "ЮЛ", "коммерческая",
                               anchor_attributes={"A": {"version": "2"}})
        self.neighbors = [
            Neighbor("A", item, 1) for item in ("A", "B", "U", "M", "X", "N-weak", "absent")
        ] + [Neighbor("not-bought", "B", 100)]
        self.service = CandidateService([
            rule("addon", target_item_id="B", requirements={"version": ("2",)}),
            rule("standalone", "standalone_addon", target_vendor="Example", target_name="New catalog offer"),
            rule("connector", target_vendor="Example", target_name="Old connector",
                 requirements={"version": ("1",)}),
            rule("model", target_vendor="Example", target_name="Unknown model addon",
                 requirements={"model": ("valid model",)}),
        ])

    def load(self, xml, compressed=False):
        path = Path(self.tmp.name) / "feed"
        if compressed:
            path.write_bytes(gzip.compress(xml.encode()))
        else:
            path.write_text(xml, encoding="utf-8")
        return CatalogSnapshot(path, ITEMS)

    def run_mode(self, mode, context=None, snapshot=None, as_of=AS_OF):
        return self.service.build_candidates(context or self.context, self.neighbors,
                                             snapshot or self.snapshot, mode, as_of=as_of)

    def test_matching_uses_both_sku_sources_and_does_not_guess(self):
        matches = self.load(XML, compressed=True).matches
        self.assertEqual(matches["B"].options, {"2": ("url_sku",)})
        self.assertEqual(matches["X"].status, "ambiguous")
        self.assertEqual(matches["X"].options, {"6": ("vendor_code",), "7": ("url_sku",)})
        self.assertEqual(matches["N-proven"].offer_id, "10")
        self.assertEqual(matches["N-weak"].status, "unmatched")
        self.assertEqual(matches["N-weak"].options, {"11": ("name",)})

    def test_backtest_preserves_unavailable_and_unmatched_variants(self):
        result = self.run_mode("backtest")
        passed = {row["item_id"]: row for row in result["candidates"]}
        self.assertEqual(set(passed), {"B", "U", "M", "X", "N-weak"})
        self.assertEqual(passed["B"]["product_group"], self.snapshot.sales["A"].product_group)
        self.assertEqual(passed["M"]["catalog_match"], "unmatched")
        self.assertEqual(passed["B"]["relation_type"], "historical_association")
        self.assertEqual(passed["B"]["evidence"], [])
        self.assertEqual(result["diagnostics"]["excluded_by_reason"],
                         {"already_bought": 1, "outside_sales_universe": 1})
        no_feed = self.run_mode("backtest", snapshot=CatalogSnapshot(None, ITEMS))
        self.assertEqual({row["item_id"] for row in no_feed["candidates"]}, set(passed))

    def test_demo_merges_sources_and_returns_feed_only_offer(self):
        result = self.run_mode("demo")
        passed = {row["offer_id"]: row for row in result["candidates"]}
        self.assertEqual(set(passed), {"2", "4"})
        self.assertEqual(passed["2"]["sources"], ["catalog_rule", "co_purchase"])
        self.assertEqual(len(passed["2"]["historical_signals"]), 1)
        self.assertEqual(passed["2"]["amount"], "1200")
        self.assertEqual(passed["2"]["currency"], "RUR")
        self.assertIsNone(passed["4"]["item_id"])
        self.assertEqual(result["diagnostics"]["catalog_only_passed"], 1)
        errors = {row["item_id"] or row["offer_id"]: row for row in result["excluded"]}
        self.assertEqual(errors["U"]["reason_code"], "unavailable")
        self.assertEqual(errors["M"]["reason_code"], "offer_not_found")
        self.assertEqual(errors["X"]["reason_code"], "ambiguous_match")
        self.assertEqual(errors["N-weak"]["reason_code"], "unconfirmed_match")
        self.assertEqual(errors["5"]["reason_code"], "incompatible")
        self.assertEqual(errors["5"]["relation_diagnostics"][0]["mismatched_conditions"], ["version"])
        self.assertEqual(errors["12"]["reason_code"], "unknown_compatibility")
        self.assertEqual(errors["12"]["relation_diagnostics"][0]["missing_conditions"], ["model"])

    def test_statistical_pair_alone_does_not_prove_relation(self):
        result = CandidateService([]).build_candidates(self.context, self.neighbors, self.snapshot,
                                                       "demo", as_of=AS_OF)
        self.assertEqual(result["candidates"], [])
        self.assertEqual(next(row for row in result["excluded"] if row["item_id"] == "B")["reason_code"],
                         "unverified_relation")

    def test_buyer_restrictions_use_exact_type_and_known_org(self):
        for context, code in (
            (replace(self.context, client_type="ИП"), "wrong_client_type"),
            (replace(self.context, client_type=None), "unknown_client_type"),
            (replace(self.context, organization_type=None), "unknown_organization_type"),
            (replace(self.context, organization_type="государственная"), "wrong_organization_type"),
        ):
            with self.subTest(code=code):
                status = self.service.check_offer("2", context, self.snapshot, as_of=AS_OF)
                self.assertEqual(status["reason_code"], code)
                self.assertIsNone(status["amount"])

    def test_recheck_price_availability_and_disappearance(self):
        updated = self.load(XML.replace("1200", "1250"))
        result = self.service.get_offer_evidence("2", self.context, updated, as_of=AS_OF,
                                                 previous_price=("1200", "RUR"))
        self.assertEqual((result["status"], result["amount"]), ("price_changed", "1250"))
        self.assertNotEqual(result["snapshot_id"], self.snapshot.snapshot_id)
        self.assertEqual(result["evidence"][0]["rule_id"], "addon")
        scenarios = (
            (XML.replace('id="2" available="true"', 'id="2" available="false"'), "unavailable"),
            (XML.replace('id="2" available="true"', 'id="2"'), "unknown_availability"),
            (XML.replace('id="2" available="true"', 'id="22" available="true"'), "offer_not_found"),
            (XML.replace("<price>1200</price>", "<price>NaN</price>"), "unconfirmed_price"),
            (XML.replace("<currencyId>RUR</currencyId>", "<currencyId>USD</currencyId>"), "unconfirmed_price"),
        )
        for xml, reason in scenarios:
            with self.subTest(reason=reason):
                result = self.service.check_offer("2", self.context, self.load(xml), as_of=AS_OF)
                self.assertEqual(result["reason_code"], reason)
                self.assertIsNone(result["amount"])

    def test_stale_snapshot_and_snapshot_in_future(self):
        for as_of in (AS_OF + timedelta(days=1), AS_OF - timedelta(hours=2)):
            result = self.service.check_offer("2", self.context, self.snapshot, as_of=as_of)
            self.assertEqual(result["reason_code"], "stale_snapshot")
            self.assertIsNone(result["amount"])

    def test_empty_history_or_unowned_anchor(self):
        for context in (Context(()), replace(self.context, anchor_item_id="not-bought")):
            result = self.run_mode("demo", context)
            self.assertEqual((result["candidates"], result["excluded"]), ([], []))

    def test_alternatives_reuse_demo_checks(self):
        options = self.service.get_alternatives("2", self.context, self.snapshot, as_of=AS_OF)
        self.assertEqual([row["offer_id"] for row in options], ["4"])

    def test_backtest_accepts_only_explicit_asof_sales_rules(self):
        historical = Rule("historical", ("Product",), "standalone_addon", "Synthetic fact.",
                          "https://example.invalid/manual", date(2026, 8, 1), target_item_id="M",
                          backtest_enabled=True)
        service = CandidateService([historical])
        result = service.build_candidates(self.context, (), self.snapshot, "backtest", as_of=AS_OF)
        self.assertEqual([row["item_id"] for row in result["candidates"]], ["M"])
        self.assertEqual(result["diagnostics"]["catalog_only_passed"], 1)
        with self.assertRaises(ValueError):
            replace(historical, verified_on=date(2026, 9, 7))


if __name__ == "__main__":
    unittest.main()
