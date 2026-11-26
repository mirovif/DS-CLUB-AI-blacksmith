from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from xml.etree.ElementTree import ParseError

from softline.catalog import CatalogIndex, read_feed, snapshot_feed


YML = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE yml_catalog SYSTEM "shops.dtd">
<yml_catalog date="2026-11-25 10:15"><shop><offers>
  <offer id="101" available="true">
    <name>Security Suite</name><model>Model A</model><vendor>Vendor</vendor>
    <sku>SKU-A</sku><vendorCode>VC-A</vendorCode><url>https://example.com/security-501/</url>
    <price>1250.50</price><oldprice>1550</oldprice><currencyId>RUR</currencyId>
    <param name="Пользователь">Юрлицо, ИП</param>
    <param name="Тип организации">Коммерческая</param>
    <param name="Редакция">Enterprise</param>
  </offer>
  <offer id="102" available="false">
    <name>Security Suite</name><model>Model B</model><vendor>Vendor</vendor>
    <sku>SKU-B</sku><vendorCode>VC-B</vendorCode><url>https://example.com/security-502/</url>
    <param name="Артикул">501</param><param name="Пользователь">не определено</param>
    <param name="Редакция">Personal</param><oldprice>1000</oldprice><currencyId>RUR</currencyId>
  </offer>
</offers></shop></yml_catalog>"""


class CatalogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)

    def test_reads_xml_and_gzip_by_signature_and_preserves_commercial_fields(self):
        xml = self.directory / "looks-compressed.gz"
        xml.write_text(YML, encoding="utf-8")
        compressed = self.directory / "looks-uncompressed.xml"
        compressed.write_bytes(gzip.compress(YML.replace("1250.50", "1500").encode("utf-8")))

        old, unavailable = read_feed(xml)
        updated, _ = read_feed(compressed)

        self.assertEqual(old["offer_id"], "101")
        self.assertEqual(old["catalog_date"], "2026-11-25 10:15")
        self.assertEqual(old["amount"], 1250.5)
        self.assertEqual(old["currency"], "RUB")
        self.assertEqual(old["currency_id"], "RUR")
        self.assertEqual(old["old_amount"], 1550)
        self.assertEqual(old["organization_types"], ["legal_entity", "sole_proprietor"])
        self.assertEqual(old["organization_label"], "Коммерческая")
        self.assertTrue(old["available"])
        self.assertEqual(updated["amount"], 1500)
        self.assertFalse(unavailable["available"])
        self.assertIsNone(unavailable["amount"])
        self.assertEqual(unavailable["organization_types"], [])

    def test_matches_exact_sku_vendor_code_and_url_article(self):
        source = self.directory / "feed.xml"
        source.write_text(YML.replace('<param name="Артикул">501</param>', ""), encoding="utf-8")
        index = CatalogIndex(read_feed(source))

        for item in [{"sku": "sku-a"}, {"sku": "VC-A"}, {"article": "501"}, {"offer_id": "101"}]:
            with self.subTest(item=item):
                self.assertEqual(index.match(item)["offer_id"], "101")
        self.assertEqual(index.get("101")["name"], "Security Suite")

    def test_rejects_ambiguous_or_conflicting_matches_and_requires_name_evidence(self):
        source = self.directory / "feed.xml"
        source.write_text(YML, encoding="utf-8")
        index = CatalogIndex(read_feed(source))

        collision = index.match({"sku": "501"})
        self.assertEqual(collision["status"], "ambiguous")
        self.assertIsNone(collision["offer_id"])
        self.assertEqual(collision["candidate_offer_ids"], ["101", "102"])
        self.assertEqual(index.match({"sku": "SKU-A", "model": "Model B"})["status"], "attribute_mismatch")
        self.assertEqual(index.match({"item_name": "security suite", "edition": "enterprise"})["offer_id"], "101")
        self.assertIsNone(index.match({"item_name": "security suite"})["offer_id"])
        self.assertEqual(index.match({"sku": "not-in-feed", "item_name": "security suite", "model": "Model A"})["status"], "unmatched")

    def test_snapshot_persists_url_utc_timestamp_checksum_and_count(self):
        source = self.directory / "source.yml.gz"
        source.write_bytes(gzip.compress(YML.encode("utf-8")))
        output = self.directory / "snapshots" / "saved.yml.gz"

        metadata = snapshot_feed(source.as_uri(), output)

        self.assertEqual(metadata, json.loads(output.with_name("saved.yml.gz.meta.json").read_text(encoding="utf-8")))
        self.assertEqual(metadata["url"], source.as_uri())
        self.assertEqual(metadata["sha256"], sha256(source.read_bytes()).hexdigest())
        self.assertEqual(datetime.fromisoformat(metadata["checked_at"]).utcoffset().total_seconds(), 0)
        self.assertEqual(metadata["offer_count"], 2)
        self.assertEqual(output.read_bytes(), source.read_bytes())

    def test_failed_download_preserves_last_valid_snapshot(self):
        source = self.directory / "source.xml"
        source.write_text(YML, encoding="utf-8")
        output = self.directory / "saved.xml"
        snapshot_feed(source.as_uri(), output)
        original = output.read_bytes()
        metadata = output.with_name("saved.xml.meta.json")
        original_metadata = metadata.read_bytes()
        source.write_text(YML.removesuffix("</yml_catalog>"), encoding="utf-8")

        with self.assertRaises(ParseError):
            snapshot_feed(source.as_uri(), output)

        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(metadata.read_bytes(), original_metadata)


if __name__ == "__main__":
    unittest.main()
