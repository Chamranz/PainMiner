# PainMiner: от M2 к рентабельной ферме (M2 → M6)

Дата: 2026-11-21. Режим: Architect. Код не менялся.

## 1. Что уже есть

**M1 — сбор и хранение.**
- Коллекторы: [`fl_ru`](src/painminer/collectors/fl_ru.py:94), [`kwork`](src/painminer/collectors/kwork.py:77), [`habr_qna`](src/painminer/collectors/habr_qna.py:93), [`telegram_web`](src/painminer/collectors/telegram_web.py:217), [`csv_import`](src/painminer/collectors/csv_import.py:56).
- Анонимизация до записи в БД: [`Anonymizer`](src/painminer/anonymize/anonymizer.py:30).
- Модели БД: [`documents`, `runs`, `sources`, `tg_channels`](src/painminer/db/models.py:33).
- Prometheus-метрики сбора: [`src/painminer/metrics.py`](src/painminer/metrics.py:1).
- Планировщик: [`src/painminer/scheduler.py`](src/painminer/scheduler.py:18).

**M2 — обработка.**
- Префильтр: эвристики + SimHash: [`heuristics.py`](src/painminer/prefilter/heuristics.py:16), [`simhash.py`](src/painminer/prefilter/simhash.py:52).
- LLM-клиент AITunnel: кэш, ретраи, JSON-валидация, ledger: [`client.py`](src/painminer/llm/client.py:89).
- Недельный бюджет 500 ₽ с долями и дневным сглаживанием: [`budget.py`](src/painminer/llm/budget.py:49).
- Пайплайн prefilter → LLM filter → extract: [`process.py`](src/painminer/pipeline/process.py:272).
- Golden set: сэмплинг, разметка, precision/recall: [`golden.py`](src/painminer/quality/golden.py:49).
- Холостой расчёт стоимости: [`dry_run.py`](src/painminer/quality/dry_run.py:65).
- Промпты filter/extract: [`prompts/filter/v1.md`](prompts/filter/v1.md:1), [`prompts/extract/v1.md`](prompts/extract/v1.md:1).

**Конфигурация.**
- Telegram и Habr Q&A включены решением владельца; approved-каналы лежат в [`sources/telegram_approved.yaml`](sources/telegram_approved.yaml:7).
- Бюджет и задачи LLM: [`config/painminer.yaml`](config/painminer.yaml:45).

**Чего нет:** модулей кластеризации, дедупликации с историей, обогащения, скоринга, отчёта, Telegram-бота, генератора BRIEF, farm-контракта и журнала экспериментов. Пайплайн обрывается на `extract`; `pain_signals` есть, но `pain_cards` нет.

## 2. Что мешает получать по-настоящему рентабельные идеи

1. **Нет экономики.** Скоринг из брифа не реализован; нет фактора «экономика», нет расчёта цены, выручки, CAC и окупаемости. Боль без денег будет попадать в топ.
2. **Мало данных для кластеров.** Холостой расчёт даёт ~61 ₽/нед из 500 ₽. При таком объёме кластеры будут шумом из нескольких постов. Нужно увеличить поток, прежде всего комментарии Telegram, и ввести порог достаточности данных.
3. **Telegram-сбор не ограничен.** [`TelegramWebCollector.collect()`](src/painminer/collectors/telegram_web.py:232) не использует `max_items_per_run`, а [`_collect_comments()`](src/painminer/collectors/telegram_web.py:287) обходит все посты. При 13 каналах × 5 страниц × 20 постов × до 50 комментариев это десятки тысяч запросов; при паузе 2 с — дни. Это блокер первого реального прогона.
4. **Нет обратной связи.** Убитые идеи не исключаются, веса не калибруются, нет журнала «скор при отборе vs фактический исход». Без этого система не учится на бизнес-результате.
5. **Нет доказательной дисциплины для скоринга.** Проверяется только цитата при extract. Для каждой подоценки нужны `evidence_id`, а подоценка без доказательств должна быть 0.
6. **Идеи не превращаются в сервисы.** Нет генератора BRIEF, контракта `/health` + воронка + выручка, нет ежедневного журнала экспериментов и рекомендаций keep/kill.
7. **Операционные долги.** Нет `.gitignore` и первого коммита; README/CHANGELOG устарели; worker не пересобран; цены AITunnel — заглушка; модели Natasha/fastembed не прогреты; у PainMiner нет `/health`; в Docker нет volume для отчётов, `~/Business` и кэша моделей.

