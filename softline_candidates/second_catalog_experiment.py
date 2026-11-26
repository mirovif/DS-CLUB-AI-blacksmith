"""Evaluate title search vs TF-IDF for the reviewed Windows → Kaspersky rule."""

import argparse
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from . import CandidateService, Context
from .catalog import CatalogSnapshot, FEED_URL, normalize_name
from .catalog_search_experiment import LIMIT, document, tfidf_ranks
from .evaluate import table
from .rules import WINDOWS_KASPERSKY_RULE as RULE, WINDOWS_SKU

ANCHOR_OFFER = "380385"
CARD = "416861"
MOBILE = "474884"
RENAMED = "fixture-renamed"
UNKNOWN = "fixture-unknown"
QUERY = "Kaspersky Standard Base Russian Edition годовая лицензия на 3 устройства Windows 11"
ANCHOR_URL = "https://store.softline.ru/microsoft/fqc-10572-380385/"


def demo_context() -> Context:
    return Context((WINDOWS_SKU,), client_group="B2C", client_type="ФЛ", organization_type="для дома",
                   anchor_attributes={WINDOWS_SKU: {
                       "installed_os": "Windows 11 Pro", "windows_release": "25H2", "architecture": "x64",
                       "device_count": "3", "system_requirements_met": "yes", "my_kaspersky_and_internet": "yes",
                   }})


def outside_sales(snapshot: CatalogSnapshot, offer_id: str) -> bool:
    return not (snapshot.sales_by_offer.get(offer_id) or snapshot.possible_sales_by_offer.get(offer_id))


def select_pair(snapshot: CatalogSnapshot, train_ids: set[str]) -> None:
    anchor = snapshot.matches.get(WINDOWS_SKU)
    target = snapshot.offers.get(CARD)
    if WINDOWS_SKU not in train_ids or anchor is None or anchor.offer_id != ANCHOR_OFFER:
        raise ValueError("The Windows anchor must occur in v5 train and match the confirmed offer")
    if (target is None or not RULE.in_offer_scope(target) or target.available is not True
            or target.amount is None or target.currency not in snapshot.currencies
            or not outside_sales(snapshot, CARD)
            or target.group_id == snapshot.offers[ANCHOR_OFFER].group_id):
        raise ValueError("The reviewed Kaspersky card must be buyable, outside v5 and in a separate family")
    print("# Прогон 1 · выбор независимой связки\n")
    print(f"Снимок {snapshot.snapshot_at.isoformat()}. Якорь {WINDOWS_SKU} есть в train v5 и однозначно "
          f"сопоставлен с оффером {ANCHOR_OFFER}. Оффер {CARD} ({target.vendor_code}) находится в другой "
          f"группе {target.group_id}, available=true, цена {target.amount} {target.currency}. "
          "Сопоставление продаж не содержит ни однозначной, ни возможной связи с этим оффером.\n")
    print("Тип связи — зависимое дополнение, антивирус для установленной Windows. В синтетическом профиле "
          "ФЛ указан домашний сценарий, три ПК с Windows 11 Pro 25H2 x64, выполнение системных требований, "
          "интернет и аккаунт My Kaspersky. Проверяемая лицензия базовая, на три устройства и 12 месяцев.\n")
    print(f"[Якорь]({ANCHOR_URL}) · [Поддерживаемая ОС и системные требования]({RULE.source_url}) · "
          f"[Артикулы на три устройства]({RULE.supporting_urls[0]}) · "
          f"[Карточная лицензия]({RULE.supporting_urls[1]}) · "
          f"[Поддерживаемые выпуски Windows]({RULE.supporting_urls[2]})\n")


