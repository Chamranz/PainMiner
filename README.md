# Pain Miner

Собирает публичные сигналы рунета, находит повторяющиеся боли, за решение которых платят, оценивает экономику и готовит отчёт, BRIEF и журнал экспериментов фермы.

Статус: **M6 (MVP)**. M1 — сбор и хранение, M2 — префильтр и LLM-обработка, M3 — кластеры болей, M4 — обогащение и доказательный скоринг, M5 — отчёт и Telegram, M6 — BRIEF, контракт фермы и журнал keep/kill. Подробный план: [plans/painminer-m3-m6-plan.md](plans/painminer-m3-m6-plan.md), требования: [BRIEF.md](BRIEF.md).

## Замкнутый контур

```
collect → anonymize → prefilter → LLM filter → extract
→ embed → cluster → dedupe vs history → enrich → score
→ report → решение владельца → BRIEF.md → Claude Code → deploy
→ farm metrics → Prometheus → experiment journal → keep/kill
→ blacklist + перекалибровка весов → score
```

Цель — не «найти больше болей», а **не ошибаться в тех, что попадают в топ**, и проверять идеи по фактическим оплатам.

## Быстрый старт

```bash
cp .env.example .env            # заполнить AUTHOR_HASH_SALT, POSTGRES_PASSWORD, QWEN_TOKEN
uv sync
docker compose up -d postgres   # Postgres 16 + pgvector на 127.0.0.1:55433
uv run painminer db-upgrade
uv run painminer collect        # один инкрементальный прогон всех включённых источников
uv run painminer process        # prefilter → LLM filter → extract
uv run painminer cluster        # эмбеддинги → кластеры → pain cards
uv run painminer score          # обогащение → скоринг → проверка доказательств
uv run painminer report         # Markdown-отчёт без отправки (dry-run)
uv run pytest                   # юнит-тесты + интеграционные тесты на БД painminer_test
```

Боевой режим: `docker compose up -d`. Сервис `worker` применяет миграции и по расписанию запускает сбор (04:00 МСК), обработку (06:00), кластеризацию (06:30), скоринг (07:00), журнал экспериментов (07:30) и отчёт по понедельникам (09:00). `/metrics` и `/health` доступны на `127.0.0.1:9108`. Сервис `bot` запускает Telegram-бота с кнопками решений.

## Команды

| Команда | Что делает |
| --- | --- |
| `painminer collect [-s SRC]` | сбор, анонимизация, запись в БД (повторный запуск не создаёт дублей) |
| `painminer process [--stage ...] [--limit N]` | префильтр → LLM filter → extract в рамках недельного бюджета |
| `painminer cluster [--limit N] [--no-llm]` | локальные эмбеддинги, HDBSCAN, дедупликация, `pain_cards` |
| `painminer score [--limit N]` | Wordstat/конкуренты, 7 факторов, экономика, стопперы, evidence-gate |
| `painminer report [--send] [--week 2026-W47]` | Markdown-отчёт; без `--send` печатает в stdout |
| `painminer bot` | Telegram long-polling: кнопки «Делаем / Нет / Позже», `/report`, `/journal`, `/brief` |
| `painminer journal` | ежедневный снимок метрик фермы и рекомендация keep/kill/watch |
| `painminer retro` | месячное ретро: остаться в кольце ниши или перейти дальше |
| `painminer brief <pain_id> [--force]` | `~/Business/<slug>/BRIEF.md` + контракт + шаблон сервиса |
| `painminer calibrate [--min-tests 10]` | перекалибровка весов по исходам keep/kill |
| `painminer dry-run [--fixtures] [--add src=N]` | оценка недельной стоимости LLM без вызовов |
| `painminer golden sample/label/eval` | golden set: выборка, разметка, precision/recall |
| `painminer budget` | расход и остатки недельного бюджета по группам |
| `painminer purge` | обнуляет полные тексты старше `storage.text_ttl_days` |
| `painminer worker` | планировщик + `/metrics` + `/health` |
| `painminer db-upgrade` | миграции Alembic |
| `painminer tg-discover SEED...` | подбор Telegram-каналов (не нужен для регулярного сбора) |

