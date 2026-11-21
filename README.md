# Pain Miner

Собирает публичные сигналы рунета, находит повторяющиеся боли, за решение которых платят, и готовит отчёт и ТЗ. Требования описаны в [BRIEF.md](BRIEF.md), справка по источникам — в [sources/README.md](sources/README.md).

Статус: **M1** (каркас, коллекторы, анонимизация). LLM-этапы начинаются с M2.

## Быстрый старт

```bash
cp .env.example .env            # заполнить AUTHOR_HASH_SALT и POSTGRES_PASSWORD
uv sync
docker compose up -d postgres   # Postgres 16 + pgvector на 127.0.0.1:55433
uv run painminer db-upgrade
uv run painminer collect        # один инкрементальный прогон всех включённых источников
uv run painminer collect -s fl_ru
uv run pytest                   # юнит-тесты + интеграционные тесты на БД painminer_test
```

Боевой режим: `docker compose up -d`. Сервис `worker` применяет миграции и по расписанию запускает сбор (ежедневно в 04:00 МСК) и очистку текстов с истёкшим TTL (03:30). Метрики Prometheus доступны на `127.0.0.1:9108/metrics`.

## Команды

| Команда | Что делает |
| --- | --- |
| `painminer collect [-s SRC]` | сбор, анонимизация, запись в БД (повторный запуск не создаёт дублей) |
| `painminer db-upgrade` | миграции Alembic |
| `painminer purge` | обнуляет полные тексты старше `storage.text_ttl_days` (180) |
| `painminer worker` | планировщик + `/metrics` |
| `painminer tg-discover SEED...` | подбор Telegram-каналов в CSV (**не запускать, пока нет решения по ToS Telegram**) |

## Источники (M1)

| slug | статус | как |
| --- | --- | --- |
| `fl_ru` | включён | sitemap проектов + JSON-LD страниц |
| `kwork` | включён | sitemap заявок + `stateData` страниц |
| `habr_qna` | **выключен** до решения владельца (соглашение запрещает копирование) | теги → `/q/<id>` |
| `telegram_web` | **выключен** до решения владельца (ToS запрещает scraping и ML) | `t.me/s/` + виджет комментариев |
| `csv_import` | включён | `imports/<origin>/*.csv`, формат в [imports/README.md](imports/README.md) |

## Приватность

- Анонимизация выполняется до записи в БД. Регулярками удаляются телефоны, email, `@ники`, ссылки на профили, ИНН и номера карт. Имена людей удаляет NER (Natasha), бренды из `anonymize.keep_terms` не маскируются. У прочих ссылок остаётся только домен.
- Автор хранится только как `HMAC-SHA256(source:handle, AUTHOR_HASH_SALT)`. В таблице `documents` нет колонок для имён и ников, это проверяет тест.
- Полный текст хранится 180 дней, затем обнуляется. Цитаты-доказательства (с M4) хранятся бессрочно.
- Фикстуры тестов собраны из реальных страниц, но все идентификаторы в них заменены на `test_*` ([scripts/make_fixtures.py](scripts/make_fixtures.py)).

## LLM (с M2)

AITunnel, `qwen3.6-35b-a3b`, бюджет **500 ₽ в неделю**. Доли: filter 20%, extract 45%, synthesize+score 20%, spec+отчёт 10%, резерв 5%. Цены в конфиге (`price_in_rub_per_1m` / `price_out_rub_per_1m`) пока **заглушка: 40 ₽ / 200 ₽ за 1М токенов**. Точные значения нужно взять из личного кабинета AITunnel.

## Порты

Порт 5433 на машине разработки занят другим Postgres (`wb-greenlight`), поэтому Pain Miner публикует свой Postgres на **55433**. Порт меняется через `POSTGRES_PUBLISH_PORT` и `POSTGRES_PORT`.
