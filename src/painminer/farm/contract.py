"""Farm service contract: `/health`, funnel events, revenue and error metrics.

Every farm service must expose these names and labels. wb-prometheus scrapes `/metrics`,
PainMiner queries it through PromQL and compares the numbers with `config/farm.yaml`.
"""

from __future__ import annotations

from typing import Any

FUNNEL_STAGES = ("visit", "start", "result_shown", "paywall_view", "pay_click", "paid")
FUNNEL_METRIC = "farm_funnel_events_total"
REVENUE_METRIC = "farm_revenue_rub_total"
ERRORS_METRIC = "farm_errors_total"
HEALTH_METRIC = "farm_health"
LATENCY_METRIC = "farm_request_duration_seconds"


def health_payload(service: str, version: str = "0.1.0") -> dict[str, Any]:
    return {"status": "ok", "service": service, "version": version}


def promql_funnel(service: str, stage: str, window_days: int) -> str:
    return f'sum(increase({FUNNEL_METRIC}{{service="{service}",stage="{stage}"}}[{window_days}d]))'


def promql_revenue(service: str, window_days: int) -> str:
    return f'sum(increase({REVENUE_METRIC}{{service="{service}"}}[{window_days}d]))'


def promql_errors(service: str, window_days: int) -> str:
    return f'sum(increase({ERRORS_METRIC}{{service="{service}"}}[{window_days}d]))'


def promql_health(service: str) -> str:
    return f'max({HEALTH_METRIC}{{service="{service}"}})'


CONTRACT_MD = """# Контракт сервиса фермы

Каждый сервис обязан:

1. Отдавать `GET /health` → `{"status":"ok","service":"<slug>","version":"<semver>"}`.
2. Отдавать `GET /metrics` в формате Prometheus.
3. Считать воронку в одном месте, чтобы не терять этапы:
   `visit → start → result_shown → paywall_view → pay_click → paid`.
4. Считать выручку только по фактически оплаченным заказам.

Метрики:

| Метрика | Тип | Метки |
| --- | --- | --- |
| `farm_funnel_events_total` | counter | `service`, `stage` |
| `farm_revenue_rub_total` | counter | `service` |
| `farm_errors_total` | counter | `service`, `kind` |
| `farm_request_duration_seconds` | histogram | `service`, `route` |
| `farm_health` | gauge | `service` |

Пример кода лежит рядом в `farm_contract.py`. Скопируйте его в сервис и вызывайте
`record_event(service, stage)` на каждом шаге воронки и `record_revenue(service, amount)`
после успешной оплаты.
"""
