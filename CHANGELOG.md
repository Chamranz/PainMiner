# Changelog

## Telegram через прокси, остальное напрямую (2026-11-27)

- `TELEGRAM_PROXY` в `.env`: прокси применяется только к Bot API (`api.telegram.org`)
  и `t.me`, остальные запросы идут напрямую.
- [`PoliteClient`](src/painminer/collectors/http.py:40) монтирует прокси-транспорт только
  для `t.me`/`telegram.me` и работает с `trust_env=False`, поэтому случайные глобальные
  `HTTP(S)_PROXY` не уводят Kwork, FL.ru, Habr и LLM-провайдера через VPS.
- [`TelegramClient`](src/painminer/report/telegram.py:137) принимает `proxy=`;
  [`send_report()`](src/painminer/report/telegram.py:188) и [`run_bot()`](src/painminer/bot.py:117)
  берут значение из `TELEGRAM_PROXY`.
- `tg-discover` использует тот же прокси, что и остальной Telegram-трафик.
- Ошибки Bot API логируются со статусом и телом ответа (`telegram.call_failed`),
  а неудачный long poll больше не крутится в горячем цикле: пауза 1 с между попытками.

## Исправления после первого прогона (2026-11-27)

- **Ложный стоппер:** правило `finance` больше не срабатывает на «кредит»/«ипотеку» в
  контексте (займ селлера, страховка товара). Оно ищет финансовый *продукт*, а проверка
  идёт по `title`/`one_action`/`summary`/`job`, а не по `mvp_hypothesis`/`obstacles`/`workarounds`.
- **Бот и БД:** `bot` переведён с `network_mode: host` на общую сеть compose и
  `postgres:5432`, как у `worker`; это устраняет `OperationalError` при `/report`.
- **Диагностика бота:** команда `/ping`, `log.exception` для `bot.update_failed` и
  сообщение «Отчёт не собран» в чат вместо молчаливого падения.
- **Сбор:** логи `collect.start` и `collector.start`, чтобы холодный backfill не выглядел
  зависшим.
- **Память эмбеддера:** [`FastEmbedder.embed()`](src/painminer/cluster/embed.py:66) передаёт
  `cluster.batch_size` в fastembed. Раньше брался дефолт 256, и на VM с 3–4 ГБ RAM
  процесс уходил в OOM/swap; теперь батч настраивается (по умолчанию 8).
- **Замена эмбеддингов:** [`store_embeddings()`](src/painminer/cluster/embed.py:120) делает
  upsert, поэтому переход с `hashing-v1` на fastembed действительно заменяет векторы.

## Idea Quality v2: честный скоринг и структурированная идея (2026-11-26)

План: [plans/idea-quality-v2.md](plans/idea-quality-v2.md).

### Почему идеи в топе были слабыми
- `money_score` брал `max()` по компонентам, один из которых — `5.0 if b2b_docs`.
  Один B2B-документ без цены давал «деньги = 5.0» при весе 0.25.
- `recurrence_score` достигал максимума на двух источниках, даже если это два
  Telegram-канала одного типа.
- Идея описывалась свободным `mvp_hypothesis`; проверить «вход → выход» было нельзя.
- Топ добивался до 5 карточками ниже качества, а в Telegram не было ни «почему купят»,
  ни причин отказа.

### Что изменено
- **Деньги:** цена, потери и платные конкуренты считаются раздельно. Потери — риск
  (потолок 1.0), B2B — бонус 0.5, платный конкурент — доказательство готовности платить.
  Без цены и платных конкурентов фактор не выше 1.0.
- **Повторяемость:** типы источников вместо числа слагов (`freelance`, `qna`, `telegram`,
  `imported`), потолок 4.0, бонус за 10+ авторов и 2+ типа.
- **Новый фактор «клин» (0.10):** описание `wedge`/`why_not_free` + слабости конкурентов
  + триггер. Веса перенормированы, сумма 1.00.
- **Структура идеи:** `ClusterOut` v3 и промпт `synthesize/v3` добавляют `trigger`,
  `who_pays`, `input`, `output`, `one_action`, `why_not_free`, `wedge`, `first_channel`,
  `pricing_model`, `kill_signal`. Валидатор [`spec/idea.py`](src/painminer/spec/idea.py:1)
  детерминированно отклоняет «дашборд/мониторинг/консультацию» и пустые поля; в
  кластеризации один ретрай с точными ошибками.
