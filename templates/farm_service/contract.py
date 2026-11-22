"""Farm service contract. Copy this file into the service and call the helpers."""

from __future__ import annotations

from typing import Any

from prometheus_client import Counter, Gauge, Histogram

FUNNEL_STAGES = ("visit", "start", "result_shown", "paywall_view", "pay_click", "paid")

FUNNEL = Counter("farm_funnel_events_total", "Funnel events", ["service", "stage"])
REVENUE = Counter("farm_revenue_rub_total", "Paid revenue in RUB", ["service"])
ERRORS = Counter("farm_errors_total", "Service errors", ["service", "kind"])
LATENCY = Histogram("farm_request_duration_seconds", "Request latency", ["service", "route"])
HEALTH = Gauge("farm_health", "1 when healthy", ["service"])


def record_event(service: str, stage: str) -> None:
    if stage not in FUNNEL_STAGES:
        raise ValueError(f"unknown funnel stage: {stage}")
    FUNNEL.labels(service, stage).inc()


def record_revenue(service: str, amount_rub: float) -> None:
    if amount_rub > 0:
        REVENUE.labels(service).inc(float(amount_rub))


def record_error(service: str, kind: str) -> None:
    ERRORS.labels(service, kind).inc()


def health_payload(service: str, version: str = "0.1.0") -> dict[str, Any]:
    return {"status": "ok", "service": service, "version": version}