## Источники

| slug | статус | как |
| --- | --- | --- |
| `fl_ru` | включён | sitemap проектов + JSON-LD страниц |
| `kwork` | включён | sitemap заявок + `stateData` страниц |
| `habr_qna` | включён решением владельца | теги → `/q/<id>` |
| `telegram_web` | включён решением владельца | `t.me/s/` + виджет комментариев, только `sources/telegram_approved.yaml` |
| `csv_import` | включён | `imports/<origin>/*.csv`, формат в [imports/README.md](imports/README.md) |

Telegram-сбор ограничен: `max_posts_per_run` (2000) и `max_discussions_per_run` (50). Обсуждения — самая дорогая часть, поэтому они распределяются по прогонам, а не собираются все за ночь. Список approved-каналов: [sources/telegram_approved.yaml](sources/telegram_approved.yaml).

## Обогащение: честные fallback-провайдеры

Внешние API не обязательны. Если доступа нет, сервис пишет «нет данных» и ставит фактору 0, а не выдумывает цифры.

- **Wordstat** (`enrich.wordstat.provider`): `none`, `csv`, `yandex_cloud`.
  CSV: `imports/wordstat/*.csv` с колонками `query,monthly_volume`.
- **Конкуренты** (`enrich.competitors.provider`): `none`, `csv`, `yandex_cloud`.
  CSV: `imports/competitors/*.csv` с колонками `query,name,url,price_rub,weakness`.
- **Yandex Cloud**: endpoint и ключи задаются в `config/painminer.yaml` и env (`YANDEX_CLOUD_API_KEY`, `YANDEX_CLOUD_FOLDER_ID`). Без них провайдер автоматически откатывается в `none`.

## Скоринг и доказательства

Каждая подоценка — 0–5 и ссылается на доказательства. Нет доказательств — 0.

| Фактор | Вес | Источник доказательств |
| --- | --- | --- |
| Повторяемость | 0.13 | уникальные авторы и **типы** источников (два чата — один тип) |
| Деньги | 0.22 | фриланс-цены, упоминания цены, платные конкуренты; потери и B2B — только бонус |
| Спрос | 0.14 | Wordstat-запросы (короткие head-фразы) |
| Конкуренция (инверсия) | 0.09 | конкуренты с ценой/URL |
| Собираемость | 0.14 | структура идеи (`spec_ok`), интеграции, лицензии, закрытые данные |
| Близость к нише | 0.04 | сегмент и квота |
| Экономика | 0.14 | цена × спрос × допущения CTR/конверсии |
| **Клин** | **0.10** | чем идея лучше текущего решения; слабости конкурентов |

Экономика показывает ожидаемую выручку, маржу, CAC-потолок и явно помечает допущения. Если спроса нет — 0 и «нет данных». Стопперы (медицина, финансы, юридические услуги, азарт, ПДн, обход защит, серая тематика) выносят идею в отдельный список.

**Гейт качества.** В топ попадают только карточки, у которых есть структурированная идея (`input → output`, кто платит, триггер, первый канал, kill-signal), доказательство оплаты (цена или платный конкурент), минимум два типа источников или 5+ авторов, и кластер не помечен `weak`. Топ не добивается до пяти слабыми карточками: остальные уходят в «Почти прошли» с точной причиной и подсказкой, каких данных не хватает.

`painminer score` проверяет, что все `evidence_id` существуют, а цитаты дословно есть в сохранённом тексте. При провале карточка получает статус `needs_review`, а все оценки обнуляются.

## Ферма: BRIEF, контракт и журнал экспериментов

