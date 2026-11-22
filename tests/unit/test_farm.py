from painminer.farm.config import FarmConfig, ServiceConfig, Thresholds
from painminer.farm.contract import health_payload, promql_funnel, promql_revenue
from painminer.farm.journal import evaluate
from painminer.farm.prometheus import PrometheusClient, collect_service_metrics


def test_contract_health_and_promql():
    assert health_payload("svc") == {"status": "ok", "service": "svc", "version": "0.1.0"}
    assert 'stage="paid"' in promql_funnel("svc", "paid", 14)
    assert 'service="svc"' in promql_revenue("svc", 14)


def test_evaluate_kill_without_pay_clicks():
    rec, reason = evaluate({"visits": 200, "paid": 0, "pay_clicks": 0, "revenue_rub": 0}, Thresholds())
    assert rec == "kill" and "кликов" in reason


def test_evaluate_keep_with_paid():
    rec, reason = evaluate({"visits": 200, "paid": 2, "pay_clicks": 3, "revenue_rub": 980}, Thresholds())
    assert rec == "keep"


def test_evaluate_insufficient_traffic():
    rec, reason = evaluate({"visits": 10, "paid": 0, "pay_clicks": 0, "revenue_rub": 0}, Thresholds())
    assert rec == "insufficient_data" and "трафика" in reason


def test_collect_metrics_without_prometheus():
    metrics = collect_service_metrics(PrometheusClient(""), "svc", 14)
    assert metrics["error"] == "prometheus not configured"


def test_farm_service_defaults():
    farm = FarmConfig(services=[ServiceConfig(slug="a", thresholds=Thresholds(min_paid=3))])
    assert farm.service("a").thresholds.min_paid == 3
    assert farm.service("unknown").thresholds.min_paid == farm.defaults.min_paid
