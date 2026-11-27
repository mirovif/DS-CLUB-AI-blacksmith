import json
import os
import unittest
from http.client import HTTPConnection
from threading import Thread
from unittest.mock import patch
from uuid import uuid4

from softline.__main__ import service
from softline.agent import ToolAgent
from softline.app import create_server
from softline.demo_catalog import build_and_rank, fit_retrieval_sources

from test_agent import Script, calls, finish


TEST_DATABASE = os.environ.get("SOFTLINE_TEST_DATABASE_URL")


@unittest.skipUnless(TEST_DATABASE, "SOFTLINE_TEST_DATABASE_URL is required for HTTP with PostgreSQL")
class PostgresHttpIntegrationTest(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo

        schema_name = f"http_test_{uuid4().hex}"
        schema = sql.Identifier(schema_name)

        def schema_command(command):
            with psycopg.connect(TEST_DATABASE, autocommit=True) as db:
                db.execute(command.format(schema))

        schema_command(sql.SQL("CREATE SCHEMA {}"))
        self.addCleanup(schema_command, sql.SQL("DROP SCHEMA {} CASCADE"))
        dsn = make_conninfo(TEST_DATABASE, options=f"-csearch_path={schema_name}")
        with (
            patch.dict(os.environ, {"DATABASE_URL": dsn}),
            patch("softline.demo_catalog.fit_retrieval_sources", wraps=fit_retrieval_sources) as fit,
        ):
            self.app = service(False)
        fit.assert_called_once()

        self.server = create_server(self.app, port=0)
        self.addCleanup(self.server.server_close)
        thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, data=None, *, cookie=None, expected=200):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if cookie:
            headers["Cookie"] = cookie
        try:
            connection.request(method, path, json.dumps(data) if data is not None else None, headers)
            response = connection.getresponse()
            payload = json.loads(response.read())
            self.assertEqual(response.status, expected, payload)
            return payload, response.getheader("Set-Cookie")
        finally:
            connection.close()

    def open_b2b(self):
        _, cookie = self.request("POST", "/api/session", {"profile_id": "b2b"})
        return cookie.split(";", 1)[0]

    def test_retrieval_and_agent_use_postgres_session_and_current_offer(self):
        self.request("GET", "/healthz")
        with self.app.store.connection() as db:
            db.execute("UPDATE profiles SET name = %s WHERE id = 'b2b'", ("B2B PostgreSQL",))
        cookie = self.open_b2b()
        with patch("softline.demo_catalog.build_and_rank", wraps=build_and_rank) as rank:
            decision, _ = self.request("GET", "/api/recommendations", cookie=cookie)
        rank.assert_called_once()
        args, options = rank.call_args
        self.assertEqual((args[4], options["limit_retrieval"], options["text_weight"]), ("demo", True, 0.0))
        self.assertIs(options["purchase_index"], self.app.catalog.purchase_index)
        self.assertEqual(decision["profile"]["name"], "B2B PostgreSQL")
        self.assertEqual(args[1].history, ("item-b2b-core",))
        self.assertEqual(decision["profile"]["purchases"][0]["release"], "2.0")

        cards = {card["offer_id"]: card for card in decision["cards"]}
        self.assertEqual(set(cards["offer-b2b-backup"]["sources"]),
                         {"catalog_rule", "co_purchase", "sequential_purchase", "tfidf_title"})
        self.assertEqual({(signal["source"], signal["score"])
                          for signal in cards["offer-b2b-backup"]["historical_signals"]},
                         {("co_purchase", 1), ("sequential_purchase", 2)})
        self.assertGreater(cards["offer-b2b-backup"]["text_signals"][0]["score"], 0)
        card = cards["offer-b2b-audit"]
        self.assertIsNone(card["item_id"])
        self.assertEqual((card["amount"], card["currency"], card["available"]), (3200, "RUB", True))
        why = {"intent": "why", "offer_ref": card["offer_ref"]}
        check_selected = calls(("check_offer", {"offer_key": "selected"}))

        model = Script([
            check_selected,
            calls(("get_offer_evidence", {"offer_key": "selected"})),
            lambda messages: finish("why_compact", [json.loads(messages[-1]["content"])["id"]]),
            check_selected,
        ])
        self.app.model = ToolAgent(model)
        candidates = self.app.catalog.candidates
        with (
            patch.object(candidates, "check_offer", wraps=candidates.check_offer) as check,
            patch.object(candidates, "get_offer_evidence", wraps=candidates.get_offer_evidence) as evidence,
        ):
            foreign, _ = self.request("POST", "/explanations", why, cookie=self.open_b2b(), expected=403)
            self.assertEqual(foreign["tool_trace"], [])
            check.assert_not_called()

            result, _ = self.request("POST", "/explanations", why, cookie=cookie)
            self.assertEqual((result["status"], result["model_status"], result["fallback"]), ("ok", "ok", False))
            self.assertEqual([call.args[0] for call in check.call_args_list], ["offer-b2b-audit"] * 2)
            evidence.assert_called_once()
            self.assertEqual(evidence.call_args.args[0], "offer-b2b-audit")
            self.assertEqual(result["tool_trace"][1]["verified_evidence_id"], card["evidence"][0]["evidence_id"])
            retrieved = json.loads(model.inputs[2][0][-1]["content"])
            self.assertEqual(retrieved["fact"], card["fact"])
            self.assertIn(retrieved["fact"], result["text"])

            self.request("POST", "/api/demo/snapshot", {"action": "price_change", "offer_ref": card["offer_ref"]},
                         cookie=cookie)
            stale, _ = self.request("POST", "/explanations", why, cookie=cookie)
            evidence.assert_called_once()
            self.assertEqual(check.call_args.args[0], "offer-b2b-audit")

        self.assertEqual(stale["status"], "changed")
        self.assertEqual(stale["remove_offer_refs"], [card["offer_ref"]])
        self.assertNotIn("3200", stale["text"])
        self.assertEqual(stale["tool_trace"], [{
            "name": "check_offer", "status": "changed", "offer_id": "offer-b2b-audit",
            "offer_status": "price_changed", "amount_decimal": "3350", "currency": "RUB",
        }])
        refreshed, _ = self.request("GET", "/api/recommendations", cookie=cookie)
        new_card = next(row for row in refreshed["cards"] if row["offer_id"] == card["offer_id"])
        self.assertEqual(new_card["amount"], 3350)
        self.assertNotEqual(new_card["offer_ref"], card["offer_ref"])

        with self.app.store.connection() as db:
            events = db.execute("SELECT event FROM demo_events WHERE decision_id = %s ORDER BY id",
                                (decision["decision_id"],)).fetchall()
            self.assertEqual([row["event"] for row in events], ["recommendation_decision", "explanation", "explanation"])
            db.execute("UPDATE purchases SET release = 'unknown' WHERE profile_id = 'b2b'")
        after_profile_update, _ = self.request("GET", "/api/recommendations", cookie=cookie)
        self.assertEqual(after_profile_update["profile"]["purchases"][0]["release"], "unknown")
        self.assertNotIn("offer-b2b-backup", [row["offer_id"] for row in after_profile_update["cards"]])
