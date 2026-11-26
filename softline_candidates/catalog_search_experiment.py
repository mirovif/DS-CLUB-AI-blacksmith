"""Compare four retrievers for one reviewed Rutoken family with a shared demo filter."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import replace
from datetime import datetime
from hashlib import file_digest
from html import unescape
from math import log, sqrt
from pathlib import Path
import re

from . import CandidateService, Context
from .catalog import CatalogSnapshot, FEED_URL, MOSCOW, Offer, normalize_name
from .evaluate import table
from .rules import CATALOG_RULES

RULE = next(rule for rule in CATALOG_RULES if rule.rule_id.endswith("slim-c-фсб"))
FAMILY_GROUP = "426903"
LIMIT = 4
QUERY = "Рутокен ЭЦП 3.0 3100 NFC Slim-C USB-C сертификат ФСБ КриптоПро CSP"
REVIEWED_SNAPSHOT = "09fe47ed4eb92a5db99dcf732303a9cbd1cced722d67f824aa2e19640176127d"
MODEL_SOURCE = "https://www.rutoken.ru/press-center/news/2025-12-11.html"
SLIM_C_FSB_SOURCE = "https://www.rutoken.ru/products/catalogue/id_223.html"
# Verified once against the catalog entries and the manufacturer's four-model list.
REVIEWED = {
    "519099": ("USB-C", "ФСБ"),
    "519100": ("USB-C", "ФСТЭК"),
    "519101": ("USB-A", "ФСБ"),
    "519102": ("USB-A", "ФСТЭК"),
}
RENAMED = "fixture-renamed"
UNKNOWN = "fixture-unknown"
VerifiedSpecs = dict[str, tuple[str | None, str | None]]


def digest(path: Path) -> str:
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def in_family(offer: Offer) -> bool:
    return offer.group_id == FAMILY_GROUP and normalize_name(offer.vendor) == normalize_name(RULE.target_vendor)


def clean_html(text: str) -> str:
    return " ".join(re.sub(r"<[^>]*>", " ", unescape(text)).split())


def document(offer: Offer) -> str:
    return f"{offer.name} {clean_html(offer.description)}".strip()


def terms(text: str) -> Counter:
    normalized = normalize_name(text)
    words = Counter(f"w:{word}" for word in normalized.split())
    for size in (3, 4, 5):
        words.update(f"c:{normalized[start:start + size]}" for start in range(len(normalized) - size + 1))
    return words


def tfidf_ranks(docs: dict[str, str]) -> list[str]:
    counts = {offer_id: terms(text) for offer_id, text in docs.items()}
    df = Counter(term for term_counts in counts.values() for term in term_counts)
    idf = {term: log((1 + len(counts)) / (1 + freq)) + 1 for term, freq in df.items()}

    def vector(term_counts):
        weighted = {term: (1 + log(count)) * idf[term] for term, count in term_counts.items() if term in idf}
        magnitude = sqrt(sum(weight * weight for weight in weighted.values()))
        return {term: weight / magnitude for term, weight in weighted.items()}

    query = vector(terms(QUERY))
    scores = {offer_id: sum(query.get(term, 0) * weight for term, weight in vector(doc).items())
              for offer_id, doc in counts.items()}
    return sorted(scores, key=lambda offer_id: (-scores[offer_id], offer_id))


def embedding_scores(docs: dict[str, str], model: Path, tokenizer_path: Path) -> dict[str, float]:
    import numpy as np
    import onnxruntime as ort
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(tokenizer_path))
    tokenizer.enable_truncation(max_length=512)
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    inputs = [f"query: {QUERY}", *(f"passage: {text}" for text in docs.values())]
    encoded = tokenizer.encode_batch(inputs)
    arrays = {
        "input_ids": np.asarray([row.ids for row in encoded], dtype=np.int64),
        "attention_mask": np.asarray([row.attention_mask for row in encoded], dtype=np.int64),
        "token_type_ids": np.asarray([row.type_ids for row in encoded], dtype=np.int64),
    }
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
    state, = session.run(["last_hidden_state"], {inp.name: arrays[inp.name] for inp in session.get_inputs()})
    mask = arrays["attention_mask"][..., None]
    vectors = (state * mask).sum(axis=1) / mask.sum(axis=1)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    scores = vectors[1:] @ vectors[0]
    if not np.isfinite(scores).all():
        raise ValueError("Non-finite local embedding scores")
    return dict(zip(docs, scores.tolist(), strict=True))


def rank_methods(offers: list[Offer], embedding: dict[str, float]) -> dict[str, list[str]]:
    exact = sorted(offer.offer_id for offer in offers if normalize_name(offer.name) == normalize_name(RULE.target_name))
    lexical = tfidf_ranks({offer.offer_id: document(offer) for offer in offers})
    semantic = sorted(lexical, key=lambda offer_id: (-embedding[offer_id], offer_id))
    scores = Counter()
    for order in (lexical, semantic):
        for rank, offer_id in enumerate(order, 1):
            scores[offer_id] += 1 / (60 + rank)
    merged = sorted(scores, key=lambda offer_id: (-scores[offer_id], offer_id))
    return {key: order[:LIMIT] for key, order in zip(("Точное", "TF-IDF", "E5", "TF-IDF + E5"),
                                                    (exact, lexical, semantic, merged), strict=True)}


def check_retrieved(service: CandidateService, context: Context, snapshot: CatalogSnapshot, offer: Offer,
                    verified: VerifiedSpecs, as_of: datetime) -> dict:
    if not in_family(offer):
        raise ValueError("Retrieval returned an offer outside the rule's target family")
    anchor, = context.history
    evidence = service._rule_evidence(context, anchor, RULE)
    facts = verified.get(offer.offer_id, (None, None))
    fields = ("offer_usb_connector", "offer_token_certification")
    expected = (RULE.requirements["usb_connector"][0], RULE.requirements["token_certification"][0])
    for field, got, want in zip(fields, facts, expected, strict=True):
        if got is None:
            evidence["missing_conditions"].append(field)
        elif got != want:
            evidence["mismatched_conditions"].append(field)
    if all(value is not None for value in facts):
        evidence["verified_offer_attributes"] = dict(zip(fields, facts, strict=True))
        evidence["offer_facts_source_url"] = SLIM_C_FSB_SOURCE if facts == expected else MODEL_SOURCE
    if evidence["mismatched_conditions"]:
        evidence["compatibility"] = "incompatible"
    elif evidence["missing_conditions"]:
        evidence["compatibility"] = "unknown_compatibility"
    status = service._demo_offer(offer.offer_id, context, snapshot, as_of, [evidence])
    if offer.offer_id.startswith("fixture-"):
        status["price_source_url"] = None
    return status


def compare(title: str, offers: list[Offer], scores: dict[str, float], service: CandidateService,
            context: Context, snapshot: CatalogSnapshot, verified: VerifiedSpecs, as_of: datetime) -> None:
    retrieved = rank_methods(offers, scores)
    checked = {offer.offer_id: check_retrieved(service, context, snapshot, offer, verified, as_of)
               for offer in offers}
    exact = {key for key in retrieved["Точное"] if checked[key]["status"] == "eligible"}
    methods = []
    for method, keys in retrieved.items():
        passed = {key for key in keys if checked[key]["status"] == "eligible"}
        extra = passed - exact
        outside = {key for key in extra if not snapshot.sales_by_offer.get(key)
                   and not snapshot.possible_sales_by_offer.get(key)}
        methods.append((method, len(keys), ", ".join(sorted(passed)) or "—", len(extra),
                        sum(not key.startswith("fixture-") for key in extra),
                        len(outside), sum(not key.startswith("fixture-") for key in outside)))
    print(f"## {title}\n")
    table(("Метод", "В лимите", "Допущенные ID", "Добавлено к точному", "Из них реальных",
           "Добавлено вне продаж", "Из них реальных"), methods)
    rows = []
    for offer in offers:
        key = offer.offer_id
        status = checked[key]
        reason = status["reason_code"] or f"допущен, available={status['available']}, {status['amount']} {status['currency']}"
        ranks = [str(keys.index(key) + 1) if key in keys else "—" for keys in retrieved.values()]
        details = status["relation_diagnostics"]
        if details:
            fields = details[0]["missing_conditions"] + details[0]["mismatched_conditions"]
            reason += " (" + ", ".join(fields) + ")"
        rows.append((key, offer.name, *ranks, reason))
    table(("ID", "Название", *retrieved.keys(), "Единый допуск при проверке"), rows)


def verify_admission(service, context, snapshot, offer, verified, as_of):
    expected = {
        "Наличие выключено": (replace(offer, available=False), "unavailable"),
        "Цена отсутствует": (replace(offer, amount=None), "unconfirmed_price"),
        "Оффер только для ФЛ": (
            replace(offer, params=offer.params | {"Пользователь": ("Физлицо",)}), "wrong_client_type"
        ),
    }
    rows = []
    for case, (modified, reason) in expected.items():
        snapshot.offers[offer.offer_id] = modified
        try:
            result = check_retrieved(service, context, snapshot, modified, verified, as_of)
            if result["reason_code"] != reason:
                raise ValueError(f"{case}: expected {reason}, got {result['reason_code']}")
            rows.append((case, result["reason_code"]))
        finally:
            snapshot.offers[offer.offer_id] = offer
    # Retrieval is unchanged because the independent evidence is outside the search corpus.
    without_facts = {offer_id: facts for offer_id, facts in verified.items() if offer_id != offer.offer_id}
    result = check_retrieved(service, context, snapshot, offer, without_facts, as_of)
    if result["reason_code"] != "unknown_compatibility":
        raise ValueError("An offer without independently verified attributes was admitted")
    rows.append(("Подтверждение характеристик найденного 519099 удалено", result["reason_code"]))
    print("## Контроль ограничений и недостающих фактов\n")
    table(("Изменение контрольного оффера", "Причина отказа"), rows)


def main() -> None:
    from .__main__ import read_v5

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    parser.add_argument("--as-of", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    if args.as_of.utcoffset() is None:
        parser.error("--as-of must include a timezone")
    items, _, context = read_v5(args.workbook)
    snapshot = CatalogSnapshot(args.feed, items, source_url=FEED_URL)
    if snapshot.snapshot_id != REVIEWED_SNAPSHOT:
        parser.error("The offer-specific independent evidence was reviewed for a different feed snapshot")
    if args.as_of.astimezone(MOSCOW).date() < RULE.verified_on:
        parser.error("--as-of predates the reviewed rule")
    anchor, = context.history
    context = replace(context, anchor_attributes={anchor: {
        "csp_release": "5.0 R3", "platform": "Windows", "signature_key_mode": "non_exportable",
        "usb_connector": "USB-C", "token_certification": "ФСБ",
    }})
    service = CandidateService((RULE,))
    original = snapshot.offers["519099"]
    real = sorted((offer for offer in snapshot.offers.values() if in_family(offer)), key=lambda offer: offer.offer_id)
    if {offer.offer_id for offer in real} != REVIEWED.keys():
        raise ValueError("The target family in the reviewed snapshot does not match the independent offer review")
    renamed = replace(original, offer_id=RENAMED, url="https://example.invalid/renamed",
                      name="Ключевой USB-C NFC-носитель Актив 3100 для КриптоПро CSP, исполнение ФСБ")
    unknown = replace(original, offer_id=UNKNOWN, url="https://example.invalid/unknown",
                      name="Актив Рутокен ЭЦП 3.0 3100 NFC Slim, уточнение комплектации")
    real_docs = {offer.offer_id: document(offer) for offer in real}
    fixture_docs = real_docs | {offer.offer_id: document(offer) for offer in (renamed, unknown)}
    real_scores = embedding_scores(real_docs, args.model, args.tokenizer)
    fixture_scores = embedding_scores(fixture_docs, args.model, args.tokenizer)

    print("# Поиск дополнений КриптоПро CSP → Рутокен Slim-C / ФСБ\n")
    print(f"Фид {snapshot.snapshot_at.isoformat()}, SHA-256 `{snapshot.snapshot_id}`. "
          f"Один запрос, семейство по вендору «Актив» и group_id {FAMILY_GROUP}, лимит {LIMIT} до допуска. "
          "Точное совпадение может вернуть меньше. Сходство считается по названию и описанию, "
          "TF-IDF использует слова и символьные 3–5-граммы. E5 запущена локально на CPU. "
          "Объединение использует reciprocal rank fusion с константой 60.\n")
    print(f"Запрос «{QUERY}». SHA-256 модели `{digest(args.model)}`, "
          f"токенизатора `{digest(args.tokenizer)}`.\n")
    print("Проверка на профиле B2B: версия CSP, ОС, разъём, режим ключа и сертификация заданы для опыта. "
          "Все методы используют проверенный справочник характеристик и общий фильтр допусков. "
          "Для изменённого названия факт модели задан в синтетической фикстуре. "
          "Офферы без однозначных и возможных связей с продажами считаются вне продаж. "
          "Позиция «—» означает, что поиск не вернул оффер в лимите. "
          "Последний столбец показывает контрольный допуск для каждого оффера, даже если поиск его пропустил.\n")
    compare("Только реальные офферы", real, real_scores, service, context, snapshot, REVIEWED, args.as_of)
    snapshot.offers.update({offer.offer_id: offer for offer in (renamed, unknown)})
    compare("Реальные офферы с двумя синтетическими контролями", [*real, renamed, unknown], fixture_scores,
            service, context, snapshot, REVIEWED | {RENAMED: REVIEWED["519099"]}, args.as_of)
    verify_admission(service, context, snapshot, original, REVIEWED, args.as_of)
    print(f"[Модели, разъёмы и исполнение]({MODEL_SOURCE}) · [Slim-C / ФСБ и совместимость]({SLIM_C_FSB_SOURCE})")


if __name__ == "__main__":
    main()