def compare(snapshot, context, service, offers, as_of, title):
    offer_by_id = {offer.offer_id: offer for offer in offers if RULE.in_offer_scope(offer)}
    exact = sorted(key for key, offer in offer_by_id.items()
                   if normalize_name(offer.name) == normalize_name(RULE.target_name))
    lexical = tfidf_ranks({key: document(offer) for key, offer in offer_by_id.items()}, QUERY)
    checked = {
        key: service._demo_offer(key, context, snapshot, as_of,
                                 [service._offer_evidence(context, WINDOWS_SKU, RULE, offer)])
        for key, offer in offer_by_id.items()
    }
    exact_passed = {key for key in exact[:LIMIT] if checked[key]["status"] == "eligible"}
    lexical_passed = {key for key in lexical[:LIMIT] if checked[key]["status"] == "eligible"}
    added = lexical_passed - exact_passed
    print(f"## {title}\n")
    rows = []
    for search, order in (("Точное название", exact), ("TF-IDF", lexical)):
        positions = {key: position for position, key in enumerate(order, 1)}
        for key in offer_by_id:
            position = positions.get(key)
            within = position is not None and position <= LIMIT
            case = checked[key]
            reason = case["reason_code"] or "—"
            if case["relation_diagnostics"]:
                details = case["relation_diagnostics"][0]
                fields = details["mismatched_conditions"] + details["missing_conditions"]
                reason += f" ({', '.join(fields)})"
            eligible = case["status"] == "eligible"
            rows.append((search, key, "синтетика" if key.startswith("fixture-") else "фид",
                         position or "—", "да" if within else "нет",
                         "допущен" if eligible else "отклонён", reason, "да" if within and eligible else "нет"))
    table(("Метод", "Оффер", "Источник", "Позиция", f"В топ-{LIMIT}", "Прямая проверка", "Причина", "В выдаче"), rows)
    print(f"Точное название, итоговые ID: {', '.join(sorted(exact_passed)) or '—'}. "
          f"TF-IDF, итоговые ID: {', '.join(sorted(lexical_passed)) or '—'}.\n")
    real_added = {key for key in added if not key.startswith("fixture-")}
    real_outside = sorted(key for key in real_added if outside_sales(snapshot, key))
    print(f"Дополнительно прошло {len(real_added)} реальных и {len(added - real_added)} синтетических. "
          f"Среди дополнительных реальных вне продаж: {len(real_outside)} "
          f"({', '.join(real_outside) or '—'}). ID: {', '.join(sorted(added)) or '—'}.\n")
    for key in lexical[LIMIT:]:
        if checked[key]["status"] == "eligible":
            front = ", ".join(f"{i} {entry} ({checked[entry]['reason_code'] or 'допущен'})"
                              for i, entry in enumerate(lexical[:LIMIT], 1))
            print(f"TF-IDF потерял подходящий {key} на позиции {lexical.index(key) + 1}. "
                  f"Его опередили: {front}.\n")
    return checked


def main() -> None:
    from openpyxl import load_workbook
    from .__main__ import read_v5_sales

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--as-of", type=datetime.fromisoformat,
                        default=datetime.fromisoformat("2026-11-26T20:00:00+03:00"))
    parser.add_argument("--select-only", action="store_true")
    args = parser.parse_args()
    as_of = CandidateService._checked_at(args.as_of)
    book = load_workbook(args.workbook, read_only=True)
    try:
        items, train_ids, _ = read_v5_sales(book)
    finally:
        book.close()
    snapshot = CatalogSnapshot(args.feed, items, source_url=FEED_URL)
    if len(items) != 817:
        parser.error("Expected v5 with 817 sales item IDs")
    select_pair(snapshot, train_ids)
    if args.select_only:
        return

    service = CandidateService((RULE,))
    context = demo_context()
    regular = service.build_candidates(context, (), snapshot, "demo", as_of=as_of)
    accepted = next((row for row in regular["candidates"] if row["offer_id"] == CARD), None)
    if not accepted or not accepted["evidence"] or accepted["item_id"] is not None:
        raise ValueError("Regular build_candidates did not admit the reviewed offer with evidence")
    print("# Прогон 2 · точное название и TF-IDF\n")
    print(f"Область общая: вендор «Лаборатория Касперского», group_id {RULE.target_group_id}. "
          f"Лимит {LIMIT} до допуска, без дозаполнения. Запрос TF-IDF «{QUERY}». "
          "Проверяем отрицательные примеры напрямую, независимо от позиции.\n")
    print(f"Обычный build_candidates вернул {CARD}, item_id=null, "
          f"{accepted['amount']} {accepted['currency']}, available={accepted['available']}. "
          f"Факт из evidence: «{accepted['evidence'][0]['fact']}» "
          f"[Документация]({accepted['evidence'][0]['source_url']}).\n")

    real = sorted((offer for offer in snapshot.offers.values() if RULE.in_offer_scope(offer)),
                  key=lambda offer: offer.offer_id)
    direct = compare(snapshot, context, service, real, as_of, "Снимок без синтетики")
    mobile = direct.get(MOBILE)
    if mobile is None or mobile["reason_code"] != "incompatible":
        raise ValueError("Expected a real incompatible mobile edition")
    original = snapshot.offers[CARD]
    renamed = replace(original, offer_id=RENAMED, url="https://example.invalid/renamed-card",
                      name="Kaspersky Standard — карточка защиты 3 домашних устройств на год, базовая лицензия")
    unknown = replace(original, offer_id=UNKNOWN, url="https://example.invalid/unknown-platform",
                      name="Kaspersky Standard — базовая лицензия на 3 устройства, платформа уточняется",
                      description="Срок действия: 12 мес. • Тип лицензии: полная версия",
                      params={name: value for name, value in original.params.items() if name != "Платформа"})
    snapshot.offers.update({offer.offer_id: offer for offer in (renamed, unknown)})
    direct = compare(snapshot, context, service, [*real, renamed, unknown], as_of, "Снимок с двумя синтетическими контролями")
    if direct[RENAMED]["status"] != "eligible" or direct[UNKNOWN]["reason_code"] != "unknown_compatibility":
        raise ValueError("Synthetic compatibility controls failed")


if __name__ == "__main__":
    main()
