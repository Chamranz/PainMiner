"""Cluster pain signals and produce pain cards.

Only documents that are not yet cluster members are processed, so the job is incremental
and safe to re-run. New clusters are deduped against cluster history and the experiment
journal (killed ideas stay dead unless the evidence grows materially).
"""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from statistics import median
from typing import Any

import numpy as np
import structlog
from sqlalchemy import exists, select
from sqlalchemy.engine import Engine

from painminer.cluster.core import centroid, cluster_vectors, representative_indices
from painminer.cluster.dedupe import HistoryItem, find_duplicate
from painminer.cluster.embed import get_embedder, load_embeddings, store_embeddings
from painminer.cluster.name import fallback_cluster_out, name_cluster
from painminer.config import AppConfig
from painminer.db.models import ClusterMember, Document, Experiment, PainCard, PainCluster, PainSignal, Run
from painminer.db.session import get_engine, session_scope
from painminer.llm import LLMClient
from painminer.metrics import CLUSTER_COHERENCE, CLUSTERS_CREATED
from painminer.pipeline.collect import config_hash, git_sha
from painminer.score.factors import MVP_CLOSED_RE, source_types
from painminer.spec.idea import validate_idea

log = structlog.get_logger(__name__)


def _load_documents(engine: Engine, limit: int) -> list[dict[str, Any]]:
    member = exists().where(ClusterMember.document_id == Document.id)
    with session_scope(engine) as s:
        rows = s.execute(
            select(Document.id, Document.source, Document.kind, Document.url, Document.published_at,
                   Document.author_hash, Document.quota, Document.title_anon, Document.text_anon, Document.meta,
                   PainSignal.quote, PainSignal.segment, PainSignal.summary, PainSignal.job)
            .join(PainSignal, PainSignal.document_id == Document.id)
            .where(Document.text_anon.is_not(None), ~member)
            .order_by(Document.published_at.desc())
            .limit(limit)
        ).all()
    return [dict(r._mapping) for r in rows]


def _load_history(engine: Engine) -> list[HistoryItem]:
    with session_scope(engine) as s:
        clusters = s.execute(select(PainCluster.id, PainCluster.centroid, PainCluster.size, PainCluster.status,
                                    PainCluster.kind)
                             .where(PainCluster.centroid.is_not(None))).all()
        experiments = s.execute(
            select(PainCluster.id, PainCluster.centroid, PainCluster.size, Experiment.status, PainCluster.kind)
            .join(PainCard, PainCard.cluster_id == PainCluster.id)
            .join(Experiment, Experiment.pain_card_id == PainCard.id)
            .where(Experiment.status.in_(["killed", "kept", "running"]))
        ).all()
    out: list[HistoryItem] = []
    for cluster_id, center, size, status, kind in [*clusters, *experiments]:
        if center is not None:
            out.append(HistoryItem(int(cluster_id), np.asarray(center, dtype=np.float32), int(size or 0),
                                   str(status), str(kind or "")))
    return out


def _cluster_meta(members: list[dict[str, Any]]) -> dict[str, Any]:
    authors = {m["author_hash"] or f"doc:{m['id']}" for m in members}
    sources = sorted({m["source"] for m in members})
    quotas = Counter(m["quota"] for m in members)
    kinds = Counter(m["kind"] for m in members)
    prices = [m["meta"].get("price_rub") for m in members
              if isinstance(m.get("meta"), dict) and m["meta"].get("price_rub")]
    first = min(m["published_at"] for m in members)
    last = max(m["published_at"] for m in members)
    return {
        "size": len(members),
        "unique_authors": len(authors),
        "sources": sources,
        "quota": quotas.most_common(1)[0][0] if quotas else "core",
        "kind": "freelance_demand" if kinds and kinds.most_common(1)[0][0] == "freelance_order" else "pain",
        "median_price_rub": int(median(prices)) if prices else None,
        "first_seen": first.isoformat(),
        "last_seen": last.isoformat(),
        "kind_counts": dict(kinds),
    }


def _evidence(docs: list[dict[str, Any]], representative: list[int]) -> list[dict[str, Any]]:
    out = []
    for idx in representative:
        d = docs[idx]
        quote = (d.get("quote") or (d.get("text_anon") or "")[:300]).strip()
        out.append({"document_id": d["id"], "source": d["source"], "url": d["url"], "quote": quote[:300]})
    return out


def _card_id(now: datetime, cluster_id: int) -> str:
    return f"pain_{now:%Y_%m}_{cluster_id:04d}"