## 3. Конкретные риски и баги, найденные при аудите

| # | Где | Проблема | Что делать |
|---|-----|----------|------------|
| 1 | [`telegram_web.py:232`](src/painminer/collectors/telegram_web.py:232) | `max_items_per_run` не enforced; комментарии собираются для всех постов | Ограничить посты и обсуждения на прогон; приоритет новым; хранить очередь в cursor |
| 2 | [`budget.py:77`](src/painminer/llm/budget.py:77) | Общий лимит считает только группы из `budget_shares` | Считать все группы ledger или добавить новые группы в конфиг |
| 3 | [`dry_run.py:107`](src/painminer/quality/dry_run.py:107) | Оценка только filter/extract; synth/score/spec/report не учтены | Расширить dry-run на все задачи и реальные цены |
| 4 | [`schemas.py:11`](src/painminer/schemas.py:11) | `AuthorType` не содержит `customer`, хотя Kwork пишет `customer` | Добавить `customer` или маппить при extract |
| 5 | [`process.py:203`](src/painminer/pipeline/process.py:203) | Повторяемость по `author_hash` недооценит FL.ru, где автора нет | Считать `COALESCE(author_hash, 'doc:' || id)` как отдельного автора |
| 6 | [`telegram_web.py:147`](src/painminer/collectors/telegram_web.py:147) | Селекторы обсуждений проверены только на фикстуре | Проверить на реальных страницах 2–3 каналов, добавить fallback-селекторы |
| 7 | [`README.md:5`](README.md:5) | README говорит M1 и «TG/Habr выключены», конфиг включает их | Обновить README и CHANGELOG |
| 8 | корень проекта | Нет `.gitignore`; риск закоммитить `.env` | Создать `.gitignore` до первого коммита |
| 9 | [`docker-compose.yml:22`](docker-compose.yml:22) | Нет volumes для `reports/`, `~/Business`, `models_cache/` | Добавить volumes и сервис `bot` |
| 10 | [`pyproject.toml:9`](pyproject.toml:9) | Нет зависимостей для бота и farm-контракта | Добавить `python-telegram-bot`/`aiogram`, `fastapi`, `uvicorn`; HDBSCAN взять из sklearn |

## 4. Целевая архитектура

```mermaid
flowchart LR
  A[collect] --> B[anonymize]
  B --> C[prefilter]
  C --> D[LLM filter]
  D --> E[extract]
  E --> F[embed]
  F --> G[cluster]
  G --> H[dedupe vs history]
  H --> I[enrich]
  I --> J[score with evidence]
  J --> K[report]
  K --> L{owner decision}
  L -->|do| M[BRIEF.md]
  M --> N[Claude Code]
  N --> O[deploy service]
  O --> P[farm metrics]
  P --> Q[Prometheus]
  Q --> R[experiment journal]
  R --> S{keep or kill}
  S -->|keep| T[continue]
  S -->|kill| U[blacklist]
  U --> H
  R --> V[recalibrate weights]
  V --> J
```

Ключевой принцип: **замкнутый контур**. Каждая идея проходит путь до метрик и обратно; убитые идеи не предлагаются повторно, а исходы тестов меняют веса скоринга.

```mermaid
sequenceDiagram
  participant U as Owner
  participant S as Farm service
  participant P as Prometheus
  participant M as PainMiner
  U->>S: visit start result_shown paywall_view pay_click paid
  S->>P: farm_funnel_events_total and farm_revenue_rub_total
  M->>P: PromQL query daily
  M->>M: compare with farm.yaml thresholds
  M->>U: Monday report with keep kill recommendation
  U->>M: decision
  M->>M: journal blacklist recalibration
```

## 5. Скоринг: добавляем экономику

Стартовые веса после добавления фактора «экономика» (сумма 1.00):

| Фактор | Вес | Как считается | Обязательные доказательства |
|--------|-----|---------------|------------------------------|
| Повторяемость | 0.15 | Уникальные авторы × источники × свежесть | `document_id` участников кластера |
| Деньги | 0.25 | Медиана фриланс-цен, price mentions, потери, B2B, платные конкуренты | Заказы с ценой, цитаты о потерях |
| Спрос | 0.15 | Wordstat по лучшим формулировкам | `query`, `monthly_volume`, источник |
| Конкуренция инверсия | 0.10 | Число и качество платных конкурентов | `competitor` с URL и ценой |
| Собираемость | 0.15 | MVP ≤ 2 дня, одно действие, без лицензий и закрытых данных | Список интеграций и ограничений |
| Близость к нише | 0.05 | Пересечение с ядром | Сегмент и ключевые слова |
| **Экономика** | **0.15** | Ожидаемая выручка, маржа, CAC, окупаемость | Цена, спрос, допущения |

