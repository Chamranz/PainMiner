# Changelog

## Первый реальный прогон и калибровка (2026-11-22)

### Проверено на реальных данных
- Telegram: 5002 документа из 13 approved-каналов, без предупреждений.
- Префильтр: 603/5002 (12%), 90 дублей.
- LLM filter: 22 боли / 13 не-болей на 35 текстах, 0.28 ₽.
- Extract: 13 сигналов, 12 подтверждённых цитат, 3 ошибки, 1.36 ₽.
- Cluster: 13 документов → 1 кластер, LLM-название, 0.49 ₽.
- Score: 2.40/5; идея ниже порога 3.0 и не попала в топ.

### Исправлено
- Цена-гипотеза 200 000 ₽ (потеря) больше не принимается за цену продукта: диапазон 100–50 000 ₽, иначе default.
- `money.median_price_rub` отделён от `median_money_rub` (потери не влияют на цену продукта).
- `buildability` снижается до 1.5, если MVP требует личного кабинета, закрытого API или мониторинга.
- Промпт synthesize требует self-contained MVP: калькулятор, чек-лист, генератор, анализ CSV/скриншота.
- В отчёт попадают только идеи выше `min_total_for_top`; остальные — в «Почти прошли».
- Карточки `approved` и `deferred` больше не исчезают из отчёта.
- `synthesize` работает без thinking и с ограниченным payload (8 цитат × 700 символов).
- `dry-run` считает объём по `published_at` и не завышает его из-за бэкфилла.
- `recommendation` расширен до `varchar(32)` для `insufficient_data`.

## M6 — ферма, BRIEF и журнал экспериментов (2026-11-22)

### Добавлено
- `config/farm.yaml`: `business_dir`, `prometheus_url`, пороги keep/kill, ёмкость портфеля, кольца ниши.
- Контракт сервиса фермы: `/health`, `farm_funnel_events_total`, `farm_revenue_rub_total`, `farm_errors_total`, `farm_health`; шаблон `templates/farm_service/`.
- Генератор `~/Business/<slug>/BRIEF.md` + `CONTRACT.md`, `farm_contract.py`, `Dockerfile`, `docker-compose.yml`, `.env.example`.
- Ежедневный журнал экспериментов: Prometheus → пороги → `keep | kill | watch | insufficient_data`.
- Кнопки «Оставить / Убить / Продлить» в Telegram; убитые идеи исключаются из повторных предложений.
- Месячное ретро колец ниши (`painminer retro`) и перекалибровка весов после 10+ тестов.
- Docker volumes для `~/Business`, `reports`, `models_cache`; отдельный сервис `bot`; healthcheck worker.

## M5 — отчёт и Telegram (2026-11-22)

### Добавлено
- Markdown-отчёт: топ-5 core/explore, «почти прошли», стопперы, `needs_review`, идущие тесты, здоровье пайплайна.
- Telegram-доставка без дополнительной зависимости: `sendMessage`, inline-кнопки «Делаем / Нет / Позже», split длинных сообщений, dry-run без токена.
- Бот: `/report`, `/journal`, `/brief`, `/reason`, `/experiments`; запись решений в `decisions`.
- Планировщик: отчёт по понедельникам 09:00 МСК.

## M4 — обогащение и скоринг (2026-11-22)

### Добавлено
- Wordstat и конкуренты: провайдеры `none`, `csv`, `yandex_cloud`; кэш в `enrichment_cache`; нет данных = 0.
- Денежные сигналы: медиана фриланс-цен, price mentions, потери, B2B.
- 7 факторов с evidence-gate, стопперы, экономика (выручка, маржа, CAC-потолок).
- Проверка доказательств: `evidence_id` существует, цитата дословно есть в тексте; иначе все оценки 0.
- Калибровка весов логистической регрессией после 10+ тестов.

## M3 — кластеры болей (2026-11-22)

### Добавлено
- Локальные эмбеддинги fastembed с офлайн-fallback на hashing; pgvector, инкрементальная обработка.
- HDBSCAN + greedy cosine fallback, центроиды, representative docs.
- LLM-название кластера (`synthesize/v1`) и детерминированный fallback без LLM.
- Дедупликация с историей и журналом тестов; убитые идеи не повторяются без новых сильных сигналов.
- Отдельный тип кластера `freelance_demand`: N заказчиков × медианная цена.
- Таблицы `embeddings`, `pain_clusters`, `cluster_members`, `pain_cards`; CLI `painminer cluster`.

## M2 — префильтр и LLM-обработка (2026-11-22)

### Добавлено
- Префильтр: эвристики + SimHash, golden set (sample/label/eval), precision/recall/noise_cut.
- LLM-клиент AITunnel: кэш, ретраи, JSON-валидация, ledger, недельный бюджет с долями и дневным сглаживанием.
- Пайплайн `prefilter → filter → extract`, resumable backlog, quote verification.
- Холостой расчёт стоимости с filter/extract/synthesize.
- `/health` вместе с `/metrics`; `SERVICE_UP`; лимиты Telegram-обсуждений.

### Исправлено
- `AuthorType` поддерживает `customer`; числовые поля LLM устойчивы к «30 000 ₽» и «1,5 тыс.».
- Общий лимит бюджета учитывает все группы задач, а не только `budget_shares`.
- Telegram-сбор ограничен `max_discussions_per_run`, добавлены fallback-селекторы обсуждений.
- `insufficient_data` больше не обрезается в `varchar(16)`.

## M1 — каркас и сбор (2026-11-04)

### Добавлено
- Проект на uv (Python 3.12), docker-compose (Postgres 16 + pgvector и `worker` с APScheduler), Alembic.
- Модели БД: `runs`, `sources`, `documents`, `tg_channels`. В `documents` есть уникальный ключ `(source, external_id)`; автор хранится только как HMAC; у полного текста есть TTL.
- Интерфейс коллектора (`collect(cursor) -> CollectResult`) с чистыми `parse_*`-функциями для тестов на фикстурах.
- `PoliteClient`: robots.txt (Protego, с поддержкой wildcard), паузы между запросами к одному хосту, ретраи на 429/5xx, при 403 или капче — `SourceBlocked` и статус `degraded`.
- Коллекторы: `fl_ru`, `kwork` (включены), `habr_qna` и `telegram_web` (готовы, но выключены до решения владельца по ToS), `csv_import`.
- Анонимизатор: регулярки + Natasha NER со стоп-листом брендов.
- Подбор Telegram-каналов (`painminer tg-discover`) и `sources/telegram_candidates.csv`.
- Метрики Prometheus: собрано, вставлено, ошибки коллекторов, длительность, число HTTP-запросов.
- Справка по источникам `sources/README.md`.

### Решения
- Хабр Фриланс исключён: robots.txt `Disallow: /`.
- У FL.ru RSS запрещён robots.txt, поэтому сбор идёт через официальный sitemap проектов.
- У Kwork пагинация запрещена robots.txt, поэтому сбор идёт через sitemap заявок.
- Postgres Pain Miner опубликован на порту 55433, потому что 5433 занят другим сервисом.
- 403 на отдельной карточке FL.ru/Kwork (скрытые и PRO-проекты) считается `restricted`. Источник уходит в `degraded` только после 5 таких ответов подряд.
