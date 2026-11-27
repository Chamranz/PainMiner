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

from sqlalchemy import and_, case, delete, exists, func, select, update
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
# One-line criteria shown in the labelling menu: what the author/requester actually is.
SEGMENT_HINTS = {
    "seller_active": "уже торгует на WB/Ozon/ЯМ, боль про маркетплейс",
    "seller_beginner": "только заходит на МП, первых продаж ещё нет",
    "mp_manager": "оказывает услуги селлерам: трафик, карточки, аналитика",
    "small_online_biz": "ИП/самозанятый, продаёт товары через свой сайт/соцсети, вне МП",
    "other_b2b": "малый бизнес с услугами/оффлайном: школы, салоны, агентства, сервисы",
    "consumer": "частное лицо, личная (не рабочая) боль",
    "unknown": "по тексту не понять",
}
DEFAULT_STRATA = {"prefilter_pass": 0.5, "prefilter_reject": 0.3, "random": 0.2}
# Pre-labels written by a model carry this prefix in `notes` until the owner reviews them.
PREFILABEL_PREFIX = "prelabel|"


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


def reset_label(engine: Engine, *, doc_id: int | None = None, url: str | None = None) -> list[int]:
    """Clear a saved label so the document is asked again (undo a mis-typed answer).

    Matches by document id or by a substring of the document url. Reset documents are
    put at the head of the queue.
    """
    stmt = select(GoldenLabel.document_id).join(Document, Document.id == GoldenLabel.document_id)
    if doc_id is not None:
        stmt = stmt.where(GoldenLabel.document_id == doc_id)
    if url:
        stmt = stmt.where(Document.url.contains(url))
    with session_scope(engine) as s:
        ids = list(s.scalars(stmt))
        if not ids:
            return []
        s.execute(update(GoldenLabel).where(GoldenLabel.document_id.in_(ids)).values(
            is_pain=None, segment=None, money_signal=None, notes=None, labeled_at=None,
            sampled_at=datetime(1970, 1, 1, tzinfo=UTC)))
    return ids


# ------------------------------------------------------------------ pre-labelling
def is_prelabel(notes: str | None) -> bool:
    return bool(notes) and notes.startswith(PREFILABEL_PREFIX)


def prelabel_reason(notes: str | None) -> str:
    """The model's rationale stored behind the pre-label marker."""
    if not is_prelabel(notes):
        return ""
    return (notes or "")[len(PREFILABEL_PREFIX):].strip()


def pending_items(engine: Engine, *, limit: int | None = None, offset: int = 0) -> list[dict[str, Any]]:
    """Unlabelled golden documents as plain dicts, for external pre-labelling."""
    q = (select(GoldenLabel, Document)
         .join(Document, Document.id == GoldenLabel.document_id)
         .where(GoldenLabel.is_pain.is_(None))
         .order_by(GoldenLabel.sampled_at, GoldenLabel.document_id))
    if offset:
        q = q.offset(offset)
    if limit:
        q = q.limit(limit)
    with session_scope(engine) as s:
        rows = s.execute(q).all()
    return [{
        "document_id": g.document_id,
        "stratum": g.stratum,
        "source": d.source,
        "kind": d.kind,
        "quota": d.quota,
        "url": d.url,
        "title": d.title_anon,
        "text": (d.text_anon or "")[:2000],
    } for g, d in rows]


def apply_prelabels(engine: Engine, items: list[dict[str, Any]]) -> dict[str, int]:
    """Store model pre-labels. They count as labelled but stay marked for review.

    Each item: {document_id, is_pain, segment?, money?, reason?}. Already labelled
    documents are skipped, so the import is safe to re-run.
    """
    stats = {"applied": 0, "skipped": 0, "invalid": 0}
    with session_scope(engine) as s:
        for it in items:
            doc_id = it.get("document_id")
            g = s.get(GoldenLabel, doc_id) if isinstance(doc_id, int) else None
            is_pain = it.get("is_pain")
            if g is None or g.is_pain is not None:
                stats["skipped"] += 1
                continue
            if not isinstance(is_pain, bool):
                stats["invalid"] += 1
                continue
            segment = it.get("segment") if is_pain else None
            if segment is not None and segment not in SEGMENTS:
                stats["invalid"] += 1
                continue
            money = it.get("money")
            if money is not None and not isinstance(money, bool):
                stats["invalid"] += 1
                continue
            reason = str(it.get("reason") or "").strip().replace("\n", " ")[:400]
            g.is_pain = is_pain
            g.segment = segment
            g.money_signal = money if money is not None else not is_pain
            g.notes = PREFILABEL_PREFIX + reason
            g.labeled_at = datetime.now(UTC)
            stats["applied"] += 1
    return stats


