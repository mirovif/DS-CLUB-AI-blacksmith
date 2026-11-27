"""Use the shared candidate and ranking pipeline for the synthetic storefront."""

from copy import copy
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import Element, ElementTree, SubElement

from softline_candidates import BUYER_PARAMS, CandidateService, Context, Rule
from softline_candidates.catalog import MOSCOW, CatalogSnapshot, SalesItem
from softline_candidates.ranking_adapter import basket_neighbors, build_and_rank, fit_retrieval_sources, storefront_card

from .purchases import PurchaseIndex


CLIENT_TYPES = {"legal_entity": "ЮЛ", "individual": "ФЛ", "entrepreneur": "ИП"}
VENDOR = "Гранит"


class DemoCatalog:
    def __init__(self, fixture, *, training, extra_rules=()):
        sales, cutoff = training["sales"], training["cutoff"]
        self.purchase_index = PurchaseIndex.from_sales(sales, cutoff)
        self.transitions, self.titles = fit_retrieval_sources(sales, cutoff)
        offers = {offer["offer_id"]: offer for offer in fixture["offers"]}
        self.review_profiles = {profile["id"]: profile for profile in fixture["profiles"]
                                if "buyer_organization" in profile}
        items = {
            purchase["item_id"]: SalesItem(purchase["item_id"], purchase.get("sku", ""), purchase["name"], "")
            for profile in fixture["profiles"] for purchase in profile["purchases"]
        }
        items.update({offer["item_id"]: SalesItem(offer["item_id"], offer["sku"], offer["name"], "")
                      for offer in offers.values() if offer.get("item_id")})

        # The dated fixture models a single day instead of pretending to have live prices.
        date = max(offer["checked_at"] for offer in offers.values())
        self.as_of = datetime.fromisoformat(fixture.get("catalog_as_of", date))
        feed = Element("yml_catalog", date=date)
        shop = SubElement(feed, "shop")
        currencies = SubElement(shop, "currencies")
        for currency in sorted({offer["currency"] for offer in offers.values()}):
            SubElement(currencies, "currency", id=currency, rate="1")
        feed_offers = SubElement(shop, "offers")
        for offer in offers.values():
            node = SubElement(feed_offers, "offer", id=offer["offer_id"],
                              available=str(offer["available"]).lower())
            if "group_id" in offer:
                node.set("group_id", offer["group_id"])
            for tag, value in (("vendor", offer.get("vendor", VENDOR)), ("vendorCode", offer["sku"]), ("name", offer["name"]),
                               ("price", offer["amount"]), ("currencyId", offer["currency"])):
                SubElement(node, tag).text = str(value)
            for buyer in offer["organization_types"]:
                SubElement(node, "param", name="Пользователь").text = BUYER_PARAMS[CLIENT_TYPES[buyer]]
            for field, values in offer.get("catalog_params", {}).items():
                for value in values:
                    SubElement(node, "param", name=field).text = value
        with TemporaryDirectory() as directory:
            path = Path(directory) / "demo.yml"
            ElementTree(feed).write(path, encoding="utf-8")
            self.snapshot = CatalogSnapshot(path, list(items.values()))

        rules = []
        for link in fixture["relations"]:
            anchor = items[link["anchor_item_id"]]
            offer = offers[link["offer_id"]]
            relation = "standalone_addon" if link["relation_type"] == "independent_addon" else link["relation_type"]
            verified_on = datetime.fromisoformat(link["checked_at"]).astimezone(MOSCOW).date()
            target = ({"target_item_id": offer["item_id"]} if offer.get("item_id")
                      else {"target_vendor": VENDOR, "target_name": offer["name"]})
            requirements = {key: (link[f"required_{key}"],) for key in ("release", "platform")
                            if link.get(f"required_{key}")}
            rules.append(Rule(
                f"{anchor.item_id}:{offer['offer_id']}", (anchor.name,), relation, link["fact"],
                link["source_url"], verified_on, **target, requirements=requirements, priority=link["priority"],
            ))
        self.candidates = CandidateService((*rules, *extra_rules))

    def context(self, profile):
        reviewed = self.review_profiles.get(profile["id"], {})
        facts = {item["item_id"]: item for item in reviewed.get("purchases", ())}
        purchases = {item["item_id"]: facts.get(item["item_id"], {}) | item for item in profile["purchases"]}
        return Context(tuple(purchases), profile["group"], CLIENT_TYPES.get(profile["organization_type"]),
                       organization_type=reviewed.get("buyer_organization"), anchor_attributes=purchases)

    @staticmethod
    def price_unit(snapshot, offer_id):
        if snapshot.offers[offer_id].attributes("Единица цены") == ("address",):
            return {"amount_unit": "address"}
        return {}

    def snapshot_for(self, overrides):
        if not overrides:
            return self.snapshot
        snapshot = copy(self.snapshot)
        snapshot.offers = snapshot.offers | {
            offer_id: replace(snapshot.offers[offer_id], amount=Decimal(str(offer["amount"])))
            for offer_id, offer in overrides.items()
        }
        return snapshot

    def select(self, profile, overrides):
        context = self.context(profile)
        history = context.history
        neighbors = [*basket_neighbors(self.purchase_index, history), *self.transitions.neighbors(history),
                     *self.titles.neighbors(history)]
        snapshot = self.snapshot_for(overrides)
        result = build_and_rank(self.candidates, context, neighbors, snapshot, "demo", as_of=self.as_of,
                                purchase_index=self.purchase_index, limit_retrieval=True, text_weight=0.0)
        cards = []
        for card in result["cards"]:
            offer_id = card["offer_id"]
            current = overrides.get(offer_id)
            cards.append(dict(card, sku=snapshot.offers[offer_id].vendor_code,
                              checked_at=current["checked_at"] if current else card["checked_at"],
                              **self.price_unit(snapshot, offer_id)))
        return {
            "cards": cards,
            "graph": build_graph(result, context.anchor_attributes, snapshot.sales),
            "rejected": [
                {"offer_id": row["offer_id"], "item_id": row["item_id"], "name": candidate_name(row, snapshot.sales),
                 "reason_code": row["reason_code"]}
                for row in result["excluded"]
            ],
        }

    def read_offer(self, profile, overrides, card, *, evidence=False):
        offer_id = card["offer_id"]
        lookup = self.candidates.get_offer_evidence if evidence else self.candidates.check_offer
        snapshot = self.snapshot_for(overrides)
        live = lookup(
            offer_id, self.context(profile), snapshot, as_of=self.as_of,
            previous_price=(card["amount_decimal"], card["feed_currency"]),
        )
        result = {"offer_id": offer_id, "offer_status": live["status"]}
        if live["status"] == "excluded":
            return result | {"status": "changed", "reason_code": live["reason_code"]}
        current = storefront_card(live)
        if offer_id in overrides:
            current["checked_at"] = overrides[offer_id]["checked_at"]
        price = {key: current[key] for key in ("amount", "amount_decimal", "currency", "checked_at")}
        price.update(self.price_unit(snapshot, offer_id))
        if live["status"] == "price_changed":
            return result | price | {"status": "changed"}
        if current["version"] != card["version"]:
            return result | {"status": "changed"}
        if evidence:
            return result | {"status": "ok", "id": f"{offer_id}:{current['version']}",
                             "verified_evidence_id": current["evidence"][0]["evidence_id"],
                             **{key: current[key] for key in ("fact", "source_url", "checked_at")}}
        return result | price | {"status": "ok", "label": current["name"]}


