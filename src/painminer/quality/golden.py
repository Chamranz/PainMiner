"""Golden set: stratified sampling, interactive labelling, quality metrics.

Strata make both precision and recall measurable:
- prefilter_pass  : what the LLM filter will see (precision of the LLM filter)
- prefilter_reject: what the free prefilter throws away (recall of the prefilter)
- random          : unbiased slice of everything collected
Sampling is round-robin across sources so small sources are represented.
"""

from __future__ import annotations

import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import and_, exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Engine

from painminer.db.models import DocLabel, Document, GoldenLabel, PainSignal
from painminer.db.session import session_scope

SEGMENTS = ["seller_active", "seller_beginner", "mp_manager", "small_online_biz", "other_b2b", "consumer",
            "unknown"]
SEGMENT_NAMES = {
    "seller_active": "действующий селлер", "seller_beginner": "начинающий селлер",
    "mp_manager": "менеджер МП / фрилансер для селлеров", "small_online_biz": "ИП/самозанятый с онлайн-продажами",
    "other_b2b": "другой малый бизнес", "consumer": "частное лицо", "unknown": "не понять",
}
DEFAULT_STRATA = {"prefilter_pass": 0.5, "prefilter_reject": 0.3, "random": 0.2}


def _round_robin(by_source: dict[str, list[int]], n: int, rng: random.Random) -> list[int]:
    pools = {k: rng.sample(v, len(v)) for k, v in by_source.items() if v}
    out: list[int] = []
    while len(out) < n and pools:
        for k in list(pools):
            if not pools[k]:
                del pools[k]
                continue
            out.append(pools[k].pop())
            if len(out) >= n:
                break
    return out


def sample_golden(engine: Engine, n: int = 200, strata: dict[str, float] | None = None, seed: int = 42) \
        -> dict[str, int]:
    strata = strata or DEFAULT_STRATA
    rng = random.Random(seed)
    added: dict[str, int] = {}
    with session_scope(engine) as s:
        already = set(s.scalars(select(GoldenLabel.document_id)))
        rows = s.execute(select(Document.id, Document.source, DocLabel.label)
                         .join(DocLabel, and_(DocLabel.document_id == Document.id, DocLabel.stage == "prefilter"),
                               isouter=True)
                         .where(Document.text_anon.is_not(None))).all()
    pools: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for doc_id, source, label in rows:
        if doc_id in already:
            continue
        pools["random"][source].append(doc_id)
        if label == "pass":
            pools["prefilter_pass"][source].append(doc_id)
        elif label == "reject":
            pools["prefilter_reject"][source].append(doc_id)
    chosen: set[int] = set()
    inserts = []
    for stratum, share in strata.items():
        k = round(n * share)
        pool = {src: [d for d in ids if d not in chosen] for src, ids in pools[stratum].items()}
        picked = _round_robin(pool, k, rng)
        chosen.update(picked)
        inserts += [{"document_id": d, "stratum": stratum} for d in picked]
        added[stratum] = len(picked)
    if inserts:
        with session_scope(engine) as s:
            s.execute(insert(GoldenLabel).values(inserts).on_conflict_do_nothing(index_elements=["document_id"]))
    return added


def next_unlabeled(engine: Engine) -> tuple[GoldenLabel, Document] | None:
    with session_scope(engine) as s:
        row = s.execute(select(GoldenLabel, Document).join(Document, Document.id == GoldenLabel.document_id)
                        .where(GoldenLabel.is_pain.is_(None)).order_by(GoldenLabel.sampled_at, GoldenLabel.document_id)
                        .limit(1)).first()
        return (row[0], row[1]) if row else None


def save_label(engine: Engine, document_id: int, *, is_pain: bool, segment: str | None, money: bool | None,
               notes: str | None) -> None:
    with session_scope(engine) as s:
        g = s.get(GoldenLabel, document_id)
        g.is_pain, g.segment, g.money_signal, g.notes = is_pain, segment, money, notes or None
        g.labeled_at = datetime.now(UTC)


def skip(engine: Engine, document_id: int) -> None:
    """Move to the end of the queue."""
    with session_scope(engine) as s:
        s.get(GoldenLabel, document_id).sampled_at = datetime.now(UTC)


