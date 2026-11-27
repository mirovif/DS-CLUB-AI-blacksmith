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

## Локальная стыковка с ранжировщиком

`ranking_adapter.build_and_rank(service, context, neighbors, snapshot, mode, as_of=..., purchase_index=...)`
сначала вызывает `build_candidates`, затем ранжирует допущенный пул. При нулевом весе текста
вызывается `softline.ranking.rank_candidates`. Ранжировщик получает контекст
`{"purchases": [{"item_id": "..."}]}` и возвращает до трёх переданных объектов.
`ranker_pool` показывает, что получил ранжировщик, `cards` показывает результат.
`historical_signals` и `text_signals` содержат исходные скоры и якоря,
а `evidence` содержит только подтверждённые факты о связи.

В демо карточка может иметь только `offer_id`. Для агента адаптер добавляет
`fact` из проверенного evidence и `version` из снимка. Он передаёт числовой
`amount` и сохраняет точную строку суммы и валюту фида в `amount_decimal`
и `feed_currency`. Сервис объяснений может читать эти карточки. Маршруты HTTP
и управление сессиями продолжают работать через их текущий источник.

В режиме `backtest` с `limit_retrieval=True` адаптер после допуска чередует до трёх
исторических кандидатов и одного текстового, убирает дубли и ограничивает пул 20 ID.
При исчерпании одного источника оставшиеся места заполняются другим. В бэктесте v5
используются 817 исторических ID с проверкой повторов, фид для метрик не нужен.

Команды ниже выполняются из корня интеграционной рабочей копии.
Официальный baseline заказчика использует `openpyxl`.

```bash
XLSX="../Датасет_Рекомендации_ЛК_v5.xlsx"
python3 -B -m softline_candidates.integration_experiment --stage smoke \
  --workbook "$XLSX" --feed ../data/Mindbox.yml.gz
python3 -B -m softline_candidates.integration_experiment --stage inner --workbook "$XLSX"
python3 -B -m softline_candidates.integration_experiment --stage official \
  --workbook "$XLSX" --baseline "../baseline (1).py"
python3 -B -m unittest discover -s tests -q
```

### Чувствительность к сборке пула

Внутреннее сравнение квот 3:1 и 1:1 и лимитов 20, 50 и полного пула:

```bash
python3 -B -m softline_candidates.pool_assembly_experiment \
  --workbook "../Датасет_Рекомендации_ЛК_v5.xlsx"
```

Во всех режимах источник TF-IDF отдаёт до 20 ID. Полный пул объединяет их со всеми допущенными историческими кандидатами. Отчёт использует только два внутренних среза.

### Явный вес TF-IDF в ранжировании

На историческом пуле `text_weight=0.0` (значение по умолчанию) вызывает
прежний ранжировщик Серёжи. `text_weight=0.20` использует проверенную формулу
`H / max(H в пуле) + 0.20 × max(TF-IDF по якорям)`. При нулевом максимуме
историческая часть равна нулю. Для кандидата без текстового сигнала прибавка
равна нулю. Этот параметр применяется после сборки пула. Для каталожного
демо действуют прежний допуск и порядок, в том числе для офферов без `item_id`.

Вызывающий код строит индексы один раз на срез из нормализованных продаж
с полями `client_id`, `order_week`, `order_id`, `item_id`, `item_name`.
`fit_retrieval_sources` берёт недели и названия только до `cutoff` включительно.
`titles.neighbors` ищет по названиям купленных товаров и отдаёт до 20 уникальных
новых ID с исходными TF-IDF-скорами по якорям. Эти записи передаются вместе
с co-purchase и переходами даже при `text_weight=0.0`.

```python
from softline.purchases import PurchaseIndex
from softline_candidates.ranking_adapter import basket_neighbors, build_and_rank, fit_retrieval_sources

# sales, cutoff (YYYY-MM-DD), service, context, snapshot и as_of задаёт вызывающий код.
purchase_index = PurchaseIndex.from_sales(sales, cutoff)
transitions, titles = fit_retrieval_sources(sales, cutoff)
history = context.history
neighbors = [
    *basket_neighbors(purchase_index, history),
    *transitions.neighbors(history),
    *titles.neighbors(history),
]
for weight in (0.0, 0.20):
    result = build_and_rank(
        service, context, neighbors, snapshot, "backtest", as_of=as_of,
        purchase_index=purchase_index, limit_retrieval=True, text_weight=weight,
    )
    print(weight, [card["item_id"] for card in result["cards"]])
```

**12,66% Precision@3** — результат интегрированного пула по когорте A на
официальном test v5 с `text_weight=0.0`. TF-IDF участвовал в сборке пула,
а итоговые позиции определял исторический скор Серёжи. **12,74% Precision@3** —
результат по когорте A на внутреннем мартовском срезе с `text_weight=0.20`
при том же правиле сборки `3:1 / K=20`. E5 остаётся отдельным экспериментом.

Проверка обеих конфигураций через рабочий вызов на мартовском срезе и в демо:

```bash
python3 -B -m softline_candidates.working_text_ranking_check \
  --workbook "../Датасет_Рекомендации_ЛК_v5.xlsx" --feed ../data/Mindbox.yml.gz
```


Синтетическая проверка пула и демо через `build_and_rank` без Excel и фида:

```bash
python3 -B -m unittest discover -s tests -p test_ranking_integration.py -v
```
