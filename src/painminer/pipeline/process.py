"""Daily processing: prefilter -> LLM filter -> extract.

Each stage only touches documents the previous stage approved and that it has not
processed yet, so the job is resumable. Budget exhaustion stops a stage gracefully and
leaves the rest as backlog (reported in run stats).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import and_, exists, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.config import AppConfig, get_settings
from painminer.db.models import DocLabel, Document, PainSignal, Run
from painminer.db.session import get_engine, session_scope
from painminer.llm import BudgetExhausted, BudgetGuard, LLMClient, LLMInvalidOutput, LLMUnavailable
from painminer.llm.prompts import load_prompt
from painminer.metrics import FILTER_LABELS, LLM_BUDGET_REMAINING, PREFILTER_LABELS, SIGNALS_EXTRACTED
from painminer.pipeline.collect import config_hash, git_sha
from painminer.prefilter import HeuristicScorer, SimHashIndex, simhash64
from painminer.prefilter.simhash import to_signed
from painminer.schemas import FilterBatch, PainSignalOut

log = structlog.get_logger(__name__)
WS_RE = re.compile(r"\s+")


def doc_text(d: Document, limit: int | None = None) -> str:
    text = f"{d.title_anon}\n{d.text_anon or ''}" if d.title_anon else (d.text_anon or "")
    return text[:limit] if limit else text


def normalize_ws(s: str) -> str:
    return WS_RE.sub(" ", s).strip().lower()


def quote_in_text(quote: str, text: str) -> bool:
    q = normalize_ws(quote).strip(" .…\"«»")
    return len(q) >= 10 and q in normalize_ws(text)


def interleave_by_quota(core: Sequence[int], explore: Sequence[int], explore_share: float) -> list[int]:
    """Merge two queues so that ~explore_share of the head comes from explore."""
    out, i, j = [], 0, 0
    while i < len(core) or j < len(explore):
        want_explore = (j + 1) / (i + j + 1) <= explore_share + 1e-9 or i >= len(core)
        if want_explore and j < len(explore):
            out.append(explore[j])
            j += 1
        elif i < len(core):
            out.append(core[i])
            i += 1
        else:
            out.append(explore[j])
            j += 1
    return out


def _label_rows(rows: list[dict[str, Any]], engine: Engine) -> None:
    if not rows:
        return
    with session_scope(engine) as s:
        s.execute(insert(DocLabel).values(rows).on_conflict_do_nothing(constraint="uq_doc_labels_doc_stage"))


# ------------------------------------------------------------------ prefilter
def prefilter_stage(engine: Engine, cfg: AppConfig, run_id: int | None, batch: int = 2000) -> dict[str, int]:
    scorer = HeuristicScorer(cfg.prefilter)
    index = SimHashIndex(cfg.prefilter.simhash_max_distance)
    since = datetime.now(UTC) - timedelta(days=cfg.prefilter.dedupe_window_days)
    seen_hash: dict[str, int] = {}
    with session_scope(engine) as s:
        for doc_id, sh, th in s.execute(select(Document.id, Document.simhash, Document.text_hash)
                                        .where(Document.simhash.is_not(None), Document.collected_at >= since)):
            index.add(doc_id, sh)
            seen_hash.setdefault(th, doc_id)

    counts = {"pass": 0, "reject": 0, "duplicate": 0}
    while True:
        with session_scope(engine) as s:
            labeled = exists().where(and_(DocLabel.document_id == Document.id, DocLabel.stage == "prefilter"))
            docs = s.scalars(select(Document).where(~labeled, Document.text_anon.is_not(None))
                             .order_by(Document.id).limit(batch)).all()
            if not docs:
                break
            rows = []
            for d in docs:
                text = doc_text(d)
                h = simhash64(text)
                d.simhash = to_signed(h)
                dup_of = seen_hash.get(d.text_hash)
                if dup_of is None and h:
                    dup_of = index.find(h)
                if dup_of is not None and dup_of != d.id:
                    label, score, details = "duplicate", 0.0, {"dup_of": dup_of}
                else:
                    v = scorer(d.text_anon or "", title=d.title_anon, kind=d.kind, lang=d.lang)
                    label, score, details = v.label, v.score, {"reasons": v.reasons}
                    if h:
                        index.add(d.id, h)
                    seen_hash.setdefault(d.text_hash, d.id)
                rows.append({"document_id": d.id, "stage": "prefilter", "label": label, "score": score,
                             "details": details, "run_id": run_id})
                counts[label] += 1
                PREFILTER_LABELS.labels(label).inc()
        _label_rows(rows, engine)
    return counts


# ------------------------------------------------------------------ queues
def _queue(engine: Engine, cfg: AppConfig, *, need_stage: str, need_label: str, done_stage: str,
           extra_done=None, limit: int | None = None) -> list[int]:
    with session_scope(engine) as s:
        approved = exists().where(and_(DocLabel.document_id == Document.id, DocLabel.stage == need_stage,
                                       DocLabel.label == need_label))
        done = exists().where(and_(DocLabel.document_id == Document.id, DocLabel.stage == done_stage))
        q = select(Document.id, Document.quota).where(approved, ~done, Document.text_anon.is_not(None))
        if extra_done is not None:
            q = q.where(~extra_done)
        rows = s.execute(q.order_by(Document.published_at.desc())).all()
    core = [r.id for r in rows if r.quota == "core"]
    explore = [r.id for r in rows if r.quota != "core"]
    ids = interleave_by_quota(core, explore, cfg.quota.explore_share)
    return ids[:limit] if limit else ids


def _load_docs(engine: Engine, ids: Sequence[int]) -> dict[int, Document]:
    with session_scope(engine) as s:
        return {d.id: d for d in s.scalars(select(Document).where(Document.id.in_(ids)))}


# ------------------------------------------------------------------ LLM filter
async def filter_documents(engine: Engine, cfg: AppConfig, client: LLMClient, ids: Sequence[int],
                           run_id: int | None) -> dict[str, Any]:
    """Label the given documents with the LLM filter (batched). Used by the stage and by eval."""
    tcfg = cfg.llm.tasks["filter"]
    stats: dict[str, Any] = {"queued": len(ids), "pain": 0, "not_pain": 0, "error": 0, "batches": 0,
                             "missing_in_answer": 0}
    batches = [list(ids[i : i + tcfg.batch_size]) for i in range(0, len(ids), tcfg.batch_size)]
    stop = asyncio.Event()

    async def run_batch(batch_ids: list[int]) -> None:
        if stop.is_set():
            return
        docs = _load_docs(engine, batch_ids)
        local = {n + 1: doc_id for n, doc_id in enumerate(batch_ids) if doc_id in docs}
        payload = {"items": [{"id": n, "source": docs[i].source, "kind": docs[i].kind,
                              "text": doc_text(docs[i], tcfg.max_input_chars)} for n, i in local.items()]}
        try:
            res = await client.complete("filter", payload, FilterBatch, run_id=run_id)
        except BudgetExhausted as e:
            stats["budget_stop"] = f"{e.group}/{e.scope}"
            stop.set()
            return
        except LLMUnavailable as e:
            stats["provider_stop"] = str(e)[:200]
            stop.set()
            return
        except LLMInvalidOutput as e:
            log.warning("filter.batch_invalid", error=str(e)[:200], size=len(local))
            _label_rows([{"document_id": d, "stage": "llm_filter", "label": "error",
                          "details": {"err": str(e)[:300]}, "run_id": run_id} for d in local.values()], engine)
            stats["error"] += len(local)
            return
        rows = []
        for it in res.value.items:
            if it.id not in local:
                continue
            label = "pain" if it.pain else "not_pain"
            rows.append({"document_id": local.pop(it.id), "stage": "llm_filter", "label": label,
                         "score": it.confidence, "details": {"money": it.money}, "model": res.model,
                         "prompt_version": res.prompt_version, "run_id": run_id})
            stats[label] += 1
            FILTER_LABELS.labels(label).inc()
        _label_rows(rows, engine)
        stats["batches"] += 1
        stats["missing_in_answer"] += len(local)  # left unlabeled -> retried next run

    for i in range(0, len(batches), cfg.llm.concurrency):
        if stop.is_set():
            break
        await asyncio.gather(*(run_batch(b) for b in batches[i : i + cfg.llm.concurrency]))
    return stats


async def filter_stage(engine: Engine, cfg: AppConfig, client: LLMClient, run_id: int | None,
                       limit: int | None = None) -> dict[str, Any]:
    queue = _queue(engine, cfg, need_stage="prefilter", need_label="pass", done_stage="llm_filter", limit=limit)
    stats = await filter_documents(engine, cfg, client, queue, run_id)
    stats["backlog"] = len(_queue(engine, cfg, need_stage="prefilter", need_label="pass", done_stage="llm_filter"))
    return stats


# ------------------------------------------------------------------ extract
async def extract_stage(engine: Engine, cfg: AppConfig, client: LLMClient, run_id: int | None,
                        limit: int | None = None) -> dict[str, Any]:
    tcfg = cfg.llm.tasks["extract"]
    has_signal = exists().where(PainSignal.document_id == Document.id)
    queue = _queue(engine, cfg, need_stage="llm_filter", need_label="pain", done_stage="extract",
                   extra_done=has_signal, limit=limit)
    stats: dict[str, Any] = {"queued": len(queue), "signals": 0, "not_pain": 0, "error": 0, "quote_verified": 0}
    stop = asyncio.Event()

    async def run_one(doc_id: int) -> None:
        if stop.is_set():
            return
        d = _load_docs(engine, [doc_id])[doc_id]
        payload = {"source": d.source, "kind": d.kind, "text": doc_text(d, tcfg.max_input_chars)}
        try:
            res = await client.complete("extract", payload, PainSignalOut, run_id=run_id)
        except BudgetExhausted as e:
            stats["budget_stop"] = f"{e.group}/{e.scope}"
            stop.set()
            return
        except LLMInvalidOutput as e:
            _label_rows([{"document_id": doc_id, "stage": "extract", "label": "error",
                          "details": {"err": str(e)[:300]}, "run_id": run_id}], engine)
            stats["error"] += 1
            return
        except LLMUnavailable as e:
            stats["provider_stop"] = str(e)[:200]
            stop.set()
            return
        out = res.value
        if not out.is_pain:
            _label_rows([{"document_id": doc_id, "stage": "extract", "label": "not_pain", "model": res.model,
                          "prompt_version": res.prompt_version, "run_id": run_id}], engine)
            stats["not_pain"] += 1
            return
        verified = bool(out.quote) and quote_in_text(out.quote, doc_text(d))
        with session_scope(engine) as s:
            s.execute(insert(PainSignal).values(
                document_id=doc_id, segment=out.segment, author_type=out.author_type, job=out.job,
                obstacles=out.obstacles, workarounds=out.workarounds, losses=out.losses.model_dump(),
                price_mentions=[p.model_dump() for p in out.price_mentions], tools=out.tools,
                quote=out.quote[:300] if verified else None, quote_verified=verified, summary=out.summary,
                model=res.model, prompt_version=res.prompt_version, run_id=run_id,
            ).on_conflict_do_nothing(index_elements=["document_id"]))
        _label_rows([{"document_id": doc_id, "stage": "extract", "label": "signal", "model": res.model,
                      "prompt_version": res.prompt_version, "run_id": run_id}], engine)
        stats["signals"] += 1
        stats["quote_verified"] += int(verified)
        SIGNALS_EXTRACTED.labels(d.quota).inc()

    for i in range(0, len(queue), cfg.llm.concurrency):
        if stop.is_set():
            break
        await asyncio.gather(*(run_one(x) for x in queue[i : i + cfg.llm.concurrency]))
    stats["backlog"] = len(_queue(engine, cfg, need_stage="llm_filter", need_label="pain", done_stage="extract",
                                  extra_done=has_signal))
    return stats


# ------------------------------------------------------------------ orchestration
def build_client(cfg: AppConfig, engine: Engine):
    from painminer.llm.client import OpenAICompatibleClient
    from painminer.llm.store import SqlLLMStore

    store = SqlLLMStore(engine)
    budget = BudgetGuard(cfg.llm, store)
    return OpenAICompatibleClient(cfg.llm, get_settings(), store, budget), budget


async def run_process(cfg: AppConfig, *, engine: Engine | None = None, client: LLMClient | None = None,
                      budget: BudgetGuard | None = None, stages: Sequence[str] = ("prefilter", "filter", "extract"),
                      limit: int | None = None) -> dict[str, Any]:
    engine = engine or get_engine()
    own_client = client is None
    if client is None:
        client, budget = build_client(cfg, engine)
    settings = get_settings()
    prompts = {t: load_prompt(tc.prompt).ref for t, tc in cfg.llm.tasks.items() if t in ("filter", "extract")}
    models = {t: tc.model or settings.qwen_model for t, tc in cfg.llm.tasks.items()}
    with session_scope(engine) as s:
        run = Run(kind="process", config_hash=config_hash(cfg), git_sha=git_sha(), prompt_versions=prompts,
                  models=models)
        s.add(run)
        s.flush()
        run_id = run.id
    stats: dict[str, Any] = {}
    status = "failed"
    try:
        if "prefilter" in stages:
            stats["prefilter"] = prefilter_stage(engine, cfg, run_id)
        if "filter" in stages:
            stats["filter"] = await filter_stage(engine, cfg, client, run_id, limit)
        if "extract" in stages:
            stats["extract"] = await extract_stage(engine, cfg, client, run_id, limit)
        if budget is not None:
            stats["budget"] = {g: {k: round(v, 2) for k, v in budget.status(g).items()}
                               for g in cfg.llm.budget_shares}
            for g, st in stats["budget"].items():
                LLM_BUDGET_REMAINING.labels(g).set(st["remaining_week"])
        status = "partial" if any("budget_stop" in v or "provider_stop" in v for v in stats.values()
                                  if isinstance(v, dict)) else "ok"
        return stats
    finally:
        with session_scope(engine) as s:
            r = s.get(Run, run_id)
            r.status, r.stats, r.finished_at = status, stats, datetime.now(UTC)
        if own_client:
            await client.aclose()  # type: ignore[union-attr]
        log.info("process.done", run_id=run_id, status=status, stats=stats)


def backlog_counts(engine: Engine) -> dict[str, int]:
    with session_scope(engine) as s:
        labels = dict(s.execute(select(DocLabel.stage, func.count()).group_by(DocLabel.stage)).all())
        total = s.scalar(select(func.count(Document.id))) or 0
    return {"documents": total, **labels}
