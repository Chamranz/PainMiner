"""External enrichment with honest fallbacks (M4).

Providers are pluggable: `none` (no data), `csv` (manual import) and `yandex_cloud`
(official API, enabled only when credentials are present). Missing data is never replaced
with invented numbers: the caller receives `None` and the scorer gives 0.
"""

from painminer.enrich.competitors import Competitor, enrich_competitors
from painminer.enrich.money import MoneySignals, collect_money_signals
from painminer.enrich.wordstat import WordstatResult, enrich_wordstat

__all__ = ["Competitor", "MoneySignals", "WordstatResult", "collect_money_signals",
           "enrich_competitors", "enrich_wordstat"]
