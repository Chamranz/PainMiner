from prometheus_client import Counter, Gauge, Histogram

ITEMS_COLLECTED = Counter("painminer_items_collected_total", "Items returned by collectors", ["source"])
ITEMS_INSERTED = Counter("painminer_items_inserted_total", "New documents stored (after dedupe)", ["source"])
COLLECTOR_ERRORS = Counter("painminer_collector_errors_total", "Collector failures", ["source", "kind"])
COLLECTOR_UP = Gauge("painminer_collector_up", "1 = ok, 0 = degraded", ["source"])
COLLECT_DURATION = Histogram("painminer_collect_duration_seconds", "Collector wall time", ["source"],
                             buckets=(10, 30, 60, 180, 600, 1800, 3600, 7200))
HTTP_REQUESTS = Counter("painminer_http_requests_total", "HTTP requests made by collectors", ["source"])

LLM_COST = Counter("llm_cost_rub_total", "LLM spend in RUB", ["task"])
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens", ["task", "kind"])
LLM_REQUESTS = Counter("llm_requests_total", "LLM requests by outcome", ["task", "status"])
LLM_LATENCY = Histogram("llm_latency_seconds", "LLM request latency", ["task"],
                        buckets=(0.5, 1, 2, 5, 10, 20, 40, 80, 160))
LLM_BUDGET_REMAINING = Gauge("llm_budget_remaining_rub", "Remaining weekly budget per group", ["group"])
PREFILTER_LABELS = Counter("painminer_prefilter_total", "Prefilter verdicts", ["label"])
FILTER_LABELS = Counter("painminer_llm_filter_total", "LLM filter verdicts", ["label"])
SIGNALS_EXTRACTED = Counter("painminer_signals_extracted_total", "Pain signals extracted", ["quota"])
SERVICE_UP = Gauge("painminer_service_up", "1 when the worker HTTP endpoint is serving", ["service"])
CLUSTERS_CREATED = Counter("painminer_clusters_created_total", "Pain clusters created", ["kind", "status"])
CARDS_SCORED = Counter("painminer_cards_scored_total", "Pain cards scored", ["quota"])
REPORTS_SENT = Counter("painminer_reports_sent_total", "Weekly reports sent", ["channel", "status"])
FARM_JOURNAL_RUNS = Counter("painminer_farm_journal_runs_total", "Experiment journal runs", ["status"])