- `config/farm.yaml`: `business_dir`, `prometheus_url`, пороги keep/kill, ёмкость портфеля, кольцо ниши.
- Кнопка «Делаем» создаёт `~/Business/<slug>/BRIEF.md` в формате [BRIEF.md](BRIEF.md), плюс `CONTRACT.md`, `farm_contract.py`, `Dockerfile`, `docker-compose.yml` и `.env.example`.
- Контракт сервиса: `GET /health`, `GET /metrics`, события `visit → start → result_shown → paywall_view → pay_click → paid`, метрики `farm_funnel_events_total`, `farm_revenue_rub_total`, `farm_errors_total`, `farm_health`.
- `painminer journal` раз в день забирает метрики из Prometheus, сравнивает с порогами и ставит `keep | kill | watch | insufficient_data`. В понедельничном отчёте есть блок «Идущие тесты» с кнопками «Оставить / Убить / Продлить».
- Убитые идеи попадают в dedupe-историю и не предлагаются повторно, пока доказательств не станет существенно больше.
- После 10+ завершённых тестов веса скоринга перекалибровываются логистической регрессией; до этого калибровка только логируется.
- Раз в месяц `painminer retro` проверяет триггеры перехода на следующее кольцо ниши.

## Приватность

- Анонимизация выполняется до записи в БД: телефоны, email, `@ники`, ссылки на профили, ИНН, карты; имена — NER (Natasha), бренды из `anonymize.keep_terms` не маскируются.
- Автор хранится только как `HMAC-SHA256(source:handle, AUTHOR_HASH_SALT)`. В `documents` нет колонок для имён и ников.
- Полный текст хранится 180 дней, затем обнуляется. Цитаты-доказательства хранятся бессрочно.
- Фикстуры тестов собраны из реальных страниц, но идентификаторы заменены на `test_*`.

## LLM

AITunnel, `qwen3.6-35b-a3b`, бюджет **500 ₽ в неделю**. Доли: filter 20%, extract 45%, synthesize + score 20%, spec и отчёт 10%, резерв 5%. Цены в конфиге (`price_in_rub_per_1m` / `price_out_rub_per_1m`) — **заглушка 40 ₽ / 200 ₽ за 1М токенов**; замените на значения из личного кабинета AITunnel. Каждый вызов пишет фактические токены и рубли в `llm_calls` и `llm_cost_rub_total`.

`painminer dry-run` учитывает filter, extract и synthesize; после golden set и первых фактических вызовов цены и доля болей берутся из ledger.

## Порты и окружение

- Postgres: `127.0.0.1:55433` (5433 занят другим сервисом).
- Worker: `127.0.0.1:9108` (`/metrics`, `/health`).
- `BUSINESS_DIR` (по умолчанию `../Business`) монтируется в контейнеры как `/business`.
- `reports/` и `models_cache/` — локальные volume, не коммитятся.

## Первый реальный прогон (2026-11-22)

- Telegram approved-каналы: **5002 документа**, 0 предупреждений, 13 каналов.
- Префильтр: **603 прошли** (12%), 4899 отклонены, 90 дублей.
- LLM-фильтр на 35 текстах: 22 боли, 13 не-болей, **0.28 ₽**.
- Extract на 20 текстах: 13 сигналов, 12 цитат подтверждены, 3 ошибки, **1.36 ₽**.
- Кластеризация: 13 документов → 1 кластер, LLM-название, **0.49 ₽**.
- Скоринг: **2.40/5**, ниже порога 3.0. Слабые факторы: спрос 0, экономика 0,
  собираемость 1.5 (MVP требовал мониторинга закрытого кабинета), конкуренция 0.
- Итог: идея не попала в топ и не была предложена к запуску — это ожидаемое поведение.
  BRIEF-артефакт сохранён в `~/Business/zaderzhki-vyplat-i-shtrafy-na-wildberries-poterya/`
  как пример формата, но решение по ней не принято.
- Стоимость прогона: **2.13 ₽** из 500 ₽/нед.

## Ограничения и что осталось открытым

- Telegram и Habr Q&A включены решением владельца несмотря на ограничения в соглашениях; риск принят владельцем.
- Без ключей Yandex Cloud спрос и конкуренция честно равны 0; для реального скоринга нужен Wordstat CSV или API.
- Без `TELEGRAM_BOT_TOKEN` отчёт печатается в stdout, кнопки не работают.
- Без `prometheus_url` журнал экспериментов пишет `insufficient_data`; метрики фермы появятся после деплоя первого сервиса.
- Golden set на 200 текстов размечает владелец; без него precision фильтра неизвестна.
- `models_cache` нужно прогреть на VM (fastembed/Natasha скачивают модели при первом запуске).
