# Ручной импорт

Кладите файлы в `imports/<origin>/*.csv` (UTF-8, первая строка — заголовок). `origin` — короткое имя источника, например `wordstat` или `telegram_manual`.

Обязательные колонки: `external_id, url, published_at, text`. Дата в ISO 8601, например `2026-11-04T10:00:00+03:00`.
Необязательные колонки: `kind` (post | comment | question | freelance_order | review | vacancy), `title`, `author_ref`, `quota` (core | explore).

`author_ref` превращается в HMAC и не сохраняется. Текст проходит ту же анонимизацию, что и при автосборе.
Каждый файл импортируется один раз (по sha256). Повторный импорт не создаёт дублей.