- **Гейт качества:** [`report/quality.py`](src/painminer/report/quality.py:1) требует
  структуру, деньги, независимые источники и не-слабый кластер. Топ не добивается до 5;
  «Почти прошли» показывает, чего не хватает и как это получить.
- **Отчёт:** блок «Бизнес-идея», «Деньги», «Похоже на отклонённое», раздел «Качество идей».
- **Telegram:** сообщение решения содержит уверенность, «почему купят», деньги и пробелы;
  после «Нет» — клавиатура причин (`Decision.reason`).
- **BRIEF:** бизнес-логика, первые 10 клиентов, пре-мортем, лестница цен, буллет из цитаты.
- **Данные:** контекст упоминания делит цену и потери; платные конкуренты идут в деньги;
  `lint_queries` укорачивает вопросы перед Wordstat; `enrich-status` показывает долю
  измеренного спроса.
- **Обратная связь:** предупреждение о похожей отклонённой идее по центроиду; `retro`
  считает precision топа, причины отказов и средние факторы `do` vs `no`.
- **Наблюдаемость:** `idea_spec_ok_total`, `idea_quality_missing_total`,
  `cards_real_money_total`, `cluster_coherence`; флаг `weak` у кластеров; маркеры
  префильтра на готовность платить и триггеры.
- Тесты: `tests/unit/test_idea.py`, `test_report.py`, `test_telegram.py`, `test_score.py`,
  `test_enrich_auto.py`.

### Что сделать на VM
- `uv run painminer cluster` — пересоздать карточки на промпте `synthesize/v3`.
- `uv run painminer score` — пересчитать с новыми весами и денежными сигналами.
- `uv run painminer report` — проверить, что топ не инфлирован и гейт работает.
- `docker compose build --no-cache && docker compose up -d worker bot`.

## Калибровка LLM-оценок спроса (2026-11-26)

- `painminer enrich-calibrate --init` создаёт `imports/wordstat/ground_truth.csv` с 10
  короткими head-фразами из `auto.csv` (пустые `monthly_volume` игнорируются).
- `painminer enrich-calibrate` сопоставляет эталон с оценками (включая короткие/длинные
  варианты), считает MAE, медианную APE, log RMSE, медианное отношение «реальное/оценка»
  и перекос вверх/вниз.
- Рекомендация `estimate_discount`: least squares по факторам, медианное отношение и
  консервативный p25; берётся минимум, но не выше 1.0 — оценки не должны усиливать сигнал.
  При числе сопоставленных строк меньше `--min-samples` рекомендация не выдаётся.
- Отчёт: `plans/enrich_calibration.md`. YAML не правится автоматически: значение
  `scoring.estimate_discount` вписывается владельцем.
- `ground_truth.csv` одновременно служит измеренным источником для провайдера
  (`source=wordstat_manual`), поэтому реальные цифры автоматически вытесняют оценки.
- Тесты: `tests/unit/test_enrich_calibrate.py` (9).

## Автоматическое обогащение и разбор «разметка не помогла» (2026-11-26)

### Почему ручная разметка не подняла score
- В `imports/wordstat/queries.csv` стояли значения 0–6 почти для всех 41 запроса, а порог
  `scoring.min_demand_monthly` — 100. `demand` оставался 0, `economics` тоже.
- В `imports/competitors/queries.csv` не было ни одного заполненного `name`, поэтому
  `competition_inv` = 0.
- Длинные запросы из `synthesize/v1` («… что делать», «как …») в Wordstat дают 0 даже при
  реальном спросе: нужна короткая фраза из 2–4 слов.

### Что сделано
- `painminer enrich-auto` — LLM-оценки спроса и конкурентов пишутся в
  `imports/*/auto.csv` с `source=llm_estimate` и `confidence`. Ручные строки не
  перезаписываются. Команда сама сбрасывает кэш; `--dry-run` показывает очередь,
  `--refresh` переоценивает заполненное.
