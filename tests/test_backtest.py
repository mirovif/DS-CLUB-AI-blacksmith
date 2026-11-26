import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from softline.backtest import load_sales, run_backtest
from softline.purchases import load_purchase_data


SHEET_NAMESPACE = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
SALE_COLUMNS = ("order_id", "client_id", "order_week", "item_id", "sku", "item_name", "product_group")


def purchase(order, client, week, item, group=None):
    return order, client, week, item, f"SKU-{item}", f"Товар {item}", group or item


def sheet_xml(rows):
    sheet = ET.Element("worksheet", xmlns=SHEET_NAMESPACE)
    data = ET.SubElement(sheet, "sheetData")
    for number, values in enumerate(rows, start=1):
        row = ET.SubElement(data, "row", r=str(number))
        for column, value in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", values):
            if value is not None:
                cell = ET.SubElement(row, "c", r=f"{column}{number}", t="inlineStr")
                ET.SubElement(ET.SubElement(cell, "is"), "t").text = value
    return ET.tostring(sheet, encoding="utf-8")


def sample_book(path, sales, profiles):
    relationship = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package = "http://schemas.openxmlformats.org/package/2006/relationships"
    with zipfile.ZipFile(path, "w") as workbook:
        workbook.writestr("[Content_Types].xml", """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
          <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
          <Default Extension="xml" ContentType="application/xml"/>
          <Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
          <Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
          <Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
        </Types>""")
        workbook.writestr("_rels/.rels", f"""<Relationships xmlns="{package}">
          <Relationship Id="rId1" Type="{relationship}/officeDocument" Target="xl/workbook.xml"/>
        </Relationships>""")
        workbook.writestr("xl/workbook.xml", f"""<workbook xmlns="{SHEET_NAMESPACE}" xmlns:r="{relationship}">
          <sheets><sheet name="Продажи" sheetId="1" r:id="rId1"/><sheet name="Клиенты" sheetId="2" r:id="rId2"/></sheets>
        </workbook>""".encode())
        workbook.writestr("xl/_rels/workbook.xml.rels", f"""<Relationships xmlns="{package}">
          <Relationship Id="rId1" Type="{relationship}/worksheet" Target="/xl/worksheets/sheet1.xml"/>
          <Relationship Id="rId2" Type="{relationship}/worksheet" Target="worksheets/sheet2.xml"/>
        </Relationships>""")
        workbook.writestr("xl/worksheets/sheet1.xml", sheet_xml([SALE_COLUMNS, *sales]))
        workbook.writestr("xl/worksheets/sheet2.xml", sheet_xml([
            ("client_id", "client_group", "lk_access", "client_type", "industry", "segment"), *profiles,
        ]))
    return path


class BacktestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "sample.xlsx"

    def test_load_sales_exposes_catalog_fields(self):
        sample_book(self.path, [purchase("o1", "u1", "2026-08-31", "x", "suite")], [])
        self.assertEqual(load_sales(self.path), [{
            "order_id": "o1", "client_id": "u1", "order_week": "2026-08-31", "item_id": "x",
            "sku": "SKU-x", "item_name": "Товар x", "product_group": "suite",
        }])

    def test_load_purchase_data_preserves_unknown_profile_fields_and_item_aliases(self):
        sample_book(self.path, [
            ("o1", "u1", "2026-08-03", "a", None, "Альфа", "family"),
            ("o2", "u2", "2026-08-31", "a", "SKU-A", "Альфа 2026", "family"),
        ], [
            ("u1", "B2C", "нет", "ФЛ"),
            ("u2", "B2B", "да", "ИП", None, "small"),
        ])
        data = load_purchase_data(self.path)
        self.assertIsNone(data.profiles["u1"]["industry"])
        self.assertEqual(data.profiles["u2"]["segment"], "small")
        self.assertEqual(data.profiles["u2"]["client_type"], "ИП")
        self.assertEqual(data.items["a"], {
            "item_id": "a", "sku": "SKU-A", "product_group": "family", "names": ["Альфа", "Альфа 2026"],
        })

    def test_final_test_targets_cannot_change_history_validation(self):
        training = [
            purchase("u1-anchor", "u1", "2026-07-20", "anchor"),
            purchase("u2-anchor", "u2", "2026-07-20", "anchor"),
            purchase("u2-other", "u2", "2026-07-27", "x"),
            purchase("validation-target", "u1", "2026-08-10", "x"),
        ]
        profiles = [(client, "B2B", "false") for client in ("u1", "u2")]
        sample_book(self.path, training, profiles)
        before = run_backtest(self.path)
        sample_book(self.path, training + [purchase("test-target", "u1", "2026-09-07", "future")], profiles)
        after = run_backtest(self.path)
        self.assertEqual(before["history_validation"], after["history_validation"])
        self.assertEqual(after["cohorts"]["A"]["all"]["clients"], 1)
        self.assertEqual(after["cohorts"]["A"]["all"]["methods"]["history_only"]["candidate_recall_pct"], 0)

    def test_train_includes_boundary_week_and_keeps_rows_without_lk_access(self):
        sample_book(self.path, [
            purchase("boundary", "u1", "2026-08-31", "anchor"),
            purchase("test", "u1", "2026-09-07", "new"),
            purchase("test", "u1", "2026-09-07", "anchor"),
            purchase("prior", "u2", "2026-08-31", "new"),
        ], [("u1", "B2B", "false"), ("u2", "B2C", "true")])
        report = run_backtest(self.path)
        self.assertEqual(report["cohorts"]["A"]["all"]["clients"], 1)
        self.assertEqual(report["cohorts"]["B"]["B2B"]["clients"], 1)
        self.assertEqual(report["cohorts"]["B"]["all"]["methods"]["popularity"]["precision_at_3_pct"], 33.33)

    def test_empty_cohort_has_no_precision_or_fill_rate(self):
        sample_book(self.path, [purchase("only", "u1", "2026-08-31", "x")], [("u1", "B2C", "true")])
        cohort = run_backtest(self.path)["cohorts"]["A"]["all"]
        self.assertEqual(cohort["clients"], 0)
        self.assertIsNone(cohort["methods"]["copurchase"]["precision_at_3_pct"])
        self.assertIsNone(cohort["methods"]["copurchase"]["fill_rate_pct"])

    def test_evaluation_starts_on_september_7(self):
        sample_book(self.path, [
            purchase("last-train-week", "u1", "2026-08-31", "anchor"),
            purchase("before-evaluation", "u1", "2026-09-06", "new"),
        ], [("u1", "B2C", "true")])
        self.assertEqual(run_backtest(self.path)["cohorts"]["A"]["all"]["clients"], 0)

    def test_same_order_in_different_weeks_cannot_create_a_basket_pair(self):
        sample_book(self.path, [
            purchase("repeated", "u1", "2026-08-17", "anchor"),
            purchase("repeated", "u1", "2026-08-24", "x"),
            purchase("query", "u2", "2026-08-31", "anchor"),
            purchase("test", "u2", "2026-09-07", "x"),
        ], [("u1", "B2C", "true"), ("u2", "B2C", "true")])
        methods = run_backtest(self.path)["cohorts"]["B"]["all"]["methods"]
        self.assertEqual(methods["copurchase"]["fill_rate_pct"], 0.0)
        self.assertEqual(methods["B2"]["candidate_recall_pct"], 100.0)

    def test_copurchase_ties_use_popularity_then_item_id(self):
        sales = [
            purchase("query1", "q1", "2026-08-31", "anchor", "family"),
            purchase("query2", "q2", "2026-08-31", "anchor", "family"),
            purchase("test1", "q1", "2026-09-07", "D"),
            purchase("test1", "q1", "2026-09-07", "B", "family"),
            purchase("test2", "q2", "2026-09-07", "A"),
            purchase("extra", "extra", "2026-08-31", "D"),
        ]
        profiles = [("q1", "B2B", "true"), ("q2", "B2C", "true"), ("extra", "B2B", "true")]
        for item in "ABCD":
            sales.append(purchase(item, item, "2026-08-24", "anchor", "family"))
            sales.append(purchase(item, item, "2026-08-24", item, "family" if item == "B" else None))
            profiles.append((item, "B2B", "true"))
        sample_book(self.path, sales, profiles)
        segments = run_backtest(self.path)["cohorts"]["B"]
        self.assertEqual(segments["B2B"]["methods"]["copurchase"]["precision_at_3_pct"], 66.67)
        self.assertEqual(segments["B2C"]["methods"]["copurchase"]["precision_at_3_pct"], 33.33)
        self.assertEqual(segments["all"]["methods"]["copurchase"]["variant_share_pct"], 33.3)
        self.assertEqual(segments["all"]["methods"]["copurchase"]["hits_by_product_group"]["family"],
                         {"variant_hits": 1, "new_product_hits": 0})

    def test_historical_catalog_candidate_needs_no_available_offer(self):
        sample_book(self.path, [
            purchase("q", "q", "2026-08-31", "anchor"),
            purchase("test", "q", "2026-09-07", "historical"),
        ], [("q", "B2B", "true")])
        links = [
            {"anchor_item_id": "anchor", "item_id": "off-feed", "priority": 3},
            {"anchor_item_id": "anchor", "item_id": "anchor", "priority": 2},
            {"anchor_item_id": "anchor", "item_id": "historical", "priority": 1, "available": False},
        ]
        methods = run_backtest(self.path, links)["cohorts"]["B"]["all"]["methods"]
        self.assertEqual(methods["B1"]["hits"], 1)
        self.assertEqual(methods["B1"]["mean_pool_size"], 1)
        self.assertEqual(methods["history_only"]["candidate_recall_pct"], 0.0)
        self.assertEqual(methods["B2"]["candidate_recall_pct"], 100.0)

    def validation_book(self):
        sales = [
            purchase("validation-anchor", "v", "2026-07-27", "anchor"),
            purchase("validation-test", "v", "2026-08-03", "target"),
            purchase("official-anchor", "q", "2026-08-31", "anchor"),
            purchase("official-test", "q", "2026-09-07", "target"),
        ]
        profiles = [("v", "B2B", "true"), ("q", "B2C", "true")]
        for item in ("a", "b", "c"):
            sales.append(purchase(item, item, "2026-07-20", item))
            profiles.append((item, "B2C", "true"))
        for index in range(6):
            buyer = f"train-{index}"
            sales.append(purchase(buyer, buyer, "2026-07-20", "anchor"))
            sales.append(purchase(buyer, buyer, "2026-07-20", "target"))
            profiles.append((buyer, "B2B", "true"))
        return sample_book(self.path, sales, profiles)

    def test_future_and_undated_catalog_links_cannot_promote_hybrid(self):
        links = [
            {"anchor_item_id": "anchor", "item_id": "a", "priority": 1},
            {"anchor_item_id": "anchor", "item_id": "b", "priority": 1, "known_at": "2026-08-04", "effective_at": "2026-07-20"},
            {"anchor_item_id": "anchor", "item_id": "c", "priority": 1, "known_at": "2026-07-20", "effective_at": "2026-08-04"},
            {"anchor_item_id": "anchor", "item_id": "target", "priority": 0.9, "known_at": "2026-07-20"},
        ]
        report = run_backtest(self.validation_book(), links)
        self.assertEqual(report["train_validation"]["eligible_links"], 0)
        self.assertEqual(report["train_validation"]["selected_mode"], "B1")
        methods = report["cohorts"]["B"]["all"]["methods"]
        self.assertEqual(methods["B1"]["candidate_recall_pct"], 100.0)
        self.assertEqual(methods["B2_same_pool"]["hits"], 1)

    def test_historically_known_links_can_promote_hybrid_on_a_strict_gain(self):
        links = [
            {"anchor_item_id": "anchor", "item_id": item, "priority": priority,
             "known_at": "2026-07-31", "effective_at": "2026-07-20"}
            for item, priority in (("a", 1), ("b", 1), ("c", 1), ("target", 0.9))
        ]
        report = run_backtest(self.validation_book(), links)
        validation = report["train_validation"]
        self.assertEqual(validation["selected_mode"], "B2")
        self.assertEqual(validation["B1_precision_at_3_pct"], 0.0)
        self.assertEqual(validation["B2_precision_at_3_pct"], 33.33)
        methods = report["cohorts"]["B"]["all"]["methods"]
        self.assertEqual(methods["B1_same_pool"]["mean_pool_size"], methods["B2_same_pool"]["mean_pool_size"])
        self.assertEqual(methods["B1_same_pool"]["hits"], 0)
        self.assertEqual(methods["B2_same_pool"]["hits"], 1)

    def test_links_recorded_on_first_validation_day_in_moscow_are_future(self):
        links = [{"anchor_item_id": "anchor", "item_id": "target", "priority": 1,
                  "known_at": "2026-08-03T02:00:00+03:00", "effective_at": "2026-07-20"}]
        validation = run_backtest(self.validation_book(), links)["train_validation"]
        self.assertEqual(validation["eligible_links"], 0)
