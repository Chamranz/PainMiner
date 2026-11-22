"""LLM naming for a cluster, with a deterministic fallback that never invents data."""

from __future__ import annotations

import structlog

from painminer.llm import BudgetExhausted, LLMClient, LLMInvalidOutput, LLMUnavailable
from painminer.schemas import ClusterOut

log = structlog.get_logger(__name__)


def fallback_cluster_out(payload: dict) -> ClusterOut:
    """Use the first quote as a title. Honest but not pretty; used when LLM is unavailable."""
    quotes = payload.get("quotes") or []
    first = (quotes[0].get("text") if quotes else "") or ""
    title = (payload.get("hint_title") or first[:120] or "Боль без названия").strip()
    stats = payload.get("stats") or {}
    return ClusterOut(
        title=title[:200],
        summary=(first[:300] or "Кластер болей без LLM-названия").strip(),
        segment="unknown",
        mvp_hypothesis="",
        search_queries=[],
        confidence="low",
        price_hypothesis_rub=stats.get("median_price_rub"),
    )


async def name_cluster(client: LLMClient | None, payload: dict, *, run_id: int | None = None) \
        -> tuple[ClusterOut, str]:
    """Return (cluster, naming_status). Status is `llm` or `fallback:<reason>`."""
    if client is None:
        return fallback_cluster_out(payload), "fallback:no_llm"
    try:
        res = await client.complete("synthesize", payload, ClusterOut, run_id=run_id)
        return res.value, "llm"
    except (BudgetExhausted, LLMInvalidOutput, LLMUnavailable) as e:
        log.warning("cluster.naming_fallback", error=type(e).__name__, detail=str(e)[:200])
        return fallback_cluster_out(payload), f"fallback:{type(e).__name__}"