def candidate_name(row, items):
    item = items.get(row["item_id"])
    return row.get("name") or (item.name if item else row["offer_id"] or row["item_id"])


def build_graph(result, purchases, items):
    nodes, edges = {}, []
    for row in [*result["candidates"], *result["excluded"]]:
        offer_node = f"offer:{row['offer_id']}" if row["offer_id"] else f"item:{row['item_id']}"
        nodes[offer_node] = {"id": offer_node, "label": candidate_name(row, items), "kind": "offer"}
        reason = row["reason_code"]
        for anchor in row["anchor_item_ids"]:
            anchor_node = f"anchor:{anchor}"
            nodes[anchor_node] = {"id": anchor_node, "label": purchases[anchor]["name"], "kind": "anchor"}
            matching = [fact for fact in row["evidence"] if fact["anchor_item_id"] == anchor]
            if not matching and not reason:
                continue
            for fact in matching or [{}]:
                edge = {"from": anchor_node, "to": offer_node, "accepted": reason is None,
                        "label": fact.get("relation_type") or row["relation_type"] or "",
                        "source_url": fact.get("source_url")}
                if reason:
                    edge["reason_code"] = reason
                else:
                    edge.update(fact=fact["fact"], checked_at=row["checked_at"])
                edges.append(edge)
    return {"nodes": list(nodes.values()), "edges": edges}
