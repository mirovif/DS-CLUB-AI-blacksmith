# Кандидаты и проверки каталога

Пакет принимает профиль, историю покупок, статистических соседей и снимок каталога. Он возвращает допущенные предложения, подтверждённые факты и причины исключения. Совместный адаптер передаёт пул ранжировщику Серёжи.

```python
from softline_candidates.ranking_adapter import build_and_rank
from softline_candidates.synthetic_demo import AS_OF, make_example

service, context, snapshot, neighbors = make_example()
result = build_and_rank(service, context, neighbors, snapshot, "demo", as_of=AS_OF)
print(result["cards"], result["excluded"])
```

В режиме `demo` предложение может иметь только `offer_id`. Допуск зависит от подтверждённой связи, цены, наличия и ограничений покупателя. В `backtest` используются исторические `item_id` и срез до даты оценки.

```sh
python3 -m softline_candidates.synthetic_demo
python3 -m unittest discover -s tests -p test_ranking_integration.py -v
```

[Запуск общей витрины](../README.md) · [Воспроизведение v5](../docs/purchase-ranking.md) · [Эксперименты](../docs/experiments/)
