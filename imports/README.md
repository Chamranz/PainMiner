# Ручной импорт

Кладите файлы в `imports/<origin>/*.csv` (UTF-8, первая строка — заголовок). `origin` — короткое имя источника, например `wordstat` или `telegram_manual`.

Обязательные колонки: `external_id, url, published_at, text`. Дата в ISO 8601, например `2026-11-04T10:00:00+03:00`.
Необязательные колонки: `kind` (post | comment | question | freelance_order | review | vacancy), `title`, `author_ref`, `quota` (core | explore).

`author_ref` превращается в HMAC и не сохраняется. Текст проходит ту же анонимизацию, что и при автосборе.
Каждый файл импортируется один раз (по sha256). Повторный импорт не создаёт дублей.

## Enrichment: спрос и конкуренты

Провайдеры `wordstat` и `competitors` читают **все** `*.csv` из своих каталогов:

- `imports/wordstat/*.csv` — колонки `query,monthly_volume` (частотность Wordstat в месяц).
- `imports/competitors/*.csv` — колонки `query,name,url,price_rub,weakness`.

Запросы берутся из `search_queries` карточек. Строки сопоставляются не только дословно:
короткая фраза (`wildberries задержка выплат`) покрывает длинный вопрос карточки
(`wildberries задержка выплат что делать`) — с учётом простой морфологии.

### Автоматически (рекомендуется)

```bash
uv run painminer enrich-auto --dry-run   # сколько запросов без данных
uv run painminer enrich-auto             # оценки LLM -> imports/*/auto.csv
uv run painminer score && uv run painminer report
```

- `enrich-auto` пишет `imports/wordstat/auto.csv` и `imports/competitors/auto.csv`
  с колонкой `source=llm_estimate` и `confidence`.
- Это **оценки, а не Wordstat**. В скоринге они помечаются в `factor_notes` и умножаются
  на `scoring.estimate_discount` (по умолчанию 0.6). `demand`/`economics` считаются по
  оценке, но `confidence: high` требует реального замера.
- Ручные строки в `queries.csv` не перезаписываются: при совпадении побеждает большее
  значение, при равенстве — измеренное.
- `enrich-auto --refresh` переоценивает уже заполненные запросы.
- Кэш обогащения сбрасывается автоматически; сигнатура CSV входит в ключ кэша,
  поэтому правка файлов подхватывается без `enrich-clear`.

### Калибровка оценок (разово)

Чтобы понять, насколько LLM завышает или занижает спрос, нужен маленький эталон —
5–10 реальных значений Wordstat по коротким head-фразам:

```bash
uv run painminer enrich-calibrate --init   # создаёт imports/wordstat/ground_truth.csv
# впишите реальные monthly_volume из Wordstat (регион «Россия», широкое соответствие)
uv run painminer enrich-calibrate          # MAE/MAPE, перекос, рекомендуемый estimate_discount
```

- `ground_truth.csv` — колонки `query,monthly_volume,region,match,checked_at,source`.
  Пустые `monthly_volume` игнорируются, поэтому шаблон можно заполнять постепенно.
- Отчёт: `plans/enrich_calibration.md` (таблица пар + рекомендация).
- Команда **не правит YAML**: впишите `scoring.estimate_discount` вручную и перескорите.
- Рекомендация никогда не повышает discount выше 1.0: оценки не должны усиливать сигнал.
- `ground_truth.csv` читается и провайдером как измеренные данные (`source=wordstat_manual`),
  поэтому после заполнения оценки по этим фразам автоматически уступают реальным цифрам.

### Вручную (если есть выгрузка Wordstat)

```bash
uv run painminer enrich-template     # imports/wordstat/queries.csv + imports/competitors/queries.csv
uv run painminer enrich-status       # покрытие, порог спроса, измеренные/оценочные строки
uv run painminer enrich-clear        # сбросить кэш после правки CSV (обычно не нужно)
uv run painminer score && uv run painminer report
```

Без данных факторы `demand`, `competition` и `economics` равны 0 — значения не выдумываются.
Можно положить готовую выгрузку Wordstat отдельным файлом, шаблон для этого не обязателен.
