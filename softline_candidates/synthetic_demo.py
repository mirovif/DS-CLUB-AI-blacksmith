"""Run candidate generation and offer checks with a synthetic in-process fixture."""

import json
from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from . import CandidateService, Context, Neighbor, Rule
from .catalog import CatalogSnapshot, SalesItem

AS_OF = datetime.fromisoformat("2026-11-26T20:00:00+03:00")
FIXTURE = """<yml_catalog date="2026-11-26 18:31"><shop>
<currencies><currency id="RUR" rate="1"/></currencies>
<offers>
  <offer id="demo-addon" available="true">
    <vendorCode>DEMO-ADDON</vendorCode><name>Модуль аудита</name><vendor>Demo</vendor>
    <price>1200</price><currencyId>RUR</currencyId>
    <param name="Пользователь">Юрлицо</param>
  </offer>
  <offer id="demo-alt" available="true">
    <name>Модуль резервного копирования</name><vendor>Demo</vendor>
    <price>1900</price><currencyId>RUR</currencyId>
  </offer>
  <offer id="demo-legacy" available="true">
    <name>Модуль предыдущей версии</name><vendor>Demo</vendor>
    <price>800</price><currencyId>RUR</currencyId>
  </offer>
</offers>
</shop></yml_catalog>"""


def make_example() -> tuple[CandidateService, Context, CatalogSnapshot, list[Neighbor]]:
    """Build the synthetic profile, snapshot, rules and neighbors used in the README."""
    items = [
        SalesItem("A", "DEMO-APP", "Демо-платформа", "platform"),
        SalesItem("B", "DEMO-ADDON", "Модуль аудита", "audit"),
    ]
    context = Context(("A",), client_group="B2B", client_type="ЮЛ",
                      anchor_attributes={"A": {"version": "2.0"}})
    manual = "https://example.invalid/demo-manual"
    reviewed = date(2026, 11, 26)
    anchor_names = ("Демо-платформа",)
    rules = [
        Rule("demo-audit", anchor_names, "dependent_addon", "Модуль аудита поддерживает платформу версии 2.0.",
             manual, reviewed, target_item_id="B", requirements={"version": ("2.0",)}),
        Rule("demo-backup", anchor_names, "dependent_addon",
             "Модуль резервного копирования поддерживает платформу версии 2.0.",
             manual, reviewed, target_vendor="Demo", target_name="Модуль резервного копирования",
             requirements={"version": ("2.0",)}),
        Rule("demo-legacy", anchor_names, "dependent_addon",
             "Модуль предыдущей версии поддерживает платформу версии 1.0.",
             manual, reviewed, target_vendor="Demo", target_name="Модуль предыдущей версии",
             requirements={"version": ("1.0",)}),
    ]
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "synthetic.xml"
        path.write_text(FIXTURE, encoding="utf-8")
        snapshot = CatalogSnapshot(path, items)
    neighbors = [Neighbor("A", "B", 3, "co_purchase"), Neighbor("A", "B", 2, "sequential_purchase")]
    return CandidateService(rules), context, snapshot, neighbors


def main() -> None:
    service, context, snapshot, neighbors = make_example()
    result = service.build_candidates(context, neighbors, snapshot, "demo", as_of=AS_OF)
    offer_ref = "demo-addon"
    checked = service.check_offer(offer_ref, context, snapshot, as_of=AS_OF)
    evidence = service.get_offer_evidence(offer_ref, context, snapshot, as_of=AS_OF)
    alternatives = service.get_alternatives(offer_ref, context, snapshot, as_of=AS_OF)
    print(json.dumps({
        "candidates": [row["offer_id"] for row in result["candidates"]],
        "excluded": {row["offer_id"]: row["reason_code"] for row in result["excluded"]},
        "check_offer": {key: checked[key] for key in ("status", "amount", "currency")},
        "evidence": [fact["fact"] for fact in evidence["evidence"]],
        "alternatives": [row["offer_id"] for row in alternatives],
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