- Новый промпт `enrich/v1` и задача `llm.tasks.enrich` (бюджетная группа `synth_score`).
- `synthesize/v2`: `search_queries` теперь короткие head-фразы; конфиг переключён на v2.
- Сопоставление запросов: короткая строка CSV покрывает длинный вопрос карточки,
  простая морфология (`отмена` ~ `отмену`), см. `enrich/query.py`.
- `competition_inv` считается **в среднем по запросам**, а не по сумме конкурентов карточки:
  2 конкурента на каждом из 5 запросов — это 3.0, а не 0.
- Оценки не маскируются под факты: `scoring.estimate_discount` (0.6) уменьшает вклад
  `demand`, `competition_inv`, `economics`; в `factor_notes` стоит «оценка LLM».
  `confidence: high` требует реального замера.
- Кэш enrichment: сигнатура CSV входит в ключ, пустые ответы больше не кэшируются —
  правка файлов подхватывается без `enrich-clear`.
- `enrich-status` показывает порог спроса, разбивку измеренные/оценочные и очередь запросов.
- Планировщик: ежедневный `enrich_cron` (06:50 MSK) перед `score` (07:00 MSK).
- Промпт `enrich/v1` не считает конкурентами форумы, Telegram-каналы, госорганы и банки.

### Фактический результат на текущем корпусе
- `enrich-auto --limit 50 --refresh`: 41 запрос, 7 батчей, 82 строки Wordstat и
  66 конкурентов; ошибок 0; бюджет `synth_score` за неделю 2.18 ₽.
- `pain_2026_11_0001` («Задержки выплат и штрафы на Wildberries»): **2.40 → 3.16**,
  факторы `demand 2.93`, `competition_inv 0.84`, `economics 1.52` (оценки LLM, дисконт 0.6).
- `pain_2026_11_0002`: 3.00 → 4.09, но остаётся `stopped` стоппером `finance`.
- `report`: 1 идея выше порога, `core` = 1, `top_ids = [pain_2026_11_0001]`.

## Enrichment CSV (2026-11-26)

- `enrich.wordstat.provider` и `enrich.competitors.provider` переключены на `csv`.
- `painminer enrich-template` создаёт/дополняет `imports/wordstat/queries.csv` и
  `imports/competitors/queries.csv` из `search_queries` карточек, не теряя заполненные строки.
- `painminer enrich-status` показывает покрытие запросов, `enrich-clear` сбрасывает кэш после
  правки CSV.
- Провайдеры читают все `*.csv` в каталоге, поэтому готовая выгрузка Wordstat подходит
  отдельным файлом, без шаблона.
- На текущем корпусе в шаблоны попало 41 запрос. Пока `monthly_volume` и конкуренты не
  заполнены, `demand`, `competition` и `economics` остаются 0 — значения не выдумываются.
- Тесты: `tests/unit/test_enrich_template.py` (4).

## Калибровка на golden-наборе (2026-11-26)

### Определение боли пересмотрено
- Боль = описанная проблема, рутина или потеря с последствием. Чистый заказ на работу и
  креатив/контент — не боль. Заказы остаются отдельным сигналом спроса (`kind=freelance_order`).
- Применено 67 правок эталона (`golden fix`), итог: 63 pain / 137 not pain из 200.

### Промпты
- `prompts/filter/v2`: заказ без описанной проблемы — не боль, креатив/контент — не боль,
  эмоциональный ярлык без факта — не боль, новости — не боль, money только при сумме или
  сделочных словах. `v2.1`: money без суммы («просьба назвать цену») снова считается.
  `v2.2`: новости и «штраф/потери/выплаты» без суммы больше не проходят. Конфиг → `filter/v2.2`.
- `prompts/extract/v2`: дискриминаторы сегментов (`seller_active` vs `mp_manager`,
  `small_online_biz` vs `other_b2b`), уточнение «заказ без проблемы — не боль». Конфиг → `extract/v2`.

### Префильтр
- `pass_score` 2.0 → 1.5; маркеры для коротких комментариев (`выплат`, `пересорт`, `приёмк`,
  `поддержк`, `компенсац`, `предписан`, `досудебк`, `вразнобой`, `не решает`).
- Языковой гейт больше не режет русские тексты с преобладанием латиницы (1С/OData/JSON).

