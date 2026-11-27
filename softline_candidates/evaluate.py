"""Evaluate the current candidate pool against official v5 holdout purchases."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from collections.abc import Iterable
from contextlib import redirect_stdout
from dataclasses import dataclass, replace
from datetime import datetime
from io import StringIO
from math import ceil
from pathlib import Path
import runpy
from statistics import mean, median
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

from . import CandidateService, Context, Neighbor, TRAIN_END
from .catalog import CatalogSnapshot, FEED_URL, MOSCOW, SalesItem
from .rules import CATALOG_RULES, RUTOKEN_RULES

BACKTEST_AS_OF = datetime(2026, 9, 7, tzinfo=MOSCOW)
MODES = ("История", "Каталог", "История + каталог")
KS = (10, 20, 50)


def run_official_baseline(path: Path, workbook: Path) -> tuple[dict, str]:
    """Run the original script unchanged and reuse its official split and counts."""
    argv = sys.argv
    output = StringIO()
    try:
        sys.argv = [str(path), str(workbook)]
        with redirect_stdout(output):
            baseline = runpy.run_path(str(path))
    finally:
        sys.argv = argv
    if baseline["SPLIT"] != TRAIN_END.isoformat():
        raise ValueError("The candidate module and the official baseline use different cutoffs")
    return baseline, output.getvalue()


def sales_items(baseline: dict) -> list[SalesItem]:
    all_names = defaultdict(set)
    train_names = defaultdict(set)
    skus = {}
    for _, _, week, item_id, sku, name, _ in baseline["rows"]:
        if skus.setdefault(item_id, sku or "") != (sku or ""):
            raise ValueError(f"Conflicting SKUs for item {item_id}")
        if name:
            all_names[item_id].add(name)
            if week <= baseline["SPLIT"]:
                train_names[item_id].add(name)
    items = []
    for item_id, group in baseline["pgroup"].items():
        names = sorted(train_names.get(item_id, all_names[item_id]))
        items.append(SalesItem(item_id, skus[item_id], names[0] if names else "", group,
                               aliases=tuple(names[1:])))
    if len(items) != 817:
        raise ValueError(f"Expected 817 v5 item IDs, found {len(items)}")
    return items


@dataclass
class Pool:
    before: set[str]
    after: set[str]
    losses: dict[str, str]
    order: tuple[str, ...]


def pool_from_result(result: dict, popularity: Counter) -> Pool:
    candidates = {row["item_id"]: row for row in result["candidates"]}
    losses = {row["item_id"]: row["reason_code"] for row in result["excluded"]}
    if (None in candidates or None in losses or candidates.keys() & losses.keys()
            or len(candidates) + len(losses) != result["diagnostics"]["considered"]):
        raise ValueError("Backtest returned invalid or duplicate candidate identities")
    scores = {item: sum(signal["score"] for signal in row["historical_signals"])
              for item, row in candidates.items() if row["historical_signals"]}
    ranked = tuple(sorted(scores, key=lambda item: (-scores[item], -popularity[item], item)))
    return Pool(set(candidates) | losses.keys(), set(candidates), losses, ranked)


@dataclass
class ClientResult:
    target: set[str]
    owned_groups: set[str]
    pools: dict[str, Pool]
    demo_proposed: int
    demo_eligible: int
    demo_reasons: dict[str, int]
    demo_target_hits: int


def evaluate_clients(baseline: dict, snapshot: CatalogSnapshot, demo_as_of: datetime) -> dict[str, ClientResult]:
    history_service = CandidateService(())
    hybrid_service = CandidateService(CATALOG_RULES)
    book = baseline["wb"]
    profiles = {row[0]: row[1:5] for row in book["Клиенты"].iter_rows(min_row=2, values_only=True)}
    book.close()
    results = {}
    for client in baseline["A"]:
        history = tuple(sorted(baseline["hist"][client]))
        context = Context(history, *profiles[client][:2], industry=profiles[client][2], segment=profiles[client][3])
        target = baseline["test"][client] - set(history)
        neighbors = [Neighbor(anchor, item, count) for anchor in history
                     for item, count in baseline["co"].get(anchor, {}).items()]
        inputs = ((history_service, neighbors), (hybrid_service, ()), (hybrid_service, neighbors))
        pools = {
            name: pool_from_result(
                service.build_candidates(context, candidates, snapshot, "backtest", as_of=BACKTEST_AS_OF),
                baseline["pop"],
            )
            for name, (service, candidates) in zip(MODES, inputs, strict=True)
        }
        demo = hybrid_service.build_candidates(context, (), snapshot, "demo", as_of=demo_as_of)
        proposed_demo_items = {
            item for row in (*demo["candidates"], *demo["excluded"])
            for item in snapshot.sales_by_offer.get(row["offer_id"], ())
        }
        results[client] = ClientResult(
            target, {snapshot.sales[item].product_group for item in history}, pools,
            demo["diagnostics"]["considered"], demo["diagnostics"]["passed"],
            demo["diagnostics"]["excluded_by_reason"], len(target & proposed_demo_items),
        )
    return results


def recall(pairs: Iterable[tuple[set[str], set[str]]]) -> float:
    return mean(len(target & predicted) / len(target) for target, predicted in pairs)


def pct(value: float) -> str:
    return f"{100 * value:.2f}%"


def pool_size(sets: list[set[str]]) -> tuple[float, float, float, int]:
    sizes = sorted(map(len, sets))
    return (
        mean(size >= 1 for size in sizes), mean(size >= 3 for size in sizes),
        median(sizes), sizes[ceil(0.95 * len(sizes)) - 1],
    )


def table(headers, rows) -> None:
    print("| " + " | ".join(headers) + " |")
    print("| " + " | ".join("---" for _ in headers) + " |")
    for row in rows:
        print("| " + " | ".join(map(str, row)) + " |")
    print()


def cohorts(baseline: dict) -> dict[str, list[str]]:
    return {
        f"{name} {segment}": [client for client in baseline[name]
                              if segment == "все" or baseline["group"][client] == segment]
        for name in ("A", "B") for segment in ("все", "B2B", "B2C")
    }


def report_cohorts(baseline: dict, results: dict[str, ClientResult], snapshot: CatalogSnapshot) -> None:
    metrics, cutoffs, demo = [], [], []
    for label, ids in cohorts(baseline).items():
        clients = [results[client] for client in ids]
        for mode in MODES:
            before = [c.pools[mode].before for c in clients]
            after = [c.pools[mode].after for c in clients]
            losses = Counter(c.pools[mode].losses[item] for c in clients
                             for item in c.target & (c.pools[mode].before - c.pools[mode].after))
            raw_exclusions = Counter(c.pools[mode].losses[item] for c in clients for item in c.pools[mode].losses)
            hits = [(item, c) for c in clients for item in c.target & c.pools[mode].after]
            extra = sum(len(c.target & (c.pools[mode].after - c.pools[MODES[0]].after)) for c in clients)
            variant = sum(snapshot.sales[item].product_group in c.owned_groups for item, c in hits)
            b1, b3, bm, bp = pool_size(before)
            a1, a3, am, ap = pool_size(after)
            metrics.append((
                label, len(clients), mode,
                pct(recall((c.target, pool) for c, pool in zip(clients, before))),
                pct(recall((c.target, pool) for c, pool in zip(clients, after))),
                f"{pct(b1)} → {pct(a1)}", f"{pct(b3)} → {pct(a3)}", f"{bm:g} → {am:g}",
                f"{bp} → {ap}", len(hits), variant, extra,
                ", ".join(f"{r} {n}" for r, n in losses.most_common()) or "0",
                ", ".join(f"{r} {n}" for r, n in raw_exclusions.most_common()) or "0",
            ))

            if mode != MODES[1] and all(set(c.pools[mode].order) == c.pools[mode].after for c in clients):
                cutoffs.append((label, len(clients), mode, *(
                    pct(recall((c.target, set(c.pools[mode].order[:k])) for c in clients)) for k in KS
                )))
        demo_reasons = Counter()
        for c in clients:
            demo_reasons.update(c.demo_reasons)
        demo.append((label, len(ids), sum(c.demo_proposed > 0 for c in clients),
                     sum(c.demo_proposed for c in clients), sum(c.demo_eligible for c in clients),
                     sum(c.demo_target_hits for c in clients), ", ".join(f"{r} {n}" for r, n in demo_reasons.most_common()) or "0"))

    print("## Официальный бэктест кандидатов\n")
    table(("Когорта", "n", "Конфигурация", "Recall до", "Recall после", "≥1 до → после",
           "≥3 до → после", "Медиана до → после", "p95 до → после", "Попадания", "Варианты",
           "Попадания сверх истории", "Потери целей", "Все исключения"), metrics)
    print("## Recall@K после фильтра\n")
    print("Порядок истории — сумма co-purchase по якорям, затем популярность на train, затем item_id. "
          "Порядок рассчитан поверх пула для диагностики. Recall@K доступен там, где у всех кандидатов есть исторический сигнал.\n")
    table(("Когорта", "n", "Конфигурация", "R@10", "R@20", "R@50"), cutoffs)
    print("## Каталог на реальных контекстах v5 в режиме демо\n")
    print("Установка, разъём и требуемая сертификация в v5 отсутствуют. Проверка использует исходные профили "
          "без подстановки этих атрибутов. Последний числовой столбец показывает пересечение целей "
          "v5 с офферами до фильтра при однозначном сопоставлении.\n")
    table(("Когорта", "n", "Клиентов с предложениями до допуска", "Предложено", "Допущено",
           "Цели v5 до фильтра", "Исключения"), demo)

    all_hits = [(c, item) for c in results.values() for item in c.target & c.pools[MODES[0]].after]
    unmatched = sum(snapshot.matches[item].status == "unmatched" for _, item in all_hits)
    ambiguous = sum(snapshot.matches[item].status == "ambiguous" for _, item in all_hits)
    unavailable = sum(snapshot.offers[offer_id].available is False for _, item in all_hits
                      if (offer_id := snapshot.matches[item].offer_id))
    print(f"Среди прошедших попаданий истории на A текущий фид помечает {unavailable} как available=false, "
          f"{unmatched} без подтверждённого сопоставления и {ambiguous} с неоднозначным сопоставлением.\n")


def audit_rules(snapshot: CatalogSnapshot, demo_as_of: datetime) -> None:
    """Probe each selector with real targets and two new, equivalent synthetic offers."""
    anchor = next(item for item in snapshot.sales.values()
                  if RUTOKEN_RULES[0].anchor_names[0] in item.names())
    synthetic_anchor = SalesItem("synthetic-anchor", "", anchor.name, "synthetic-group")
    print("## Аудит четырёх правил\n")
    print("Поиск — точное нормализованное совпадение пары «вендор + название». "
          "В синтетическом фиде добавлены два доступных оффера с новой идентичностью и одинаковыми "
          "характеристиками. У второго к названию добавлено «Электронный каталог».\n")
    rows = []
    for rule in RUTOKEN_RULES:
        service = CandidateService((rule,))
        attrs = {name: allowed[0] for name, allowed in rule.requirements.items()}
        real_context = Context((anchor.item_id,), "B2B", "ЮЛ",
                               anchor_attributes={anchor.item_id: attrs})
        result = service.build_candidates(real_context, (), snapshot, "demo", as_of=demo_as_of)
        passed = result["candidates"]
        real = ", ".join(f"{row['offer_id']}: {row['compatibility']}, available={row['available']}, "
                         f"{row['amount']} {row['currency']}" for row in passed)
        excluded = ", ".join(f"{row['offer_id']}: {row['reason_code']}" for row in result["excluded"])
        linked = sum(bool(snapshot.sales_by_offer.get(row["offer_id"])) for row in (*passed, *result["excluded"]))
        context = replace(real_context, history=(synthetic_anchor.item_id,),
                          anchor_attributes={synthetic_anchor.item_id: attrs})
        root = ET.Element("yml_catalog", date=demo_as_of.isoformat())
        shop = ET.SubElement(root, "shop")
        ET.SubElement(ET.SubElement(shop, "currencies"), "currency", id="RUR")
        offers = ET.SubElement(shop, "offers")
        for offer_id, name in (("new-exact", rule.target_name), ("new-variant", rule.target_name + " Электронный каталог")):
            offer = ET.SubElement(offers, "offer", id=offer_id, available="true")
            for field, value in (("name", name), ("vendor", rule.target_vendor), ("price", "1234"), ("currencyId", "RUR")):
                ET.SubElement(offer, field).text = value
            for field, value in attrs.items():
                ET.SubElement(offer, "param", name=field).text = value
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.xml"
            ET.ElementTree(root).write(path, encoding="utf-8")
            fixture = CatalogSnapshot(path, [synthetic_anchor])
            tested = service.build_candidates(context, (), fixture, "demo", as_of=demo_as_of)
            probed = {row["offer_id"]: row for row in tested["candidates"]}
            exact = probed.get("new-exact")
            exact_status = ("прошёл" if exact and exact["item_id"] is None else "не прошёл")
            changed_status = ("прошёл" if "new-variant" in probed else
                              service.check_offer("new-variant", context, fixture, as_of=demo_as_of)["reason_code"])
            backtest = service.build_candidates(context, (), fixture, "backtest", as_of=demo_as_of)
        rows.append((
            rule.rule_id, rule.verified_on, "да" if rule.backtest_enabled else "нет",
            backtest["diagnostics"]["considered"], "; ".join(filter(None, (real, excluded))) or "нет",
            linked, exact_status, changed_status,
        ))
    table(("Правило", "Дата проверки", "Разрешено в backtest", "Синтетический backtest до фильтра",
           "Реальный оффер с заданной совместимостью", "Связано с item_id", "Новый ID, точное имя",
           "То же по параметрам, другое имя"), rows)
    if snapshot.snapshot_at > BACKTEST_AS_OF:
        rule = RUTOKEN_RULES[0]
        attrs = {name: allowed[0] for name, allowed in rule.requirements.items()}
        context = Context((anchor.item_id,), "B2B", "ЮЛ", anchor_attributes={anchor.item_id: attrs})
        result = CandidateService((rule,)).build_candidates(context, (), snapshot, "demo", as_of=demo_as_of)
        if result["candidates"]:
            offer_id = result["candidates"][0]["offer_id"]
            earlier = CandidateService((rule,)).check_offer(offer_id, context, snapshot, as_of=BACKTEST_AS_OF)
            print(f"Проверка даты на оффере `{offer_id}`. При запросе на {BACKTEST_AS_OF.date()} "
                  f"ноябрьский снимок даёт `{earlier['reason_code']}`.\n")
    print(f"Источник факта — [модели и разъёмы]({RUTOKEN_RULES[0].source_url}) и "
          f"[условия работы с CSP]({RUTOKEN_RULES[0].supporting_urls[0]}). "
          f"[Источник цены и наличия]({FEED_URL}).\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workbook", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--feed", type=Path, required=True)
    parser.add_argument("--demo-as-of", type=datetime.fromisoformat, required=True)
    args = parser.parse_args()
    if args.demo_as_of.utcoffset() is None:
        parser.error("--demo-as-of must include a timezone")
    baseline, official = run_official_baseline(args.baseline, args.workbook)
    snapshot = CatalogSnapshot(args.feed, sales_items(baseline), source_url=FEED_URL)
    results = evaluate_clients(baseline, snapshot, args.demo_as_of)
    print("# Оценка генерации кандидатов v5\n")
    print(f"Train до {TRAIN_END} включительно. Test с {BACKTEST_AS_OF.date()}. "
          "Ground truth — уникальные item_id test за вычетом истории train. "
          "Co-purchase — уникальные товары в каждой корзине (order_id, order_week) train; "
          "входной список содержит всех соседей до обрезки. A имеет train-историю и новые товары в test. "
          "B — клиенты A с одним уникальным товаром в train.\n")
    print(f"Снимок фида {snapshot.snapshot_at.isoformat()}, SHA-256 `{snapshot.snapshot_id}`. "
          f"Демо на {args.demo_as_of.isoformat()}. Оценка текущего каталога отдельная: "
          "его состояние и названия могут содержать будущую информацию относительно периода проверки.\n")
    print("Recall — среднее по клиентам; размер пула — уникальные ID; p95 — ближайший ранг ceil(0.95 × n). "
          "Попадания и потери считаются по парам (клиент, item_id). "
          "Пул до фильтра восстановлен как объединение допущенных и отклонённых записей. "
          "Вариант — попадание с product_group, уже встречавшейся у клиента в train.\n")
    report_cohorts(baseline, results, snapshot)
    audit_rules(snapshot, args.demo_as_of)
    print("## Официальные baseline-метрики\n")
    print("В скобках Precision@3 и Fill Rate в процентах.\n")
    print(f"```text\n{official.rstrip()}\n```")


if __name__ == "__main__":
    main()
