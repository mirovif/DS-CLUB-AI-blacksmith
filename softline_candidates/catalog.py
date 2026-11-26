"""Read the commerce snapshot and resolve historical identifiers."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation
import gzip
from hashlib import file_digest
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

MOSCOW = ZoneInfo("Europe/Moscow")
FEED_URL = "https://store.softline.ru/feeds/Mindbox.yml.gz"


def normalize_sku(value: str) -> str:
    return "".join(char for char in value.upper() if char.isalnum())


def normalize_name(value: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", value.casefold()))


def url_sku(url: str, offer_id: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.hostname != "store.softline.ru":
        return ""
    slug = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1])
    code, separator, suffix = slug.rpartition("-")
    return code if separator and suffix.isascii() and suffix.isdecimal() and suffix == offer_id else ""


def money(value: str) -> Decimal | None:
    try:
        amount = Decimal(value)
    except InvalidOperation:
        return None
    return amount if amount.is_finite() and amount > 0 else None


@dataclass(frozen=True)
class SalesItem:
    item_id: str
    sku: str
    name: str
    product_group: str
    match_attributes: dict[str, str] = field(default_factory=dict)
    aliases: tuple[str, ...] = ()

    def names(self) -> set[str]:
        return {self.name, *self.aliases} - {""}


@dataclass(frozen=True, slots=True)
class Offer:
    offer_id: str
    vendor_code: str
    url: str
    vendor: str
    name: str
    category_id: str
    description: str
    params: dict[str, tuple[str, ...]]
    available: bool | None
    amount: Decimal | None
    currency: str
    oldprice: Decimal | None
    group_id: str = ""

    def attributes(self, field_name: str) -> tuple[str, ...]:
        if field_name == "vendor_code":
            return (self.vendor_code,) if self.vendor_code else ()
        if field_name == "Платформа":
            # Mindbox has a labeled platform list in descriptions when no structured field exists.
            values = self.params.get(field_name, ())
            if not values:
                values = tuple(re.findall(r"(?:^|•)\s*Платформа:\s*([^•\n]+)", self.description))
            return tuple(part.strip() for value in values for part in value.split("/") if part.strip())
        return self.params.get(field_name, ())


@dataclass(frozen=True)
class Match:
    status: str
    no_sku: bool
    options: dict[str, tuple[str, ...]]
    offer_id: str | None = None


class CatalogSnapshot:
    def __init__(self, path: str | Path | None, items: list[SalesItem], *, source_url: str | None = None):
        self.sales = {item.item_id: item for item in items}
        self.offers: dict[str, Offer] = {}
        self.categories: dict[str, tuple[str, str | None]] = {}
        self.currencies: set[str] = set()
        self.by_identity: dict[tuple[str, str], list[str]] = defaultdict(list)
        self.snapshot_at: datetime | None = None
        self.snapshot_id: str | None = None
        self.source_url = source_url if path is not None else None
        if path is not None:
            self._load(Path(path))
        self.matches = self._match_sales()
        self.sales_by_offer = defaultdict(set)
        self.possible_sales_by_offer = defaultdict(set)
        for item_id, match in self.matches.items():
            if match.offer_id:
                self.sales_by_offer[match.offer_id].add(item_id)
            else:
                for offer_id in match.options:
                    self.possible_sales_by_offer[offer_id].add(item_id)

    def _load(self, path: Path) -> None:
        with path.open("rb") as raw:
            self.snapshot_id = file_digest(raw, "sha256").hexdigest()
            raw.seek(0)
            compressed = raw.read(2) == b"\x1f\x8b"
            raw.seek(0)
            if compressed:
                with gzip.GzipFile(fileobj=raw) as stream:
                    self._parse(stream)
            else:
                self._parse(raw)

    def _parse(self, stream) -> None:
        parents = []
        for event, element in ET.iterparse(stream, events=("start", "end")):
            if event == "start":
                if not parents:
                    if element.tag != "yml_catalog":
                        raise ValueError("Expected yml_catalog")
                    timestamp = datetime.fromisoformat(element.attrib["date"])
                    self.snapshot_at = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=MOSCOW)
                parents.append(element)
                continue
            parents.pop()
            if element.tag == "category":
                self.categories[element.attrib["id"]] = (element.text or "", element.get("parentId"))
            elif element.tag == "currency":
                self.currencies.add(element.attrib["id"])
            elif element.tag == "offer":
                self._add_offer(element)
            else:
                continue
            parents[-1].remove(element)

    def _add_offer(self, element) -> None:
        def read(tag):
            return element.findtext(tag, "").strip()

        params = defaultdict(list)
        for param in element.findall("param"):
            if param.get("name") and param.text and param.text.strip():
                params[param.attrib["name"]].append(param.text.strip())
        offer = Offer(
            element.attrib["id"], read("vendorCode"), read("url"), read("vendor"),
            read("name"), read("categoryId"), read("description"),
            {name: tuple(values) for name, values in params.items()},
            {"true": True, "false": False}.get(element.get("available")),
            money(read("price")), read("currencyId"), money(read("oldprice")), element.get("group_id", ""),
        )
        if offer.offer_id in self.offers:
            raise ValueError(f"Duplicate offer ID {offer.offer_id}")
        self.offers[offer.offer_id] = offer
        self.by_identity[(normalize_name(offer.vendor), normalize_name(offer.name))].append(offer.offer_id)

    def _match_sales(self) -> dict[str, Match]:
        sales_skus = {normalize_sku(item.sku) for item in self.sales.values()} - {""}
        sales_names = {normalize_name(name) for item in self.sales.values()
                       if not normalize_sku(item.sku) for name in item.names()}
        by_sku = defaultdict(lambda: defaultdict(list))
        by_name = defaultdict(list)
        for offer in self.offers.values():
            for source, raw in (("vendor_code", offer.vendor_code), ("url_sku", url_sku(offer.url, offer.offer_id))):
                key = normalize_sku(raw)
                if key in sales_skus:
                    by_sku[key][offer.offer_id].append(source)
            name = normalize_name(offer.name)
            if name in sales_names:
                by_name[name].append(offer.offer_id)

        matches = {}
        for item in self.sales.values():
            key = normalize_sku(item.sku)
            if key:
                options = {offer: tuple(sources) for offer, sources in by_sku[key].items()}
                status = {0: "unmatched", 1: "matched"}.get(len(options), "ambiguous")
                offer_id = next(iter(options)) if status == "matched" else None
            else:
                options = {offer: ("name",) for name in sorted(item.names())
                           for offer in by_name[normalize_name(name)]}
                confirmed = []
                if item.match_attributes:
                    for offer_id in options:
                        offer = self.offers[offer_id]
                        if all(
                            {normalize_name(value) for value in offer.params.get(name, ())} == {normalize_name(expected)}
                            and normalize_name(expected) not in {"", "не определено", "другое или отсутствует"}
                            for name, expected in item.match_attributes.items()
                        ):
                            options[offer_id] += ("verified_attributes",)
                            confirmed.append(offer_id)
                status = "ambiguous" if len(confirmed) > 1 or (not confirmed and len(options) > 1) else "unmatched"
                offer_id = confirmed[0] if len(confirmed) == 1 else None
                if offer_id:
                    status = "matched"
            matches[item.item_id] = Match(status, not key, options, offer_id)
        return matches

    def match_counts(self) -> dict[str, int]:
        counts = Counter(match.status for match in self.matches.values())
        return {
            "unique": counts["matched"], "ambiguous": counts["ambiguous"],
            "unmatched": counts["unmatched"],
            "no_sku": sum(match.no_sku for match in self.matches.values()),
        }
