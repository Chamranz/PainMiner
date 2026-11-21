# Changelog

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
