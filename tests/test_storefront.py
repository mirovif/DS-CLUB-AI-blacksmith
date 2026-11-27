import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from softline.__main__ import service
from softline.explanations import ModelResult


TEST_DATABASE = os.environ.get("SOFTLINE_TEST_DATABASE_URL")


class StorefrontIntegrationTests(unittest.TestCase):
    def setUp(self):
        with patch.dict(os.environ, {"DATABASE_URL": ""}):
            self.app = service(False)

    def select(self, profile):
        return self.app.recommendations(self.app.open_session(profile))

    def test_catalog_admission_and_priority_reach_the_storefront(self):
        business = self.select("b2b")
        cards = business["cards"]
        self.assertEqual([card["offer_id"] for card in cards],
                         ["offer-b2b-backup", "offer-b2b-gateway", "offer-b2b-audit"])
        self.assertEqual(cards[0]["sku"], "GRN-B2B-BKP-20")
        self.assertIsNone(cards[-1]["item_id"])
        self.assertEqual({row["reason_code"] for row in business["rejected"]},
                         {"unavailable", "wrong_client_type"})
        self.assertTrue(any(edge["source_url"] for edge in business["graph"]["edges"] if edge["accepted"]))
        self.assertEqual(len(self.select("b2c")["cards"]), 2)
        self.assertEqual(self.select("empty")["cards"], [])

    def test_price_change_during_model_call_invalidates_only_the_changed_card(self):
        session = self.app.open_session("b2b")
        first, second, _ = self.app.recommendations(session)["cards"]

        checked_at = "2026-11-27T10:00:00+00:00"

        def model(facts, intent):
            with patch("softline.app.timestamp", return_value=checked_at):
                self.app.change_snapshot(session, "price_change")
            return ModelResult({"template_id": intent, "evidence_ids": [facts[0]["id"]]}, [{}])

        self.app.model = model
        foreign = self.app.open_session("b2b")
        self.assertEqual(self.app.explanation(foreign, first["offer_ref"], "why")["status"], "forbidden")
        result = self.app.explanation(session, first["offer_ref"], "compare")
        self.assertEqual(result["status"], "changed")
        self.assertEqual(result["remove_offer_refs"], [first["offer_ref"]])
        updated = self.app.recommendations(session)["cards"]
        self.assertNotEqual(updated[0]["version"], first["version"])
        self.assertEqual(updated[0]["amount"], first["amount"] + 150)
        self.assertEqual(updated[0]["checked_at"], checked_at)
        self.assertEqual(updated[1]["checked_at"], second["checked_at"])
        self.assertEqual(updated[1]["version"], second["version"])
        self.assertEqual(self.app.recommendations(foreign)["cards"][0]["amount"], first["amount"])


@unittest.skipUnless(TEST_DATABASE, "SOFTLINE_TEST_DATABASE_URL is required for PostgreSQL integration")
class PostgresStorefrontTests(unittest.TestCase):
    def test_purchases_drive_cards_and_journal_survives_startup(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        schema_name = f"test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)
        with psycopg.connect(TEST_DATABASE, autocommit=True) as admin:
            admin.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
            self.addCleanup(self.drop_schema, schema)

        test_dsn = make_conninfo(TEST_DATABASE, options=f"-csearch_path={schema_name}")
        with patch.dict(os.environ, {"DATABASE_URL": test_dsn}):
            app = service(False)
            session = app.open_session("b2b")
            decision = app.recommendations(session)
            card = decision["cards"][0]
            for _ in range(2):
                app.impressions(session, decision["decision_id"], [card["offer_ref"]])
            self.assertEqual(app.explanation(session, card["offer_ref"], "why")["status"], "ok")
            with app.store.connection() as conn:
                conn.execute("UPDATE purchases SET release = 'unknown' WHERE profile_id = 'b2b'")
            restarted = service(False)

        with restarted.store.connection() as conn:
            events = conn.execute(
                "SELECT event, details FROM demo_events WHERE decision_id = %s ORDER BY id",
                (decision["decision_id"],),
            ).fetchall()
        self.assertEqual([row["event"] for row in events], ["recommendation_decision", "impression", "explanation"])
        self.assertNotIn(card["offer_ref"], json.dumps(events))
        self.assertEqual(events[-1]["details"]["cost"]["amount"], 0)
        updated = restarted.recommendations(restarted.open_session("b2b"))
        self.assertEqual(len(updated["profile"]["purchases"]), 1)
        self.assertNotIn(card["offer_id"], [offer["offer_id"] for offer in updated["cards"]])

    @staticmethod
    def drop_schema(schema):
        import psycopg
        from psycopg import sql

        with psycopg.connect(TEST_DATABASE, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))


if __name__ == "__main__":
    unittest.main()
