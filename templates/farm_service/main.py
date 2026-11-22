"""Minimal farm service example: one key action, funnel events, /health and /metrics."""

from __future__ import annotations

from fastapi import FastAPI, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from contract import health_payload, record_event, record_revenue

SERVICE = "replace-me"
app = FastAPI(title=SERVICE)


@app.get("/health")
def health():
    return health_payload(SERVICE)


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.post("/start")
def start():
    record_event(SERVICE, "start")
    return {"ok": True}


@app.post("/result")
def result():
    record_event(SERVICE, "result_shown")
    return {"ok": True}


@app.post("/pay")
def pay(amount_rub: float = 490):
    record_event(SERVICE, "pay_click")
    record_event(SERVICE, "paid")
    record_revenue(SERVICE, amount_rub)
    return {"ok": True}
