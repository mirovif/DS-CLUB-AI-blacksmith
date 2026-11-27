"""Candidate retrieval and offer checks for the Softline account page.

Backend integration
    Reuse a CandidateService with reviewed rules and a CatalogSnapshot bound to
    the v5 item universe. Supply a Context from the authorized session, a list
    of Neighbor(anchor_item_id, item_id, score, source) records from ML and a
    timezone-aware as_of. Replace the snapshot when a new feed is loaded.
    If organization_type or a compatibility attribute is unknown, omit it.

Ranker input
    build_candidates returns candidates, excluded and diagnostics. Use item_id
    as the identity in backtest and offer_id in demo. An offer outside the
    resolved sales catalog has item_id=None. All rows carry anchor_item_ids,
    sources and evidence. historical_signals contains the original scores and
    their anchors. For backtest the caller supplies profile and rule attributes
    known at the evaluation cutoff. The result is in stable identifier order.

Explanation tools
    On a request authorized for the current decision and account, call
    get_offer_evidence(offer_ref, context, latest_snapshot, previous_price=...)
    with the demo offer_id. Send verified evidence and commerce fields to the
    agent subject to status: eligible, price_changed or excluded. amount is a
    decimal string and previous_price is the prior (amount, currency) pair.
    Exclusions carry a reason_code and suppress the price. available is the
    observation at snapshot_at. get_alternatives returns the same eligible
    pool for the session, omitting the requested offer. Backend owns access
    checks and the purchase flow.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from math import isfinite
from decimal import Decimal
from typing import Iterable, Literal

from .catalog import CatalogSnapshot, MOSCOW, Offer, normalize_name, normalize_sku

TRAIN_END = date(2026, 8, 31)
TEXT_SOURCE = "tfidf_title"


@dataclass(frozen=True)
class Context:
    history: tuple[str, ...]
    client_group: str | None = None
    client_type: str | None = None
    organization_type: str | None = None
    industry: str | None = None
    segment: str | None = None
    anchor_item_id: str | None = None
    scenario: str = "home"
    anchor_attributes: dict[str, dict[str, str]] = field(default_factory=dict)


@dataclass(frozen=True)
class Neighbor:
    anchor_item_id: str
    item_id: str
    score: float
    source: str = "co_purchase"


@dataclass(frozen=True)
class Rule:
    rule_id: str
    anchor_names: tuple[str, ...]
    relation_type: Literal["dependent_addon", "support", "standalone_addon", "replacement"]
    fact: str
    source_url: str
    verified_on: date
    target_vendor: str = ""
    target_name: str = ""
    target_item_id: str | None = None
    requirements: dict[str, tuple[str, ...]] = field(default_factory=dict)
    backtest_enabled: bool = False
    supporting_urls: tuple[str, ...] = ()
    anchor_skus: tuple[str, ...] = ()
    target_group_id: str = ""
    offer_requirements: dict[str, tuple[str, ...]] = field(default_factory=dict)
    priority: float = 0.0

    def __post_init__(self):
        if not isfinite(self.priority) or self.priority < 0:
            raise ValueError("Catalog priority must be finite and nonnegative")
        has_offer_key = bool(self.target_vendor and self.target_name)
        if has_offer_key == bool(self.target_item_id):
            raise ValueError("Specify a sales item or an exact vendor and offer name")
        if not self.anchor_names or not self.fact.strip() or not self.source_url.strip():
            raise ValueError("A rule requires an anchor, a fact and its source")
        if self.relation_type not in {"dependent_addon", "support", "standalone_addon", "replacement"}:
            raise ValueError("Unsupported relation type")
        if self.relation_type in {"dependent_addon", "support", "replacement"} and not self.requirements:
            raise ValueError("This relation requires explicit compatibility or eligibility conditions")
        if any(not key or not values or any(not normalize_name(value) for value in values)
               for key, values in (*self.requirements.items(), *self.offer_requirements.items())):
            raise ValueError("Rule conditions require concrete values")
        if (self.target_group_id or self.offer_requirements) and not has_offer_key:
            raise ValueError("Offer scope and requirements need a catalog target")
        if self.backtest_enabled and (not self.target_item_id or self.verified_on > TRAIN_END):
            raise ValueError("Backtest rules require a historical item ID and verification by the train cutoff")

    def in_offer_scope(self, offer: Offer) -> bool:
        return normalize_name(offer.vendor) == normalize_name(self.target_vendor) and (
            not self.target_group_id or offer.group_id == self.target_group_id
        )


BUYER_PARAMS = {
    "ФЛ": "Физлицо", "ЮЛ": "Юрлицо", "ИП": "ИП",
}
BUYER_GROUPS = {"ФЛ": "B2C", "ЮЛ": "B2B", "ИП": "B2B"}
UNKNOWN_PARAMS = {"не определено", "другое или отсутствует"}
ORGANIZATIONS = {"коммерческая", "академическая", "государственная", "некоммерческая", "для дома"}


class CandidateService:
    def __init__(self, rules: Iterable[Rule], max_snapshot_age: timedelta = timedelta(hours=24)):
        if max_snapshot_age <= timedelta(0):
            raise ValueError("max_snapshot_age must be positive")
        self.max_snapshot_age = max_snapshot_age
        self.rules = defaultdict(list)
        rule_ids = set()
        for rule in rules:
            if rule.rule_id in rule_ids:
                raise ValueError(f"Duplicate rule ID {rule.rule_id}")
            rule_ids.add(rule.rule_id)
            for name in {normalize_name(name) for name in rule.anchor_names}:
                self.rules[name].append(rule)

    def build_candidates(self, context: Context, purchase_neighbors: Iterable[Neighbor],
                         catalog_snapshot: CatalogSnapshot, mode: Literal["backtest", "demo"],
                         *, as_of: datetime | None = None) -> dict:
        """Return a deduplicated, unranked pool and exclusions as JSON-ready data."""
        if mode not in {"backtest", "demo"}:
            raise ValueError(f"Unsupported mode: {mode}")
        snapshot = catalog_snapshot
        checked_at = self._checked_at(as_of)
        history = set(context.history)
        anchors = self._anchors(context)
        paths = defaultdict(list)
        for neighbor in purchase_neighbors:
            if neighbor.anchor_item_id in anchors:
                paths[("item_id", neighbor.item_id)].append({
                    "source": neighbor.source,
                    "relation_type": "text_similarity" if neighbor.source == TEXT_SOURCE else "historical_association",
                    "anchor_item_id": neighbor.anchor_item_id, "score": neighbor.score,
                })
        for key, path in self._catalog_paths(context, snapshot, mode, checked_at):
            paths[key].append(path)

        passed, rejected = [], []
        if mode == "backtest":
            for (_, item_id), evidence in sorted(paths.items()):
                item = snapshot.sales.get(item_id)
                if item_id in history:
                    reason = "already_bought"
                elif item is None:
                    reason = "outside_sales_universe"
                else:
                    reason = self._relation_error(evidence, allow_historical=True)
                record = self._record(snapshot, checked_at, evidence, item_id=item_id)
                if reason:
                    rejected.append(record | {"status": "excluded", "reason_code": reason})
                    continue
                passed.append(record | {
                    "status": "eligible", "reason_code": None,
                    "catalog_match": snapshot.matches[item_id].status,
                    "product_group": item.product_group,
                })
        else:
            by_offer = defaultdict(list)
            for (id_type, identifier), evidence in sorted(paths.items()):
                if id_type == "offer_id":
                    by_offer[identifier].extend(evidence)
                    continue
                match = snapshot.matches.get(identifier)
                reason = None
                if identifier in history:
                    reason = "already_bought"
                elif not match or match.status == "unmatched":
                    reason = "offer_not_found" if not match or not match.options else "unconfirmed_match"
                elif match.status == "ambiguous":
                    reason = "ambiguous_match"
                if reason:
                    rejected.append(self._record(snapshot, checked_at, evidence, item_id=identifier) |
                                    {"status": "excluded", "reason_code": reason,
                                     "match_options": match.options if match else {}})
                else:
                    by_offer[match.offer_id].extend(evidence)
            for offer_id, evidence in sorted(by_offer.items()):
                record = self._demo_offer(offer_id, context, snapshot, checked_at, evidence)
                (rejected if record["reason_code"] else passed).append(record)

        return {
            "mode": mode, "snapshot_id": snapshot.snapshot_id,
            "snapshot_at": snapshot.snapshot_at.isoformat() if snapshot.snapshot_at else None,
            "checked_at": checked_at.isoformat(), "candidates": passed, "excluded": rejected,
            "diagnostics": {
                "proposed_paths": sum(len(evidence) for evidence in paths.values()),
                "considered": len(passed) + len(rejected), "passed": len(passed),
                "excluded_by_reason": dict(Counter(record["reason_code"] for record in rejected)),
                "catalog_only_passed": sum(
                    not record["historical_support"] and not record["text_signals"] for record in passed
                ),
            },
        }

    def check_offer(self, offer_ref: str, context: Context, snapshot: CatalogSnapshot, *,
                    as_of: datetime | None = None,
                    previous_price: tuple[str, str] | None = None) -> dict:
        checked_at = self._checked_at(as_of)
        evidence = [path for key, path in self._catalog_paths(context, snapshot, "demo", checked_at)
                    if key == ("offer_id", offer_ref)
                    or (key[0] == "item_id" and key[1] in snapshot.sales_by_offer.get(offer_ref, ()))]
        record = self._demo_offer(offer_ref, context, snapshot, checked_at, evidence)
        if previous_price and record["status"] == "eligible":
            amount, currency = previous_price
            if (Decimal(record["amount"]), record["currency"]) != (Decimal(amount), currency):
                record["status"] = "price_changed"
        return record

    def get_offer_evidence(self, offer_ref: str, context: Context, snapshot: CatalogSnapshot, *,
                           as_of: datetime | None = None,
                           previous_price: tuple[str, str] | None = None) -> dict:
        return self.check_offer(offer_ref, context, snapshot, as_of=as_of, previous_price=previous_price)

    def get_alternatives(self, offer_ref: str, context: Context, snapshot: CatalogSnapshot, *,
                         as_of: datetime | None = None) -> list[dict]:
        result = self.build_candidates(context, (), snapshot, "demo", as_of=as_of)
        return [record for record in result["candidates"] if record["offer_id"] != offer_ref]

    @staticmethod
    def _checked_at(as_of: datetime | None) -> datetime:
        checked_at = as_of if as_of is not None else datetime.now(MOSCOW)
        if checked_at.utcoffset() is None:
            raise ValueError("as_of must include a timezone")
        return checked_at

    @staticmethod
    def _anchors(context: Context) -> set[str]:
        history = set(context.history)
        return history & {context.anchor_item_id} if context.anchor_item_id else history

    def _catalog_paths(self, context, snapshot, mode, checked_at):
        for anchor in sorted(self._anchors(context) & snapshot.sales.keys()):
            rules = {rule.rule_id: rule for name in snapshot.sales[anchor].names()
                     for rule in self.rules.get(normalize_name(name), ())}
            for _, rule in sorted(rules.items()):
                if mode == "backtest" and not rule.backtest_enabled:
                    continue
                if rule.verified_on > checked_at.astimezone(MOSCOW).date():
                    continue
                if rule.anchor_skus and normalize_sku(snapshot.sales[anchor].sku) not in {
                    normalize_sku(sku) for sku in rule.anchor_skus
                }:
                    continue
                if rule.target_item_id:
                    yield ("item_id", rule.target_item_id), self._rule_evidence(context, anchor, rule)
                else:
                    key = (normalize_name(rule.target_vendor), normalize_name(rule.target_name))
                    for offer_id in snapshot.by_identity.get(key, ()):
                        offer = snapshot.offers[offer_id]
                        if rule.in_offer_scope(offer):
                            yield ("offer_id", offer_id), self._offer_evidence(context, anchor, rule, offer)

    @staticmethod
    def _rule_evidence(context: Context, anchor: str, rule: Rule) -> dict:
        attributes = context.anchor_attributes.get(anchor, {})
        missing, mismatched = [], []
        for field_name, allowed in rule.requirements.items():
            value = normalize_name(attributes.get(field_name) or "")
            if not value:
                missing.append(field_name)
            elif value not in {normalize_name(allowed_value) for allowed_value in allowed}:
                mismatched.append(field_name)
        state = ("incompatible" if mismatched else "unknown_compatibility" if missing else
                 "confirmed" if rule.requirements else "not_required")
        return {
            "source": "catalog_rule", "rule_id": rule.rule_id, "anchor_item_id": anchor,
            "relation_type": rule.relation_type, "compatibility": state,
            "fact": rule.fact, "source_url": rule.source_url, "verified_on": rule.verified_on.isoformat(),
            "priority": rule.priority,
            "supporting_urls": rule.supporting_urls,
            "conditions": rule.requirements, "missing_conditions": missing,
            "mismatched_conditions": mismatched,
        }

    @staticmethod
    def _offer_evidence(context: Context, anchor: str, rule: Rule, offer: Offer) -> dict:
        path = CandidateService._rule_evidence(context, anchor, rule)
        if not rule.offer_requirements:
            return path
        verified = {}
        for name, expected in rule.offer_requirements.items():
            facts = offer.attributes(name)
            actual = {normalize_name(value) for value in facts} - UNKNOWN_PARAMS - {""}
            approved_values = {normalize_name(value) for value in expected}
            if not actual:
                path["missing_conditions"].append(f"offer.{name}")
            elif actual.isdisjoint(approved_values):
                path["mismatched_conditions"].append(f"offer.{name}")
            else:
                verified[name] = tuple(value for value in facts if normalize_name(value) in approved_values)
        if path["mismatched_conditions"]:
            path["compatibility"] = "incompatible"
        elif path["missing_conditions"]:
            path["compatibility"] = "unknown_compatibility"
        else:
            path["compatibility"] = "confirmed"
            path["verified_offer_attributes"] = verified
            path["offer_conditions"] = rule.offer_requirements
        return path

    @staticmethod
    def _relation_error(evidence, *, allow_historical=False):
        states = {path.get("compatibility") for path in evidence}
        if states & {"confirmed", "not_required"} or (allow_historical and None in states):
            return None
        if "unknown_compatibility" in states:
            return "unknown_compatibility"
        if "incompatible" in states:
            return "incompatible"
        return "unverified_relation"

    @staticmethod
    def _record(snapshot, checked_at, evidence, *, item_id=None, offer_id=None):
        approved = [path for path in evidence if path.get("compatibility") in {"confirmed", "not_required"}]
        historical = [path for path in evidence if path.get("relation_type") == "historical_association"]
        text = [path for path in evidence if path.get("relation_type") == "text_similarity"]
        # Retrieval signals travel separately from verified compatibility facts.
        relations = sorted({path["relation_type"] for path in approved})
        relation_type = relations[0] if len(relations) == 1 else None
        if not relations:
            if historical:
                relation_type = "historical_association"
            elif text:
                relation_type = "text_similarity"
        identity = f"offer:{offer_id}" if offer_id is not None else f"item:{item_id}"
        return {
            "item_id": item_id, "offer_id": offer_id,
            "anchor_item_ids": sorted({path["anchor_item_id"] for path in evidence}),
            "sources": sorted({path["source"] for path in evidence}),
            "historical_support": bool(historical), "historical_signals": historical, "text_signals": text,
            "relation_type": relation_type, "relation_types": relations,
            "compatibility": ("confirmed" if any(p["compatibility"] == "confirmed" for p in approved)
                              else "not_required" if approved else None),
            "evidence": [
                path | {"evidence_id": f"{identity}:{path['anchor_item_id']}:{path['rule_id']}"}
                for path in approved
            ],
            "relation_diagnostics": [
                {key: path[key] for key in ("rule_id", "compatibility", "missing_conditions", "mismatched_conditions")}
                for path in evidence if path.get("compatibility") in {"incompatible", "unknown_compatibility"}
            ],
            "source_url": approved[0]["source_url"] if approved else None,
            "checked_at": checked_at.isoformat(), "snapshot_id": snapshot.snapshot_id,
            "snapshot_at": snapshot.snapshot_at.isoformat() if snapshot.snapshot_at else None,
        }

    def _demo_offer(self, offer_id, context, snapshot, checked_at, evidence):
        offer = snapshot.offers.get(offer_id)
        sales_ids = snapshot.sales_by_offer.get(offer_id, set())
        history = set(context.history)
        reason = None
        if not offer:
            reason = "offer_not_found"
        elif sales_ids & history:
            reason = "already_bought"
        elif snapshot.possible_sales_by_offer.get(offer_id, set()) & history:
            reason = "possible_already_bought"
        elif not snapshot.snapshot_at or not timedelta(0) <= checked_at - snapshot.snapshot_at <= self.max_snapshot_age:
            reason = "stale_snapshot"
        elif offer.available is not True:
            reason = "unavailable" if offer.available is False else "unknown_availability"
        elif offer.amount is None or not offer.currency or offer.currency not in snapshot.currencies:
            reason = "unconfirmed_price"
        else:
            reason = self._buyer_error(offer, context) or self._relation_error(evidence)

        record = self._record(snapshot, checked_at, evidence, offer_id=offer_id,
                              item_id=next(iter(sales_ids)) if len(sales_ids) == 1 else None)
        return record | {
            "status": "excluded" if reason else "eligible", "reason_code": reason,
            "name": offer.name if offer else None, "offer_url": offer.url if offer else None,
            "price_source_url": snapshot.source_url if not reason else None,
            "amount": str(offer.amount) if not reason else None,
            "currency": offer.currency if not reason else None, "available": offer.available if offer else None,
        }

    @staticmethod
    def _buyer_error(offer: Offer, context: Context) -> str | None:
        users = {normalize_name(value) for value in offer.params.get("Пользователь", ())} - UNKNOWN_PARAMS
        orgs = {normalize_name(value) for value in offer.params.get("Тип организации", ())} - UNKNOWN_PARAMS
        expected_group = BUYER_GROUPS.get(context.client_type)
        if expected_group and context.client_group and context.client_group != expected_group:
            return "wrong_client_type"
        if users:
            known_users = {normalize_name(value) for value in BUYER_PARAMS.values()}
            buyer = BUYER_PARAMS.get(context.client_type)
            if users - known_users or not buyer:
                return "unknown_client_type"
            if normalize_name(buyer) not in users:
                return "wrong_client_type"
        if orgs:
            org = normalize_name(context.organization_type or "")
            company_categories = {"коммерческая", "государственная", "некоммерческая"}
            group = context.client_group or expected_group
            if group == "B2C" and orgs <= company_categories:
                return "wrong_organization_type"
            if group == "B2B" and orgs == {"для дома"}:
                return "wrong_organization_type"
            if orgs - ORGANIZATIONS or org not in ORGANIZATIONS:
                return "unknown_organization_type"
            if org not in orgs:
                return "wrong_organization_type"
        return None