# ------------------------------------------------------------------ metrics
@dataclass
class BinaryMetrics:
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0

    def add(self, truth: bool, pred: bool) -> None:
        if truth and pred:
            self.tp += 1
        elif pred:
            self.fp += 1
        elif truth:
            self.fn += 1
        else:
            self.tn += 1

    @property
    def n(self) -> int:
        return self.tp + self.fp + self.fn + self.tn

    @property
    def precision(self) -> float | None:
        return self.tp / (self.tp + self.fp) if self.tp + self.fp else None

    @property
    def recall(self) -> float | None:
        return self.tp / (self.tp + self.fn) if self.tp + self.fn else None

    def as_dict(self) -> dict[str, Any]:
        r = lambda v: round(v, 3) if v is not None else None  # noqa: E731
        return {"n": self.n, "tp": self.tp, "fp": self.fp, "fn": self.fn, "tn": self.tn,
                "precision": r(self.precision), "recall": r(self.recall)}


def evaluate(engine: Engine) -> dict[str, Any]:
    """Precision/recall of prefilter and LLM filter, extraction agreement, on labelled golden docs."""
    with session_scope(engine) as s:
        golden = s.execute(select(GoldenLabel).where(GoldenLabel.is_pain.is_not(None))).scalars().all()
        ids = [g.document_id for g in golden]
        labels = defaultdict(dict)
        for d, stage, label, details in s.execute(select(DocLabel.document_id, DocLabel.stage, DocLabel.label,
                                                          DocLabel.details).where(DocLabel.document_id.in_(ids))):
            labels[d][stage] = (label, details or {})
        signals = {p.document_id: p for p in s.scalars(select(PainSignal).where(PainSignal.document_id.in_(ids)))}
        golden = [(g.document_id, g.is_pain, g.segment, g.money_signal, g.stratum) for g in golden]

    pre, llm, pipeline, money = BinaryMetrics(), BinaryMetrics(), BinaryMetrics(), BinaryMetrics()
    seg_total = seg_ok = 0
    by_stratum: dict[str, int] = defaultdict(int)
    for doc_id, is_pain, segment, money_truth, stratum in golden:
        by_stratum[stratum] += 1
        lab = labels.get(doc_id, {})
        if "prefilter" in lab and lab["prefilter"][0] in ("pass", "reject"):
            pre.add(is_pain, lab["prefilter"][0] == "pass")
        if "llm_filter" in lab and lab["llm_filter"][0] in ("pain", "not_pain"):
            pred = lab["llm_filter"][0] == "pain"
            llm.add(is_pain, pred)
            if money_truth is not None:
                money.add(money_truth, bool(lab["llm_filter"][1].get("money")))
        passed = lab.get("prefilter", ("",))[0] == "pass" and lab.get("llm_filter", ("",))[0] == "pain"
        if "prefilter" in lab:
            pipeline.add(is_pain, passed)
        if is_pain and segment and doc_id in signals:
            seg_total += 1
            seg_ok += int(signals[doc_id].segment == segment)
    return {
        "golden_labeled": len(golden), "by_stratum": dict(by_stratum),
        "prefilter": pre.as_dict() | {
            "reject_rate": round((pre.fn + pre.tn) / pre.n, 3) if pre.n else None,
            # share of non-pain texts the free prefilter removes before the LLM (target >= 0.8)
            "noise_cut": round(pre.tn / (pre.tn + pre.fp), 3) if pre.tn + pre.fp else None,
        },
        "llm_filter": llm.as_dict(), "pipeline": pipeline.as_dict(), "money_flag": money.as_dict(),
        "extract_segment_accuracy": round(seg_ok / seg_total, 3) if seg_total else None,
        "extract_segment_n": seg_total,
        "targets": {"llm_filter_precision": 0.85, "prefilter_noise_cut": 0.8},
    }


def golden_without_llm_label(engine: Engine) -> list[int]:
    with session_scope(engine) as s:
        has = exists().where(and_(DocLabel.document_id == GoldenLabel.document_id, DocLabel.stage == "llm_filter"))
        return list(s.scalars(select(GoldenLabel.document_id).where(GoldenLabel.is_pain.is_not(None), ~has)))
