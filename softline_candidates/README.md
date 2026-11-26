# MVP генерации кандидатов Softline

Пакет принимает историю и профиль клиента, статистических соседей и снимок каталога. Он возвращает допустимый пул и объяснимые исключения. Ранжировщик получает `candidates` и выбирает итоговый топ‑3.

## Запуск на синтетике

Из корня репозитория выполните:

```bash
python3 -B -m softline_candidates.synthetic_demo
python3 -B -m unittest discover -s tests -v
```

Пример использует стандартную библиотеку и создаёт временный синтетический каталог. Он выводит два допущенных оффера, исключает `demo-legacy` по несовместимости и показывает цену, факт и альтернативу для `demo-addon`.

## Вызов из backend

```python
from softline_candidates import Neighbor
from softline_candidates.synthetic_demo import AS_OF, make_example

service, context, snapshot, _ = make_example()
purchase_neighbors = [
    Neighbor(anchor_item_id="A", item_id="B", score=3, source="co_purchase"),
    Neighbor(anchor_item_id="A", item_id="B", score=2, source="sequential_purchase"),
]

result = service.build_candidates(
    context=context,
    purchase_neighbors=purchase_neighbors,
    catalog_snapshot=snapshot,
    mode="demo",
    as_of=AS_OF,
)

offer_ref = "demo-addon"
checked = service.check_offer(
    offer_ref, context, snapshot, as_of=AS_OF, previous_price=("1200", "RUR")
)
evidence = service.get_offer_evidence(offer_ref, context, snapshot, as_of=AS_OF)
alternatives = service.get_alternatives(offer_ref, context, snapshot, as_of=AS_OF)
```

Каждый `Neighbor` связывает купленный `anchor_item_id` с целевым `item_id`. Для co-purchase `score` — число совместных корзин, для последовательных покупок — число уникальных клиентов, поддержавших пару. `fit_sequential(weeks_by_client, cutoff).neighbors(context.history)` из `softline_candidates.sequential` формирует такие записи. `select_top20` применяет чередование двух исторических источников к пулу бэктеста перед ранжированием.

`build_candidates` возвращает `candidates`, `excluded` и `diagnostics`. В бэктесте идентификатором служит `item_id` из продаж. В демо карточка использует `offer_id`, а `item_id` может отсутствовать. В карточке есть основания, `snapshot_id`, время проверки, цена и валюта. Изменение цены даёт статус `price_changed`, исключение — `reason_code`. Для объяснения backend проверяет права и передаёт актуальный снимок. `get_alternatives` возвращает другие допущенные офферы для того же контекста.

## Второе каталожное семейство

Правило Windows 11 Pro → Kaspersky Standard использует тот же вызов `build_candidates`. Пример профиля с подтверждёнными атрибутами доступен в `second_catalog_experiment.demo_context()`. Правило проверяет артикул якоря, семейство оффера, поддерживаемую платформу и параметры лицензии. Ограничения покупателя, цена и наличие проверяются общим фильтром.

Локальный эксперимент сравнивает точное название и TF‑IDF при K=4. Потребуются локальный Excel v5, снимок Mindbox и `openpyxl`. Флаг `--select-only` воспроизводит проверку выбранной пары. Без флага скрипт добавляет сравнение поисков и проверку обычного вызова API.

```bash
python3 -B -m softline_candidates.second_catalog_experiment \
  --workbook "../Датасет_Рекомендации_ЛК_v5.xlsx" \
  --feed ../data/Mindbox.yml.gz
```
