"""Compare gated local E5 with catalog TF-IDF under fixed scope and admission."""

import argparse
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from . import CandidateService, Context
from .catalog import CatalogSnapshot, FEED_URL, Offer, SalesItem, normalize_name
from .catalog_search_experiment import (
    REVIEWED, REVIEWED_SNAPSHOT, RULE as RUTOKEN_RULE, check_retrieved, clean_html, digest, document, in_family,
)
from .evaluate import table
from .rules import WINDOWS_KASPERSKY_RULE, WINDOWS_NAME, WINDOWS_SKU
from .second_catalog_experiment import demo_context
from .text_search import LocalE5, TfidfIndex

K = 4
WEAK_COSINE = 0.50
AS_OF = datetime.fromisoformat("2026-11-27T10:50:00+03:00")
SERVICE_LABELS = {"срок действия", "тип лицензии", "тип клиента", "минимальная покупка", "способ доставки"}


@dataclass(frozen=True)
class Query:
    case_id: str
    scope: str
    text: str
    targets: tuple[str, ...]
    exact_offer_id: str | None = None


QUERIES = (
    Query("K1", "kaspersky", "Годовая защита для трёх домашних компьютеров с Windows 11",
          ("416858", "416861", "416863")),
    Query("K2", "kaspersky", "Защитить три домашних ПК, активация кодом из письма", ("416858",)),
    Query("K3", "kaspersky", "Антивирус на год для трёх компьютеров, хочу физическую коробку", ("416863",)),
    Query("K4", "kaspersky", "Семейная защита для трёх устройств на двенадцать месяцев, ключ на карточке", ("416861",)),
    Query("R1", "rutoken", "Носитель неизвлекаемого ключа для подписи на Windows с симметричным разъёмом и сертификатом ФСБ",
          ("519099",)),
    Query("R2", "rutoken", "Компактный ключ для электронной подписи через современный порт ноутбука, нужен сертификат ФСБ",
          ("519099",)),
    Query("K5", "kaspersky", "", ("416858",), "416858"),
    Query("K6", "kaspersky", "", ("416861",), "416861"),
    Query("K7", "kaspersky", "", ("416863",), "416863"),
    Query("K8", "kaspersky", "", (), "474884"),
    Query("R3", "rutoken", "", ("519099",), "519099"),
)


def meaningful_description(offer: Offer) -> str:
    parts = []
    for block in clean_html(offer.description).split("•"):
        label, sep, value = block.partition(":")
        if not sep or normalize_name(label) not in SERVICE_LABELS:
            parts.append((value if sep else block).strip())
    text = " • ".join(filter(None, parts))
    words = {word for word in normalize_name(text).split() if word.isalpha() and len(word) >= 3}
    return text if len(words) >= 7 else ""


def lexical_pool(query: str, titles, index, enriched):
    scores = index.scores(query)
    ordered = sorted(titles, key=lambda item: (-scores.get(item, 0.0), item))[:K]
    best = max(scores.values(), default=0.0)
    if normalize_name(query) in titles.values():
        return ordered, best, "точное название", False
    if best >= WEAK_COSINE:
        return ordered, best, "уверенный TF-IDF", False
    if not enriched:
        return ordered, best, "описания короткие", False
    return ordered, best, "слабый TF-IDF и предметное описание", True


def replace_tail(baseline: list[str], semantic_order: list[str]) -> tuple[list[str], str | None]:
    prefix = baseline[:K - 1]
    new = next((item for item in semantic_order if item not in prefix), None)
    return (prefix + [new], new) if new else (baseline, None)


def rutoken_context() -> Context:
    anchor = "csp-synthetic"
    return Context((anchor,), client_group="B2B", client_type="ЮЛ", anchor_attributes={anchor: {
        "csp_release": "5.0 R3", "platform": "Windows", "signature_key_mode": "non_exportable",
        "usb_connector": "USB-C", "token_certification": "ФСБ",
    }})


def eligible_scopes(snapshot):
    scopes = {"kaspersky": {}, "rutoken": {}}
    service = CandidateService((WINDOWS_KASPERSKY_RULE, RUTOKEN_RULE))
    windows = demo_context()
    csp = rutoken_context()
    for key, offer in sorted(snapshot.offers.items()):
        if WINDOWS_KASPERSKY_RULE.in_offer_scope(offer):
            proof = service._offer_evidence(windows, WINDOWS_SKU, WINDOWS_KASPERSKY_RULE, offer)
            scopes["kaspersky"][key] = service._demo_offer(key, windows, snapshot, AS_OF, [proof])
        if in_family(offer):
            scopes["rutoken"][key] = check_retrieved(service, csp, snapshot, offer, REVIEWED, AS_OF)
    if scopes["rutoken"].keys() != REVIEWED.keys():
        raise ValueError("The reviewed model set differs from the snapshot")
    return scopes