def apply_corrections(engine: Engine, items: list[dict[str, Any]]) -> dict[str, int]:
    """Apply owner-approved label corrections. Omitted fields stay unchanged.

    Each item: {document_id, is_pain, segment?, money?, reason?}. Unlike `apply_prelabels`,
    this overwrites existing labels and does not mark them for review.
    """
    stats = {"updated": 0, "skipped": 0, "invalid": 0}
    with session_scope(engine) as s:
        for it in items:
            doc_id = it.get("document_id")
            g = s.get(GoldenLabel, doc_id) if isinstance(doc_id, int) else None
            is_pain = it.get("is_pain")
            if g is None:
                stats["skipped"] += 1
                continue
            if not isinstance(is_pain, bool):
                stats["invalid"] += 1
                continue
            segment = it.get("segment", g.segment if is_pain else None)
            if is_pain and segment is None:
                segment = "unknown"
            if segment is not None and segment not in SEGMENTS:
                stats["invalid"] += 1
                continue
            money = it.get("money", g.money_signal)
            if money is not None and not isinstance(money, bool):
                stats["invalid"] += 1
                continue
            g.is_pain = is_pain
            g.segment = segment if is_pain else None
            g.money_signal = money
            reason = str(it.get("reason") or "").strip().replace("\n", " ")[:400]
            g.notes = reason or g.notes
            g.labeled_at = datetime.now(UTC)
            stats["updated"] += 1
    return stats


def next_prelabeled(engine: Engine) -> tuple[GoldenLabel, Document] | None:
    """Next pre-labelled document awaiting review: doubtful cases first, then oldest."""
    doubtful = case((GoldenLabel.notes.like(PREFILABEL_PREFIX + "СПОРНО%"), 0), else_=1)
    with session_scope(engine) as s:
        row = s.execute(select(GoldenLabel, Document).join(Document, Document.id == GoldenLabel.document_id)
                        .where(GoldenLabel.is_pain.is_not(None),
                               GoldenLabel.notes.like(PREFILABEL_PREFIX + "%"))
                        .order_by(doubtful, GoldenLabel.labeled_at, GoldenLabel.document_id).limit(1)).first()
        return (row[0], row[1]) if row else None


def defer_prelabel(engine: Engine, document_id: int) -> None:
    """Move a pre-label to the end of the review queue without changing it."""
    with session_scope(engine) as s:
        s.get(GoldenLabel, document_id).labeled_at = datetime.now(UTC)


def progress(engine: Engine) -> dict[str, int]:
    """How many golden documents are sampled and labelled."""
    with session_scope(engine) as s:
        total = s.scalar(select(func.count(GoldenLabel.document_id))) or 0
        labeled = s.scalar(select(func.count(GoldenLabel.document_id))
                           .where(GoldenLabel.is_pain.is_not(None))) or 0
        pain = s.scalar(select(func.count(GoldenLabel.document_id))
                        .where(GoldenLabel.is_pain.is_(True))) or 0
        prelabeled = s.scalar(select(func.count(GoldenLabel.document_id))
                              .where(GoldenLabel.is_pain.is_not(None),
                                     GoldenLabel.notes.like(PREFILABEL_PREFIX + "%"))) or 0
    return {"total": total, "labeled": labeled, "remaining": total - labeled,
            "pain": pain, "not_pain": labeled - pain, "prelabeled": prelabeled}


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