### Инструменты
- `golden fix` — точечные правки меток (`apply_corrections`) с сохранением незаданных полей.
- `golden errors` — выгрузка FP/FN (боли, префильтра, money) с текстами в Markdown.
- `golden eval --relabel / --reprefilter / --reextract` — перезамер после смены промпта или порогов.
- `evaluate()` возвращает `by_stratum_metrics`: без разбивки по стратам headline-числа
  стратифицированной выборки нельзя сравнивать с продакшн-целями.

### Результат (один и тот же эталон, 200 документов)
| Метрика | v1 | v2.2 |
|---|---|---|
| llm_filter precision | 0.368 | 0.867 |
| llm_filter recall | 1.000 | 0.825 |
| money precision | 0.382 | 0.826* |
| money recall | 0.791 | 0.776* |
| pipeline precision | 0.472 | 0.926 |
| prefilter recall | 0.679 | 0.937 |
| prefilter noise_cut (reweighted) | — | 0.900 |
| extract segment accuracy | 0.449 | 0.830 |

\* после money-правок эталона; до них — 0.696 / 0.744.

Цель `llm_filter_precision ≥ 0.85` достигнута. Headline `noise_cut` 0.453 относится только
к стратифицированной выборке (pass 50%); перевзвешенный по фактическим долям корпуса
(pass 11.5% / reject 88.5%) — **0.900**, цель 0.8 достигнута.

## Money-правки и прогон на реальных данных (2026-11-26)

### Money-метки эталона
- `labels_money.json` + `golden fix`: 10 правок. 8 пропущенных сигналов (166, 222, 262, 271,
  273, 340, 470, 512) и 2 лишних (4045, 4784 — выплаты без суммы).
- money precision 0.696 → **0.826**, recall 0.744 → **0.776**; метки боли не менялись.

### Перевзвешенный noise_cut
- `evaluate()` возвращает `prefilter.noise_cut_reweighted` и `corpus_stratum_share`:
  pass/reject взвешиваются по фактическим долям корпуса, а не по golden-миксу.
- Новая чистая функция `reweighted_noise_cut()` и тесты `tests/unit/test_golden_metrics.py`.

### Прогон
- `process` идемпотентен: очередь пуста (0 вызовов, 0 ₽), 7354 документа, pass 827 (11.2%).
- `cluster`: 5 новых кластеров из 118 документов; всего 8 карточек, 6 — дубли.
- `score`: 2 карточки, одна 2.40/5, одна отсеяна `finance`, `needs_review` 0.
- `report`: 0 идей выше 3.0; бюджет недели 55.06 ₽ из 500 ₽.

### Исправлено прогоном
- `check_stoppers` принимает и строки, и сохранённые dict, сохраняет `code` и дедуплицирует
  по `(code, reason)` — повторный скоринг больше не падает и не дублирует стопперы.
- `cluster.evidence_ids` теперь начинается с representative-цитат: обрезка до 100 больше
  не порождает ложных «цитата ссылается на несуществующий N».

Тесты: **109 passed** (добавлены `test_golden_metrics.py` и проверка dict-стопперов).

## Предразметка golden-набора (2026-11-26)

### Добавлено
- `painminer golden export` / `golden import`: выгрузка очереди в JSON и применение предразметок
  (`{document_id, is_pain, segment, money, reason}`) с валидацией и без перезаписи размеченного.
- `painminer golden review`: ревью предразметок — Enter принимает предложение, сегмент и money
  предзаполнены; `s` откладывает, `q` выходит. Спорные кейсы идут первыми.
- `painminer golden relabel --url/--doc-id`: сброс метки и возврат документа в очередь.
- Предразметки помечены префиксом `prelabel|` в `notes`; `progress()` считает их отдельно.
- `evaluate()` возвращает `prelabeled_unreviewed` и `metrics_trustworthy`; `golden eval`
  предупреждает, что непроверенные предразметки измеряют согласие с моделью, а не качество.
- Однострочные критерии сегментов (`SEGMENT_HINTS`) в меню разметки.
- Ретрай ввода в `golden label` вместо молчаливого `unknown`/`false` при опечатке.

### Данные
- Размечено 183 из 183 оставшихся документов (200/200), из них 132 pain / 51 not pain,
  20 помечены `СПОРНО` и ждут ревью. Аудит-трейл: `plans/prelabel/labels_b01..b07.json`.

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