def report(snapshot, model, tokenizer):
    scopes = eligible_scopes(snapshot)
    offers = snapshot.offers
    titles = {scope: {key: normalize_name(offers[key].name) for key in checked}
              for scope, checked in scopes.items()}
    lexical_indexes = {scope: TfidfIndex({key: document(offers[key]) for key in checked})
                       for scope, checked in scopes.items()}
    enriched = {
        scope: {key: f"{offers[key].name} {description}" for key in checked
                if (description := meaningful_description(offers[key]))}
        for scope, checked in scopes.items()
    }

    @lru_cache(maxsize=1)
    def load_model():
        return LocalE5(model, tokenizer)

    @lru_cache(maxsize=2)
    def passage_vectors(scope):
        docs = enriched[scope]
        return load_model().encode([f"passage: {description}" for description in docs.values()])

    def semantic_order(scope, query):
        docs = enriched[scope]
        scores = passage_vectors(scope) @ load_model().encode([f"query: {query}"])[0]
        return [item for item, _ in sorted(zip(docs, scores, strict=True), key=lambda row: (-row[1], row[0]))]

    print("# Условный E5 в каталожном поиске\n")
    print(f"Каталог {snapshot.snapshot_at.isoformat()}, проверка на {AS_OF.isoformat()}. "
          f"K={K}, порог TF-IDF {WEAK_COSINE:.2f}. Допуск одинаковый для обоих методов. "
          "Ноябрьский снимок используется только для текущей витрины.\n")
    table(("Семейство", "Офферов", "Содержательные описания"), (
        (scope, len(checked), len(enriched[scope])) for scope, checked in scopes.items()
    ))
    rows, deltas = [], []
    any_hit = {"точные": [0, 0, 0], "сложные": [0, 0, 0]}
    for spec in QUERIES:
        checked = scopes[spec.scope]
        expected = set(spec.targets)
        if not expected <= checked.keys() or any(checked[key]["status"] != "eligible" for key in expected):
            raise ValueError(f"Verified targets fail admission for {spec.case_id}")
        query = offers[spec.exact_offer_id].name if spec.exact_offer_id else spec.text
        baseline, best, reason, trigger = lexical_pool(query, titles[spec.scope], lexical_indexes[spec.scope],
                                                       enriched[spec.scope])
        blend, choice = replace_tail(baseline, semantic_order(spec.scope, query)) if trigger else (baseline, None)
        before = {key for key in baseline if checked[key]["status"] == "eligible"}
        after = {key for key in blend if checked[key]["status"] == "eligible"}
        added, removed = after - before, before - after
        baseline_hit, hybrid_hit = expected & before, expected & after
        class_name = "точные" if spec.exact_offer_id else "сложные"
        any_hit[class_name][0] += trigger
        any_hit[class_name][1] += len(baseline_hit)
        any_hit[class_name][2] += len(hybrid_hit)
        rows.append((spec.case_id, class_name, query, display(expected), f"{best:.3f}", reason,
                     display(baseline_hit), display(hybrid_hit)))
        selected = "—" if choice is None else f"{choice} ({checked[choice]['reason_code'] or 'допущен'})"
        deltas.append((spec.case_id, display(baseline), display(blend), selected, display(added), display(removed)))
    table(("ID", "Класс", "Запрос", "Цели", "Лучший TF-IDF", "Условие", "Цели найдены TF-IDF",
           "Цели найдены гибридом"), rows)
    table(("ID", "Пул TF-IDF", "Пул гибрида", "Место E5 и допуск", "Допущено дополнительно",
           "Вытеснено из допущенных"), deltas)
    table(("Запросы", "Вызовов E5", "Целевых попаданий TF-IDF", "Целевых попаданий гибрида"),
          ((key, *value) for key, value in any_hit.items()))
    print(f"SHA-256 модели `{digest(model)}`, токенизатора `{digest(tokenizer)}`.")


def display(items):
    ordered = sorted(items) if isinstance(items, set) else items
    return ", ".join(ordered) or "—"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--tokenizer", type=Path, required=True)
    args = parser.parse_args()
    anchors = [SalesItem(WINDOWS_SKU, WINDOWS_SKU, WINDOWS_NAME, "windows"),
               SalesItem("csp-synthetic", "", RUTOKEN_RULE.anchor_names[0], "csp")]
    snapshot = CatalogSnapshot(args.feed, anchors, source_url=FEED_URL)
    if snapshot.snapshot_id != REVIEWED_SNAPSHOT:
        parser.error("Protocol requires the reviewed 26.11 Mindbox snapshot")
    report(snapshot, args.model, args.tokenizer)


if __name__ == "__main__":
    main()
