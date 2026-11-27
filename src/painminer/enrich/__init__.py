"""External enrichment with honest fallbacks (M4).

Providers are pluggable: `none` (no data), `csv` (manual import or auto estimates) and
`yandex_cloud` (official API, enabled only when credentials are present).

`painminer enrich-auto` asks the LLM for conservative estimates and writes them to
`imports/*/auto.csv` with `source=llm_estimate`. They are never mixed with measurements:
manual rows win, the scorer discounts estimates (`scoring.estimate_discount`) and marks
the factor notes. With no data at all the caller receives `None` and the scorer gives 0.
"""

from painminer.enrich.competitors import Competitor, enrich_competitors
from painminer.enrich.money import MoneySignals, collect_money_signals
from painminer.enrich.wordstat import WordstatResult, enrich_wordstat

__all__ = ["Competitor", "MoneySignals", "WordstatResult", "collect_money_signals",
           "enrich_competitors", "enrich_wordstat"]
