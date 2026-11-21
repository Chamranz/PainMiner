from __future__ import annotations

from painminer.collectors.base import Collector
from painminer.collectors.csv_import import CsvImportCollector
from painminer.collectors.fl_ru import FlRuCollector
from painminer.collectors.habr_qna import HabrQnaCollector
from painminer.collectors.kwork import KworkCollector
from painminer.collectors.telegram_web import TelegramWebCollector

COLLECTORS: dict[str, type[Collector]] = {
    c.slug: c for c in (FlRuCollector, KworkCollector, HabrQnaCollector, TelegramWebCollector, CsvImportCollector)
}