def _start_run(engine: Engine, cfg: AppConfig) -> int:
    task = cfg.llm.tasks.get("synthesize")
    prompt = task.prompt if task is not None else "synthesize/v2"
    with session_scope(engine) as s:
        run = Run(kind="cluster", config_hash=config_hash(cfg), git_sha=git_sha(),
                  prompt_versions={"synthesize": prompt}, models={})
        s.add(run)
        s.flush()
        return run.id


def _finish_run(engine: Engine, run_id: int, status: str, stats: dict[str, Any]) -> None:
    with session_scope(engine) as s:
        run = s.get(Run, run_id)
        if run is not None:
            run.status = status
            run.stats = stats
            run.finished_at = datetime.now(UTC)


async def run_clustering(cfg: AppConfig, *, engine: Engine | None = None, client: LLMClient | None = None,
                         run_id: int | None = None, limit: int = 5000) -> dict[str, Any]:
    engine = engine or get_engine()
    own_run = run_id is None
    run_id = run_id or _start_run(engine, cfg)
    now = datetime.now(UTC)
    stats: dict[str, Any] = {"documents": 0, "embedded": 0, "clusters": 0, "duplicates": 0, "cards": 0,
                             "naming": {}, "status": "ok"}
    try:
        docs = _load_documents(engine, limit)
        stats["documents"] = len(docs)
        if len(docs) < cfg.cluster.min_cluster_size:
            stats["status"] = "insufficient_data"
            stats["reason"] = f"нужно минимум {cfg.cluster.min_cluster_size} новых болей, есть {len(docs)}"
            return stats

        embedder, embedder_status = get_embedder(cfg.cluster)
        stats["embedder"] = embedder_status
        known = load_embeddings(engine, embedder.model_name)
        missing = [d for d in docs if d["id"] not in known]
        if missing:
            vectors = embedder.embed([(d["text_anon"] or "")[:cfg.cluster.max_text_chars] for d in missing])
            new = {d["id"]: vectors[i] for i, d in enumerate(missing)}
            store_embeddings(engine, embedder.model_name, embedder.dim, new)
            known.update(new)
            stats["embedded"] = len(new)

        docs = [d for d in docs if d["id"] in known]
        if len(docs) < cfg.cluster.min_cluster_size:
            stats["status"] = "insufficient_data"
            stats["reason"] = "не удалось получить эмбеддинги для достаточного числа болей"
            return stats

        matrix = np.stack([known[d["id"]] for d in docs])
        groups = cluster_vectors(matrix, min_cluster_size=cfg.cluster.min_cluster_size,
                                 min_samples=cfg.cluster.min_samples,
                                 cosine_threshold=cfg.cluster.cosine_threshold)
        stats["clusters"] = len(groups)
        if not groups:
            stats["status"] = "no_clusters"
            stats["reason"] = "похожих болей пока недостаточно для кластера"
            return stats

        history = _load_history(engine)
        for group in groups:
            members = [docs[i] for i in group]
            center = centroid(matrix, group)
            # Keep the naming payload within the task budget: a few strong quotes, not 12 full texts.
            reps = representative_indices(matrix, group, center, min(cfg.cluster.representative_docs, 8))
            # Evidence quotes must be inside `evidence_ids`, otherwise scoring flags them as unknown ids.
            rep_ids = [docs[i]["id"] for i in reps]
            evidence_ids = rep_ids + [d["id"] for d in members if d["id"] not in set(rep_ids)]
            meta = _cluster_meta(members)
            coherence = float(np.mean(matrix[group] @ center))
            meta["coherence"] = round(coherence, 3)
            meta["source_types"] = len(source_types(meta["sources"]))
            # A loose cluster of unrelated complaints is not a pain: keep it out of the top.
            meta["weak"] = bool(coherence < 0.75 or meta["size"] < 2 * cfg.cluster.min_cluster_size)
            CLUSTER_COHERENCE.observe(coherence)
            if meta["weak"]:
                log.info("cluster.weak", coherence=meta["coherence"], size=meta["size"],
                         sources=meta["source_types"])
            dedupe = find_duplicate(center, history, threshold=cfg.cluster.dedupe_similarity,
                                    size=meta["size"], new_signal_min_size=cfg.cluster.new_signal_min_size,
                                    kind=meta["kind"])
            payload = {
                "stats": meta,
                "quotes": [{"document_id": docs[i]["id"], "source": docs[i]["source"], "kind": docs[i]["kind"],
                            "text": (docs[i]["text_anon"] or "")[:700]} for i in reps],
                "hint_title": (docs[reps[0]]["title_anon"] if reps and docs[reps[0]]["title_anon"] else ""),
            }
            if client is not None:
                out, naming = await name_cluster(client, payload, run_id=run_id)
                # The prompt asks for a structured, self-contained MVP, but the model
                # still returns dashboards or leaves the business fields empty. One
                # retry with the exact validator errors is cheaper than a permanently
                # unrankable card.
                check = validate_idea(out.model_dump())
                problems: list[str] = []
                if MVP_CLOSED_RE.search(out.mvp_hypothesis or ""):
                    problems.append("MVP должен быть self-contained: калькулятор потерь, шаблон "
                                    "претензии или анализ загруженного CSV. Без мониторинга, "
                                    "личного кабинета и закрытого API.")
                if not check.ok:
                    problems.append("Исправь структуру идеи: " + "; ".join(check.errors[:6]))
                if problems:
                    retry_payload = {**payload, "constraint": " ".join(problems)}
                    retry_out, retry_naming = await name_cluster(client, retry_payload, run_id=run_id)
                    retry_check = validate_idea(retry_out.model_dump())
                    if retry_check.ok or len(retry_check.errors) < len(check.errors):
                        out, naming, check = retry_out, f"{retry_naming}:retry", retry_check
            else:
                out, naming = fallback_cluster_out(payload), "fallback:no_llm"
                check = validate_idea(out.model_dump())
            mvp_self_contained = not bool(MVP_CLOSED_RE.search(out.mvp_hypothesis or ""))
            if not mvp_self_contained:
                log.warning("cluster.mvp_not_self_contained", title=out.title[:120])
            if not check.ok:
                log.info("cluster.idea_unstructured", title=out.title[:120], errors=check.errors[:3])
            stats["naming"][naming] = stats["naming"].get(naming, 0) + 1

            with session_scope(engine) as s:
                cluster = PainCluster(
                    run_id=run_id, kind=meta["kind"], title=out.title, summary=out.summary, segment=out.segment,
                    job=out.job, quota=meta["quota"], size=meta["size"], unique_authors=meta["unique_authors"],
                    sources=meta["sources"], first_seen=datetime.fromisoformat(meta["first_seen"]),
                    last_seen=datetime.fromisoformat(meta["last_seen"]), centroid=center.tolist(),
                    score_total=0.0, scores={}, evidence_ids=evidence_ids[:100],
                    status="duplicate" if dedupe.is_duplicate else "candidate",
                    duplicate_of=dedupe.duplicate_of,
                    meta={**meta, "dedupe_reason": dedupe.reason, "naming": naming},
                )
                s.add(cluster)
                s.flush()
                cluster_id = cluster.id
                for idx in group:
                    s.add(ClusterMember(cluster_id=cluster_id, document_id=docs[idx]["id"],
                                        distance=float(1.0 - float(matrix[idx] @ center)),
                                        is_representative=idx in reps))
                card_payload = {
                    **out.model_dump(),
                    "cluster_id": cluster_id,
                    "stats": meta,
                    "evidence": _evidence(docs, reps),
                    "dedupe": {"duplicate_of": dedupe.duplicate_of, "reason": dedupe.reason,
                               "is_duplicate": dedupe.is_duplicate},
                    "naming": naming,
                    "mvp_self_contained": mvp_self_contained,
                    "spec": check.as_dict(),
                    "spec_ok": check.ok,
                }
                price = out.price_hypothesis_rub
                fallback_price = meta["median_price_rub"]
                lo, hi = cfg.scoring.min_price_hypothesis_rub, cfg.scoring.max_price_hypothesis_rub
                if price is not None and not (lo <= price <= hi):
                    price = None
                if fallback_price is not None and not (lo <= fallback_price <= hi):
                    fallback_price = None
                s.add(PainCard(
                    id=_card_id(now, cluster_id), cluster_id=cluster_id, title=out.title, segment=out.segment,
                    quota=meta["quota"], payload=card_payload, total=0.0, confidence=out.confidence,
                    price_hypothesis_rub=price or fallback_price,
                    mvp_hypothesis=out.mvp_hypothesis, status="duplicate" if dedupe.is_duplicate else "proposed",
                ))
            stats["cards"] += 1
            stats["duplicates"] += int(dedupe.is_duplicate)
            CLUSTERS_CREATED.labels(meta["kind"], "duplicate" if dedupe.is_duplicate else "candidate").inc()
            history.append(HistoryItem(cluster_id, center, meta["size"],
                                       "duplicate" if dedupe.is_duplicate else "proposed", meta["kind"]))
        return stats
    except Exception:
        stats["status"] = "failed"
        raise
    finally:
        if own_run:
            _finish_run(engine, run_id, stats["status"], stats)
        log.info("cluster.done", run_id=run_id, status=stats["status"], stats=stats)
