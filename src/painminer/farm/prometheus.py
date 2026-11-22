"""Minimal Prometheus query client. `None` means "no data", `0` means a real zero."""

from __future__ import annotations

from typing import Any

import httpx
import structlog

from painminer.farm.contract import (
    FUNNEL_STAGES,
    promql_errors,
    promql_funnel,
    promql_health,
    promql_revenue,
)

log = structlog.get_logger(__name__)


class PrometheusClient:
    def __init__(self, url: str, *, timeout: float = 15, http: httpx.Client | None = None):
        self.url = (url or "").rstrip("/")
        self._http = http or httpx.Client(timeout=timeout)
        self._own = http is None

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def query(self, promql: str) -> list[dict[str, Any]] | None:
        if not self.configured:
            return None
        try:
            resp = self._http.get(f"{self.url}/api/v1/query", params={"query": promql})
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:  # noqa: BLE001 - metrics failure must not break the report
            log.warning("prometheus.query_failed", error=type(e).__name__)
            return None
        if not isinstance(data, dict) or data.get("status") != "success":
            return None
        return list((data.get("data") or {}).get("result") or [])

    def scalar(self, promql: str) -> float | None:
        result = self.query(promql)
        if result is None:
            return None
        total = 0.0
        for series in result:
            value = (series.get("value") or [None, None])[1]
            try:
                total += float(value)
            except (TypeError, ValueError):
                continue
        return total

    def close(self) -> None:
        if self._own:
            self._http.close()


def collect_service_metrics(client: PrometheusClient, service: str, window_days: int) -> dict[str, Any]:
    if not client.configured:
        return {"error": "prometheus not configured", "source": "none"}
    metrics: dict[str, Any] = {"source": "prometheus", "window_days": window_days}
    for stage in FUNNEL_STAGES:
        value = client.scalar(promql_funnel(service, stage, window_days))
        if value is None:
            return {"error": "prometheus query failed", "source": "prometheus"}
        metrics[{"visit": "visits", "start": "starts", "result_shown": "results_shown",
                 "paywall_view": "paywall_views", "pay_click": "pay_clicks", "paid": "paid"}[stage]] = value
    revenue = client.scalar(promql_revenue(service, window_days))
    errors = client.scalar(promql_errors(service, window_days))
    health = client.scalar(promql_health(service))
    if revenue is None or errors is None:
        return {"error": "prometheus query failed", "source": "prometheus"}
    metrics["revenue_rub"] = revenue
    metrics["errors"] = errors
    metrics["health"] = health
    visits = metrics.get("visits") or 0
    paid = metrics.get("paid") or 0
    metrics["conversion_visit_to_paid"] = round(paid / visits, 4) if visits else None
    metrics["cac_rub"] = round(revenue / paid, 2) if paid else None
    return metrics
