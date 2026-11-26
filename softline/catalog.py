"""Read and index a local Softline YML snapshot."""

from collections import defaultdict
from contextlib import nullcontext
from datetime import UTC, datetime
import gzip
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit
from urllib.request import urlopen
from xml.etree.ElementTree import iterparse


USER_TYPES = {
    "юрлицо": "legal_entity",
    "юридическое лицо": "legal_entity",
    "юл": "legal_entity",
    "ип": "sole_proprietor",
    "индивидуальный предприниматель": "sole_proprietor",
    "физлицо": "individual",
    "физическое лицо": "individual",
    "фл": "individual",
}
MATCH_ATTRIBUTES = ("vendor", "model", "edition", "release", "platform", "term")


def _normalized(value):
    return " ".join(str(value).casefold().split()) if value is not None else ""


def _organization_types(value):
    tokens = re.split(r"\s*(?:[,;/+]|\s+и\s+)\s*", _normalized(value))
    if not all(token in USER_TYPES for token in tokens):
        return []
    return list(dict.fromkeys(USER_TYPES[token] for token in tokens))


def _price(value):
    try:
        amount = float(value)
    except ValueError:
        return None
    return amount if isfinite(amount) and amount > 0 else None


def _article_from_url(url):
    try:
        slug = unquote(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return ""
    article = re.search(r"(?:^|-)(\d+)$", slug)
    return article[1] if article else ""


def _tag(element):
    return element.tag.rsplit("}", 1)[-1]


def _offer(element, catalog_date):
    fields, parameters = {}, {}
    for child in element:
        name = _tag(child)
        value = (child.text or "").strip()
        if name == "param":
            parameters[_normalized(child.get("name"))] = value
        else:
            fields[name] = value
    url = fields.get("url", "")
    user_label = parameters.get("пользователь", "")
    currency_id = fields.get("currencyId", "").upper()
    return {
        "offer_id": element.get("id", "").strip(),
        "name": fields.get("name") or fields.get("model", ""),
        "sku": fields.get("sku") or parameters.get("sku", ""),
        "vendor_code": fields.get("vendorCode", ""),
        "article": fields.get("article") or parameters.get("артикул") or _article_from_url(url),
        "vendor": fields.get("vendor", ""),
        "model": fields.get("model") or parameters.get("модель", ""),
        "edition": fields.get("edition") or parameters.get("редакция", ""),
        "release": fields.get("release") or parameters.get("версия", ""),
        "platform": fields.get("platform") or parameters.get("платформа", ""),
        "term": fields.get("term") or parameters.get("срок действия", ""),
        "available": element.get("available", "").casefold() == "true",
        "amount": _price(fields.get("price", "")),
        "old_amount": _price(fields.get("oldprice", "")),
        "currency": "RUB" if currency_id == "RUR" else currency_id,
        "currency_id": currency_id,
        "source_url": url,
        "user_label": user_label,
        "organization_types": _organization_types(user_label),
        "organization_label": parameters.get("тип организации", ""),
        "catalog_date": catalog_date,
    }


def read_feed(path):
    """Yield one offer at a time from plain XML or a gzip stream."""
    with Path(path).open("rb") as source:
        compressed = source.read(2) == b"\x1f\x8b"
        source.seek(0)
        with gzip.GzipFile(fileobj=source) if compressed else nullcontext(source) as payload:
            parents, current_offer, catalog_date = [], None, None
            for event, element in iterparse(payload, events=("start", "end")):
                if event == "start":
                    if not parents:
                        if _tag(element) != "yml_catalog":
                            raise ValueError("Expected a yml_catalog root element")
                        catalog_date = element.get("date")
                    if _tag(element) == "offer":
                        current_offer = element
                    parents.append(element)
                    continue

                offer = None
                if element is current_offer:
                    offer = _offer(element, catalog_date)
                    current_offer = None
                if current_offer is None:
                    if len(parents) > 1:
                        parents[-2].remove(element)
                    element.clear()
                parents.pop()
                if offer and offer["offer_id"]:
                    yield offer


def snapshot_feed(url, path, *, timeout=30):
    """Download and validate a snapshot before replacing local files."""
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    metadata_path = destination.with_name(f"{destination.name}.meta.json")
    with TemporaryDirectory(dir=destination.parent) as temporary:
        download = Path(temporary) / "catalog"
        digest = sha256()
        with urlopen(url, timeout=timeout) as response, download.open("wb") as output:
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                output.write(chunk)
                digest.update(chunk)
        checked_at = datetime.now(UTC).isoformat(timespec="seconds")
        offers = read_feed(download)
        first_offer = next(offers, None)
        if first_offer is None:
            raise ValueError("The downloaded YML contains no offers")
        metadata = {
            "url": url,
            "checked_at": checked_at,
            "sha256": digest.hexdigest(),
            "catalog_date": first_offer["catalog_date"],
            "offer_count": 1 + sum(1 for _ in offers),
        }
        staged_metadata = Path(temporary) / "metadata.json"
        staged_metadata.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        download.replace(destination)
        staged_metadata.replace(metadata_path)
    return metadata


class CatalogIndex:
    """Index identifiers and exact names without guessing on conflicting offers."""

    def __init__(self, offers):
        self._offers = defaultdict(list)
        self._codes = defaultdict(set)
        self._names = defaultdict(set)
        for offer in offers:
            offer_id = str(offer["offer_id"])
            if offer not in self._offers[offer_id]:
                self._offers[offer_id].append(offer)
            for value in (offer.get("sku"), offer.get("vendor_code"), offer.get("article")):
                if code := _normalized(value):
                    self._codes[code].add(offer_id)
            if name := _normalized(offer.get("name")):
                self._names[name].add(offer_id)

    def get(self, offer_id):
        """Return the exact offer only when its identity is unambiguous."""
        offers = self._offers.get(str(offer_id), ())
        return offers[0] if len(offers) == 1 else None

    def match(self, item):
        """Match a sales item by ID, precise codes, or a corroborated exact name."""
        supplied_id = str(item.get("offer_id") or "")
        codes = {
            _normalized(item.get(field))
            for field in ("sku", "vendor_code", "vendorCode", "article")
        } - {""}
        if supplied_id:
            candidates = {supplied_id} if supplied_id in self._offers else set()
            basis = "offer_id"
        elif codes:
            candidates = {offer_id for code in codes for offer_id in self._codes.get(code, ())}
            basis = "code"
        else:
            name = _normalized(item.get("name") or item.get("item_name"))
            candidates = self._names.get(name, set())
            basis = "name"
        status, matched = self._assess(candidates, item, basis)
        return {
            "status": status,
            "offer_id": matched,
            "candidate_offer_ids": sorted(candidates),
            "match_basis": basis,
        }

    def _assess(self, candidates, item, basis):
        if not candidates:
            return "unmatched", None
        attributes = {field: value for field in MATCH_ATTRIBUTES if (value := _normalized(item.get(field)))}
        if basis == "name" and not attributes:
            return ("ambiguous" if len(candidates) > 1 else "unmatched"), None
        matches = []
        for offer_id in candidates:
            if any(
                all(_normalized(row.get(field)) == value for field, value in attributes.items())
                for row in self._offers[offer_id]
            ):
                matches.append(offer_id)
        if not matches:
            return "attribute_mismatch", None
        if len(matches) > 1 or self.get(matches[0]) is None:
            return "ambiguous", None
        return "matched", matches[0]