def reweighted_noise_cut(pass_metrics: BinaryMetrics | None, reject_metrics: BinaryMetrics | None,
                         pass_share: float | None) -> float | None:
    """Noise cut projected onto corpus stratum shares instead of the stratified golden mix.

    The golden set deliberately oversamples `prefilter_pass`, so `noise_cut` there is not a
    corpus rate. Pass/reject counts are weighted by their real share among all documents
    with a prefilter verdict, which gives the share of non-pain texts the prefilter removes.
    """
    if not pass_metrics or not reject_metrics or pass_share is None:
        return None
    if not pass_metrics.n or not reject_metrics.n or not 0 <= pass_share <= 1:
        return None
    # Expected corpus shares of non-pain texts that reach the LLM (fp) and are cut (tn).
    fp = pass_share * pass_metrics.fp / pass_metrics.n
    tn = (1 - pass_share) * reject_metrics.tn / reject_metrics.n
    return round(tn / (tn + fp), 3) if tn + fp else None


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
        corpus = dict(s.execute(select(DocLabel.label, func.count())
                                .where(DocLabel.stage == "prefilter", DocLabel.label.in_(("pass", "reject")))
                                .group_by(DocLabel.label)).all())
        golden = [(g.document_id, g.is_pain, g.segment, g.money_signal, g.stratum, g.notes) for g in golden]

    pre, llm, pipeline, money = BinaryMetrics(), BinaryMetrics(), BinaryMetrics(), BinaryMetrics()
    seg_total = seg_ok = 0
    prelabeled = 0
    by_stratum: dict[str, int] = defaultdict(int)
    stage_metrics: dict[tuple[str, str], BinaryMetrics] = defaultdict(BinaryMetrics)
    for doc_id, is_pain, segment, money_truth, stratum, notes in golden:
        prelabeled += int(is_prelabel(notes))
        by_stratum[stratum] += 1
        lab = labels.get(doc_id, {})
        if "prefilter" in lab and lab["prefilter"][0] in ("pass", "reject"):
            passed = lab["prefilter"][0] == "pass"
            pre.add(is_pain, passed)
            stage_metrics[("prefilter", stratum)].add(is_pain, passed)
        if "llm_filter" in lab and lab["llm_filter"][0] in ("pain", "not_pain"):
            pred = lab["llm_filter"][0] == "pain"
            llm.add(is_pain, pred)
            stage_metrics[("llm_filter", stratum)].add(is_pain, pred)
            if money_truth is not None:
                money.add(money_truth, bool(lab["llm_filter"][1].get("money")))
        passed = lab.get("prefilter", ("",))[0] == "pass" and lab.get("llm_filter", ("",))[0] == "pain"
        if "prefilter" in lab:
            pipeline.add(is_pain, passed)
        if is_pain and segment and doc_id in signals:
            seg_total += 1
            seg_ok += int(signals[doc_id].segment == segment)
    corpus_pass = corpus.get("pass", 0)
    corpus_verdicts = corpus_pass + corpus.get("reject", 0)
    pass_share = corpus_pass / corpus_verdicts if corpus_verdicts else None
    reweighted = reweighted_noise_cut(stage_metrics.get(("prefilter", "prefilter_pass")),
                                      stage_metrics.get(("prefilter", "prefilter_reject")), pass_share)
    return {
        "golden_labeled": len(golden), "by_stratum": dict(by_stratum),
        # The golden set oversamples `prefilter_pass`, so headline numbers are not corpus rates.
        "by_stratum_metrics": {f"{stage}:{st}": m.as_dict() for (stage, st), m in sorted(stage_metrics.items())},
        # Metrics that include unverified pre-labels measure model agreement, not quality.
        "prelabeled_unreviewed": prelabeled,
        "metrics_trustworthy": prelabeled == 0,
        "prefilter": pre.as_dict() | {
            "reject_rate": round((pre.fn + pre.tn) / pre.n, 3) if pre.n else None,
            # share of non-pain texts the free prefilter removes before the LLM (target >= 0.8)
            "noise_cut": round(pre.tn / (pre.tn + pre.fp), 3) if pre.tn + pre.fp else None,
            # same metric weighted by real pass/reject shares of the corpus, not the golden mix
            "noise_cut_reweighted": reweighted,
            "corpus_stratum_share": (
                {"prefilter_pass": round(pass_share, 3), "prefilter_reject": round(1 - pass_share, 3)}
                if pass_share is not None else None),
        },
        "llm_filter": llm.as_dict(), "pipeline": pipeline.as_dict(), "money_flag": money.as_dict(),
        "extract_segment_accuracy": round(seg_ok / seg_total, 3) if seg_total else None,
        "extract_segment_n": seg_total,
        "targets": {"llm_filter_precision": 0.85, "prefilter_noise_cut": 0.8},
    }