Правила:
- Каждая подоценка 0–5. Нет доказательств — 0, а не «среднее».
- `economics` считается из наблюдаемых данных, а не из фантазии LLM:
  - цена: медиана фриланс-заказов кластера, затем цена конкурента, затем `default_price_rub` из конфига;
  - спрос: Wordstat; нет данных — 0;
  - ожидаемая выручка: `спрос × CTR × конверсия в оплату × цена`; CTR и конверсия — явные допущения из конфига, показываются в отчёте;
  - затраты: инфраструктура + LLM + эквайринг + поддержка;
  - CAC-потолок: `цена × маржа × целевая окупаемость`;
  - если ожидаемая выручка ниже порога или CAC-потолок отрицательный — низкий балл.
- В отчёте у каждой идеи блок «Почему это может быть рентабельно»: цена, спрос, конкуренты, ожидаемая выручка, допущения, что нужно проверить в тесте.
- Стопперы: лицензии, регулируемая деятельность, чувствительные ПДн, обход защит, серая тематика. Идея попадает только в отдельный список с причиной.
- Уверенность: `low` при < 3 независимых авторах или отсутствии данных о спросе; `medium` при 3–9 авторах и частичных данных; `high` при ≥ 10 авторах, ≥ 2 источниках и данных Wordstat.

## 6. Farm-контракт и журнал экспериментов

**Контракт сервиса фермы** (фиксируется в `docs/farm-contract.md` и в шаблоне для Claude Code):
- `GET /health` → `{"status":"ok","service":"<slug>","version":"<semver>"}`.
- Метрики Prometheus:
  - `farm_funnel_events_total{service,stage}` для `visit`, `start`, `result_shown`, `paywall_view`, `pay_click`, `paid`;
  - `farm_revenue_rub_total{service}`;
  - `farm_errors_total{service,kind}`;
  - `farm_request_duration_seconds{service,route}`;
  - `farm_health{service}` = 1/0.
- События отправляются в одном месте (middleware/хелпер), чтобы не терять этапы воронки.
- Выручка — только фактически оплаченные заказы, без «ожидаемой».

**`config/farm.yaml`:**
- `business_dir`, `prometheus_url`, `window_days`, `max_active_experiments`, `weekly_launch_capacity`;
- список сервисов с порогами: `min_visits`, `min_starts`, `min_results_shown`, `min_paywall_views`, `min_pay_clicks`, `min_paid`, `min_revenue_rub`, `max_cac_rub`, `min_conversion_visit_to_paid`;
- правила `keep_if` / `kill_if` / `watch_if`;
- кольца ниши и триггеры перехода.

**Журнал экспериментов:**
- ежедневно тянет метрики каждого `running`-эксперимента из Prometheus;
- пишет снимок в `experiment_metrics`;
- сравнивает с порогами и ставит рекомендацию `keep | kill | watch | insufficient_data`;
- в понедельничном отчёте — блок «Идущие тесты» с таблицей и кнопками «Оставить / Убить / Продлить»;
- убитые идеи попадают в blacklist и больше не предлагаются;
- после 10+ завершённых тестов — перекалибровка весов логистической регрессией по факторам скоринга; до этого только логирование;
- раз в месяц — ретро «скор при отборе vs исход» и проверка триггеров перехода на следующее кольцо.

**Генератор BRIEF:**
- по кнопке «Делаем» создаёт `~/Business/<slug>/BRIEF.md` в формате [`BRIEF.md`](BRIEF.md:1);
- рядом кладёт `CONTRACT.md`, `farm_contract.py`, `.env.example`, `docker-compose.yml`;
- BRIEF содержит: проблему и сегмент, одно ключевое действие, сценарий лендинга, данные и интеграции, события аналитики, тексты, ключи Директа, критерии keep/kill, юридические флаги, приёмочные тесты;
- существующую папку не перезаписывает без `--force`;
- создаёт запись эксперимента со статусом `planned`.

## 7. Этапы и критерии готовности

