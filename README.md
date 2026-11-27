# Рекомендации для личного кабинета Softline

Локальное демо хакатона. Личный кабинет читает учебную историю покупок, показывает до трёх подходящих товаров и объясняет выбор. Подбор использует общий модуль кандидатов и ранжирования.

## Docker Compose с PostgreSQL

На машине с Docker Engine и Compose из корня репозитория:

```sh
docker compose up --build --wait
docker compose exec -T db pg_isready -U softline -d softline
curl --fail http://127.0.0.1:8765/healthz
```

[ЛК в шаблонном режиме](http://127.0.0.1:8765/) доступен без ключа.
На чистой машине Docker скачает `postgres:16`, базовый образ `python:3.13-slim`
и Python-зависимости при сборке приложения. PostgreSQL загрузит три учебных
профиля, а индексы подбора построятся из синтетических продаж в репозитории.
Для запуска на другом порту задайте `SOFTLINE_PORT` перед `docker compose up`.

## Живое «Почему?» через Docker Compose и Ollama

Запустите отдельный Compose-проект, чтобы сохранить шаблонный ЛК на 8765.
На Mac с Docker Desktop выделите виртуальной машине достаточно памяти для
Ollama и модели. При медленном CPU используйте нативный Python-запуск ниже.

```sh
export SOFTLINE_PORT=8768
docker compose -p softline-ollama -f compose.yaml -f compose.ollama.yaml up --build --wait
docker compose -p softline-ollama -f compose.yaml -f compose.ollama.yaml exec -T ollama ollama pull qwen3:4b
docker compose -p softline-ollama -f compose.yaml -f compose.ollama.yaml exec -T ollama ollama list
```

Дополнительно Docker скачает образ `ollama/ollama:0.40.18`, а `ollama pull`
загрузит около 2,5 ГБ весов `qwen3:4b` в постоянный том `ollama_models`.
Здоровье контейнеров не означает, что загрузка модели завершилась. Дождитесь
появления `qwen3:4b` в `ollama list`. Веса и ключи не входят в образ приложения.
В Compose один запрос «Почему?» получает общий лимит 150 секунд на три шага Ollama.
Браузер ожидает ответ до 155 секунд. Эти значения учитывают запуск модели на CPU
в Docker Desktop. Первый запрос после старта Ollama включает загрузку модели
в память. `ollama list` показывает скачанную модель, а `ollama ps` — загруженную.
Лимит для запуска без `--ollama` по-прежнему составляет до 60 секунд.
Ollama доступна только по loopback в общей сетевой области с приложением.

Откройте [живой ЛК](http://127.0.0.1:8768/) и нажмите «Почему?» у карточки
«Гранит: Журнал аудита» с пометкой «Из каталога». Когда ответ появится, проверьте
журнал PostgreSQL:

```sh
docker compose -p softline-ollama -f compose.yaml -f compose.ollama.yaml exec -T db \
  psql -U softline -d softline -c "SELECT details FROM demo_events WHERE event = 'explanation' AND details->>'offer_id' = 'offer-b2b-audit' ORDER BY id DESC LIMIT 1"
```

Успешная запись содержит `model_status=ok`, `fallback=false` и успешные
`check_offer` и `get_offer_evidence` для `offer-b2b-audit`. Флаг `--ollama`
использует структурированный JSON для «Почему?» с `qwen3:4b`. Сравнение
остаётся на штатном транспорте Ollama.

### Проверка первого и повторных запросов

Перед первым кликом «Почему?» в новом Compose-проекте проверьте, что модель
скачана по `ollama list` и ещё отсутствует в `ollama ps`. Перед каждым повтором
убедитесь, что `qwen3:4b` осталась в памяти:

```sh
docker compose -p softline-ollama -f compose.yaml -f compose.ollama.yaml exec -T ollama ollama ps
```

В контрольном прогоне коммита `806b190` на CPU в Docker Desktop Playwright
нажал «Почему?» у карточки «Гранит: Журнал аудита» (`item_id=null`). Веса уже
были в томе. Время взято из `latency_ms` в журнале PostgreSQL.

| Запрос | Время | `model_status` | `fallback` | `check_offer` | `get_offer_evidence` |
| --- | ---: | --- | --- | --- | --- |
| Первый после старта | 99,6 с | `ok` | `false` | `ok` | `ok` |
| Первый повтор | 74,6 с | `ok` | `false` | `ok` | `ok` |
| Второй повтор | 83,5 с | `ok` | `false` | `ok` | `ok` |

Во всех трёх запросах оба инструмента проверили один оффер `offer-b2b-audit`.
Время ответа зависит от ресурсов Docker Desktop и состояния модели.

Остановить живой стенд можно через
`docker compose -p softline-ollama -f compose.yaml -f compose.ollama.yaml down`.
Тома с базой, включая журнал, и с моделью сохраняются. Шаблонный стенд останавливается
командой `docker compose down`.

## Демо проверенных каталожных связок

Дополнительный Compose-файл включает синтетические профили Office → ContentReader,
Endpoint → защита почты и контроль Windows → Kaspersky Standard. Цены и
характеристики трёх офферов зафиксированы на снимке 26.11.2026 18:31 МСК.
Синтетическое время проверки — 27.11.2026 00:00 МСК. Цены относятся к снимку.
В почтовом сценарии цена указана за один адрес, профиль содержит 10 адресов.

```sh
SOFTLINE_PORT=8772 docker compose -p softline-catalog-demo \
  -f compose.yaml -f compose.ollama.yaml -f compose.catalog-review.yaml up --build --wait
docker compose -p softline-catalog-demo \
  -f compose.yaml -f compose.ollama.yaml -f compose.catalog-review.yaml exec -T ollama ollama pull qwen3:4b
python3 -B tests/catalog_review_browser.py --base-url http://127.0.0.1:8772/
```

[ЛК демо-проверки](http://127.0.0.1:8772/) открывает профили через «Демо-режим».
В PostgreSQL хранятся покупка и тип покупателя. Технические условия и категория
организации заданы в синтетических профилях для воспроизводимости.

## Запасной запуск без Docker

Для шаблона используйте `python3 -B -m softline serve --port 8769`.
Для живого режима запустите локальный `ollama serve`, если он ещё не работает,
и один раз выполните `ollama pull qwen3:4b`. Из корня репозитория:

```sh
env -u DATABASE_URL \
  SOFTLINE_LLM_BASE_URL=http://127.0.0.1:11434/v1 SOFTLINE_LLM_MODEL=qwen3:4b \
  SOFTLINE_LLM_TIMEOUT=60 python3 -B -m softline serve --live --ollama --port 8768 \
  --journal /tmp/softline-ollama-8768.jsonl
```

[ЛК](http://127.0.0.1:8768/) использует встроенную синтетику. Чтобы подключить
локальный PostgreSQL, установите зависимости из `requirements.txt` и
передайте `DATABASE_URL` вместо `env -u DATABASE_URL`. При работе с БД события
пишутся в `demo_events`.

## Что показать на защите

1. У профиля B2B одна покупка и три предложения. Одно пришло из каталога за пределами истории продаж. В разделе «Рекомендации» раскройте «Граф связей и причины исключений», чтобы показать источники и причины.
2. Нажмите «Почему?» и «Сравнить». В «Демо-режиме» выберите «Изменить цену первой карточки», нажмите «Почему?» у первой карточки и «Обновить рекомендации». Старая карточка снимается, а после обновления отображается новая цена.
3. Переключитесь на B2C с двумя предложениями и на пустой профиль. Сценарии «Источник условий недоступен» и «Обычная выдача» показывают отказ и восстановление каталога.

## Проверки

Для локальных команд нужен Python 3.13 или новее.

```sh
python3 -m unittest discover -s tests -q
python3 -m softline agent-eval
docker compose exec -T -e SOFTLINE_TEST_DATABASE_URL=postgresql://softline@db/softline app python -B - < tests/test_storefront.py
docker compose exec db psql -U softline -d softline -c "SELECT at, event, decision_id, details FROM demo_events ORDER BY id DESC LIMIT 12;"
```

Тест PostgreSQL использует временную схему. Профили, цены и доказательства на витрине учебные. Бэктест на оригинальном Excel описан в [документации ранжирования](docs/purchase-ranking.md). Параметры живого агента и прежние результаты собраны в [передаче проекта](HANDOFF.md).


Для браузерной проверки установите Playwright и Chromium в локальное тестовое окружение. Команда `python3 -B tests/browser_smoke.py` сама поднимает backend на свободном порту. Для проверки уже запущенного стенда передайте `--base-url http://127.0.0.1:8765/`.

## Связь с фронтендом

`GET /api/recommendations` возвращает историю покупок, решение и готовые карточки. Серверный маршрут вызывает `DemoCatalog.select()`, который запускает `build_and_rank()` в режиме `demo`. Снимок каталога и профили учебные. Индексы co-purchase, переходов и TF-IDF строятся один раз из `data/demo_training_sales.json`. История сессии при запуске с `DATABASE_URL` читается из PostgreSQL. Полную проверку исторического ранжирования выполняют отдельно по протоколу v5.

Карточка содержит `offer_id`, `name`, `available`, числовой `amount` в единицах валюты, `currency`, `fact`, `source_url`, `checked_at` и `version`. У каталожных офферов `item_id` может отсутствовать. Сервер добавляет `offer_ref` к текущему решению. Этот идентификатор используется в `POST /explanations` для действий `why` и `compare`, а вместе с `decision_id` — в `POST /api/impressions` для регистрации показов. При `changed` или `unavailable` кабинет снимает карточки, указанные в ответе.