def error_items(engine: Engine, *, text_chars: int = 300) -> dict[str, list[dict[str, Any]]]:
    """Misclassified golden documents, for prompt debugging.

    Returns false positives/negatives of the LLM filter, prefilter misses on real pains
    and money false positives — each with the anonymized text so a prompt fix can be
    written against actual examples.
    """
    with session_scope(engine) as s:
        golden = {g.document_id: g for g in s.scalars(select(GoldenLabel).where(GoldenLabel.is_pain.is_not(None)))}
        ids = list(golden)
        labels: dict[int, dict[str, tuple[str, dict[str, Any]]]] = defaultdict(dict)
        for doc_id, stage, label, details in s.execute(
                select(DocLabel.document_id, DocLabel.stage, DocLabel.label, DocLabel.details)
                .where(DocLabel.document_id.in_(ids))):
            labels[doc_id][stage] = (label, details or {})
        docs = {d.id: d for d in s.scalars(select(Document).where(Document.id.in_(ids)))}

    def item(doc_id: int, **extra: Any) -> dict[str, Any]:
        g, d = golden[doc_id], docs.get(doc_id)
        return {"document_id": doc_id, "source": d.source if d else None, "kind": d.kind if d else None,
                "url": d.url if d else None, "stratum": g.stratum, "truth_money": g.money_signal,
                "truth_segment": g.segment, "text": ((d.text_anon or "")[:text_chars] if d else ""), **extra}

    out: dict[str, list[dict[str, Any]]] = {"llm_false_positive": [], "llm_false_negative": [],
                                            "prefilter_false_negative": [], "money_false_positive": [],
                                            "money_false_negative": []}
    for doc_id, g in golden.items():
        lab = labels.get(doc_id, {})
        llm_label, llm_details = lab.get("llm_filter", ("", {}))
        if llm_label in ("pain", "not_pain"):
            if g.is_pain and llm_label == "not_pain":
                out["llm_false_negative"].append(item(doc_id))
            if not g.is_pain and llm_label == "pain":
                out["llm_false_positive"].append(item(doc_id, money_pred=bool(llm_details.get("money"))))
            if g.money_signal is False and llm_details.get("money"):
                out["money_false_positive"].append(item(doc_id))
            if g.money_signal is True and not llm_details.get("money"):
                out["money_false_negative"].append(item(doc_id, pain_pred=llm_label == "pain"))
        if g.is_pain and lab.get("prefilter", ("", {}))[0] == "reject":
            out["prefilter_false_negative"].append(item(doc_id))
    return out


def labelled_ids(engine: Engine) -> list[int]:
    """All golden documents that already have an owner label."""
    with session_scope(engine) as s:
        return list(s.scalars(select(GoldenLabel.document_id).where(GoldenLabel.is_pain.is_not(None))))


def clear_prefilter_labels(engine: Engine, document_ids: list[int]) -> int:
    """Drop stored prefilter verdicts so the current thresholds can be re-measured."""
    if not document_ids:
        return 0
    with session_scope(engine) as s:
        res = s.execute(delete(DocLabel).where(DocLabel.stage == "prefilter",
                                              DocLabel.document_id.in_(document_ids)))
        return int(res.rowcount or 0)


def clear_extract_labels(engine: Engine, document_ids: list[int]) -> int:
    """Drop extracted signals and extract verdicts so a new prompt can re-extract the same docs."""
    if not document_ids:
        return 0
    with session_scope(engine) as s:
        s.execute(delete(PainSignal).where(PainSignal.document_id.in_(document_ids)))
        res = s.execute(delete(DocLabel).where(DocLabel.stage == "extract",
                                              DocLabel.document_id.in_(document_ids)))
        return int(res.rowcount or 0)


def clear_llm_filter_labels(engine: Engine, document_ids: list[int]) -> int:
    """Drop derived LLM-filter labels so a new prompt version can re-label the same docs."""
    if not document_ids:
        return 0
    with session_scope(engine) as s:
        res = s.execute(delete(DocLabel).where(DocLabel.stage == "llm_filter",
                                              DocLabel.document_id.in_(document_ids)))
        return int(res.rowcount or 0)


def golden_without_llm_label(engine: Engine) -> list[int]:
    with session_scope(engine) as s:
        has = exists().where(and_(DocLabel.document_id == GoldenLabel.document_id, DocLabel.stage == "llm_filter"))
        return list(s.scalars(select(GoldenLabel.document_id).where(GoldenLabel.is_pain.is_not(None), ~has)))