### Шаг A — M2 до рабочего состояния
- `pytest` и `ruff` зелёные; исправлены падения и окружение (Natasha/fastembed, тестовая БД).
- Есть `.gitignore`, `.env` не в коммите, первый коммит M1+M2.
- Worker пересобран, миграции применены, `/metrics` и `/health` отвечают.
- Telegram-сбор ограничен по времени и объёму; один канал собран end-to-end.
- Первый реальный прогон filter/extract с ledger, cache и корректным backlog.
- Dry-run учитывает все этапы; узкое место названо явно (объём данных, а не только бюджет).
- Golden set размечен; precision/recall/noise_cut посчитаны; префильтр откалиброван.

### M3 — кластеры болей
- Эмбеддинги локально на CPU, pgvector, батчи и кэш.
- HDBSCAN, статистика кластера, центроид, representative docs.
- LLM даёт название и формулировку; схема валидируется.
- Дедупликация с историей и экспериментами; убитые идеи не повторяются без новых сильных сигналов.
- Отдельные кластеры фриланс-заказов: `N заказчиков × медианная цена`.
- Стабильные `pain_id`; тесты на синтетике и дедуп.

### M4 — обогащение и скоринг
- Wordstat: провайдеры `yandex_cloud`, `csv`, `none`; нет данных = 0.
- Конкуренты: Yandex Cloud Search, CSV или `none`; цена, слабость, URL.
- Денежные сигналы: медианы фриланс-цен, price mentions, потери, B2B.
- 7 факторов 0–5 с `evidence_id`; стопперы; `economics`; цена и unit-экономика.
- Автотест: каждая подоценка ссылается на существующие доказательства, цитата есть в тексте; иначе 0.
- Калибровка весов после 10+ тестов.

### M5 — отчёт и Telegram
- Markdown-отчёт: топ-5 двумя блоками, «почти прошли», стопперы, здоровье пайплайна, идущие тесты.
- Telegram: сообщение с кнопками «Делаем / Нет / Позже», причина, идемпотентность, dry-run без токена.
- Планировщик: понедельник 09:00 МСК; повтор при сбое.
- Решения пишутся в БД и используются в обратной связи.

### M6 — встраивание в бизнес-модель
- `config/farm.yaml` с порогами и ёмкостью портфеля.
- Контракт сервиса и шаблон для Claude Code; PainMiner сам отдаёт `/health`.
- BRIEF генерируется в `~/Business/<slug>/` и открывается Claude Code.
- Журнал экспериментов ежедневно тянет Prometheus и даёт рекомендации keep/kill.
- Кольца ниши, месячное ретро, перекалибровка весов.
- Docker volumes для `~/Business`, `reports/`, `models_cache/`; сервис `bot`.
- E2E-тест: фикстуры → кластеры → скор → отчёт → BRIEF → эксперимент → метрики → рекомендация.

### Финальная приёмка
- `pytest` и `ruff` зелёные.
- Dry-run ≤ 500 ₽/нед или явные рекомендации по урезанию.
- Golden set precision ≥ 0.85 или зафиксированный план улучшения.
- В отчёте нет идей без доказательств; «нет данных» честно отображается.
- BRIEF генерируется, контракт сервиса соблюдён.
- Журнал экспериментов даёт рекомендации, убитые идеи не повторяются.

## 8. Открытые вопросы к владельцу

1. **Доступы.** Что уже есть: Yandex Cloud/Wordstat, Yandex Search API, Telegram bot token/chat id, URL `wb-prometheus`? Если чего-то нет — делаем провайдер `none`/CSV и не блокируемся.
2. **Экономика.** Утверждаем фактор «экономика» с весом 0.15 и консервативными допущениями (CTR 3%, конверсия в оплату 2%, целевая окупаемость 30 дней) или задаём свои?
3. **Golden set.** Разметка через существующий CLI [`golden label`](src/painminer/cli.py:181) или нужна простая веб-страница?
4. **Ёмкость портфеля.** Сколько активных тестов одновременно и сколько идей запускать в неделю? Предлагаю 2 активных и 1 запуск в неделю.
5. **Оплата.** Для новых сервисов на старте — fake door, Telegram Stars, YooKassa или Robokassa? Это влияет на BRIEF и критерии keep/kill.

## 9. Что не делаем без отдельного решения

- Не обходим защиты и не логинимся пользовательскими аккаунтами.
- Не выдумываем спрос и конкурентов: нет данных — 0 и явная пометка.
- Не расширяем источники за пределы согласованных и не снимаем юридические риски Telegram/Habr.
- Не запускаем платные API без подтверждения бюджета.
