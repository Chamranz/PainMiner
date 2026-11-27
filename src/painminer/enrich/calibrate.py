"""Calibrate LLM demand estimates against a small Wordstat ground-truth set.

`imports/wordstat/ground_truth.csv` holds real monthly volumes for 5–10 head phrases.
This module matches them to `auto.csv` estimates, reports the error and recommends a
conservative `scoring.estimate_discount`. It never edits YAML: the owner decides.
"""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any

from painminer.enrich.query import is_estimate_source, normalize_query, query_matches

TRUTH_COLUMNS = ["query", "monthly_volume", "region", "match", "checked_at", "source"]
ESTIMATE_COLUMNS = ["query", "monthly_volume", "head_query", "source", "confidence", "basis"]


@dataclass
class Pair:
    query: str
    real: int
    estimate: int | None = None
    matched_query: str | None = None

    @property
    def ratio(self) -> float | None:
        if not self.estimate or self.real <= 0:
            return None
        return self.real / self.estimate

    @property
    def abs_error(self) -> int | None:
        return abs(self.estimate - self.real) if self.estimate is not None else None

    @property
    def pct_error(self) -> float | None:
        if self.estimate is None or self.real <= 0:
            return None
        return abs(self.estimate - self.real) / self.real

    @property
    def log_error(self) -> float | None:
        if self.estimate is None:
            return None
        return math.log1p(self.estimate) - math.log1p(self.real)


@dataclass
class Calibration:
    pairs: list[Pair] = field(default_factory=list)
    metrics: dict[str, Any] = field(default_factory=dict)
    recommendation: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"metrics": self.metrics, "recommendation": self.recommendation,
                "warnings": self.warnings,
                "pairs": [{"query": p.query, "real": p.real, "estimate": p.estimate,
                           "matched_query": p.matched_query,
                           "ratio": round(p.ratio, 3) if p.ratio is not None else None}
                          for p in self.pairs]}


def _read_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [dict(row) for row in csv.DictReader(f)]


def _int(value: str | None) -> int | None:
    raw = (value or "").strip().replace(" ", "").replace("\u00a0", "")
    if not raw:
        return None
    try:
        parsed = int(float(raw))
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


def load_ground_truth(path: Path) -> list[dict[str, Any]]:
    """Real Wordstat volumes. Rows without a volume are ignored (template placeholders)."""
    out: list[dict[str, Any]] = []
    for row in _read_rows(path):
        query = (row.get("query") or "").strip()
        volume = _int(row.get("monthly_volume"))
        if not query or volume is None:
            continue
        out.append({"query": query, "monthly_volume": volume,
                    "region": (row.get("region") or "ru").strip() or "ru",
                    "match": (row.get("match") or "broad").strip() or "broad",
                    "source": (row.get("source") or "wordstat_manual").strip() or "wordstat_manual"})
    return out


def load_estimates(path: Path) -> dict[str, int]:
    """Only LLM estimates from auto.csv, keyed by normalised query."""
    out: dict[str, int] = {}
    for row in _read_rows(path):
        if not is_estimate_source(row.get("source")):
            continue
        query = normalize_query(row.get("query") or "")
        volume = _int(row.get("monthly_volume"))
        if not query or volume is None:
            continue
        out[query] = max(out.get(query, 0), volume)
    return out


def load_estimate_heads(path: Path) -> dict[str, int]:
    """Natural `head_query` phrases from auto.csv — better Wordstat candidates than a heuristic."""
    out: dict[str, int] = {}
    for row in _read_rows(path):
        if not is_estimate_source(row.get("source")):
            continue
        query = (row.get("head_query") or row.get("query") or "").strip()
        volume = _int(row.get("monthly_volume"))
        if not query or volume is None:
            continue
        key = normalize_query(query)
        out[key] = max(out.get(key, 0), volume)
    return out


def match_estimate(truth_query: str, estimates: dict[str, int]) -> tuple[str, int] | None:
    key = normalize_query(truth_query)
    if key in estimates:
        return key, estimates[key]
    candidates = [(q, v) for q, v in estimates.items() if query_matches(q, truth_query)]
    if not candidates:
        return None
    return max(candidates, key=lambda item: item[1])


def build_pairs(truth: list[dict[str, Any]], estimates: dict[str, int]) -> list[Pair]:
    pairs: list[Pair] = []
    for row in truth:
        hit = match_estimate(row["query"], estimates)
        pairs.append(Pair(query=row["query"], real=row["monthly_volume"],
                          estimate=hit[1] if hit else None,
                          matched_query=hit[0] if hit else None))
    return pairs


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * pct / 100
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _factor(volume: int) -> float:
    """Same log scale as demand_score (max reference 10 000)."""
    return min(5.0, math.log1p(max(0, volume)) / math.log1p(10_000) * 5.0)


def compute_metrics(pairs: list[Pair]) -> dict[str, Any]:
    matched = [p for p in pairs if p.estimate is not None]
    ratios = [p.ratio for p in matched if p.ratio is not None]
    pct_errors = [p.pct_error for p in matched if p.pct_error is not None]
    log_errors = [p.log_error for p in matched if p.log_error is not None]
    return {
        "samples": len(pairs),
        "matched": len(matched),
        "unmatched": len(pairs) - len(matched),
        "median_ratio_real_to_estimate": round(median(ratios), 3) if ratios else None,
        "geomean_ratio": round(math.exp(sum(math.log(r) for r in ratios) / len(ratios)), 3)
        if ratios else None,
        "mae": round(sum(p.abs_error for p in matched if p.abs_error is not None) / len(matched), 1)
        if matched else None,
        "median_ape": round(median(pct_errors), 3) if pct_errors else None,
        "log_rmse": round(math.sqrt(sum(e * e for e in log_errors) / len(log_errors)), 3)
        if log_errors else None,
        "overestimated": sum(1 for r in ratios if r < 1),
        "underestimated": sum(1 for r in ratios if r > 1),
    }


def recommend_discount(pairs: list[Pair], *, floor: float = 0.1, ceiling: float = 1.0) -> dict[str, Any]:
    matched = [p for p in pairs if p.estimate and p.real > 0]
    ratios = [p.real / p.estimate for p in matched]
    if not ratios:
        return {"recommended": None, "reason": "нет сопоставленных строк с оценкой"}
    est_f = [_factor(p.estimate or 0) for p in matched]
    real_f = [_factor(p.real) for p in matched]
    denominator = sum(value * value for value in est_f)
    least_squares = sum(e * r for e, r in zip(est_f, real_f, strict=True)) / denominator \
        if denominator else 0.0
    candidates = {
        "least_squares": round(least_squares, 3),
        "median_ratio": round(median(ratios), 3),
        "conservative_p25": round(_percentile(ratios, 25), 3),
    }
    recommended = max(floor, min(ceiling, min(candidates.values())))
    return {**candidates, "recommended": round(recommended, 2),
            "note": "рекомендация не повышает discount выше 1.0: оценки не должны усиливать сигнал"}


def calibrate(truth_path: Path, estimates: dict[str, int], *, min_samples: int = 5) -> Calibration:
    truth = load_ground_truth(truth_path)
    pairs = build_pairs(truth, estimates)
    metrics = compute_metrics(pairs)
    recommendation = recommend_discount(pairs)
    warnings: list[str] = []
    if not truth:
        warnings.append(f"в {truth_path} нет строк с monthly_volume — заполните эталон")
    if metrics["matched"] < min_samples:
        warnings.append(f"сопоставлено {metrics['matched']} из {min_samples} нужных: discount пока не применяйте")
        recommendation["recommended"] = None
    if metrics["samples"] and metrics["unmatched"]:
        warnings.append(f"не сопоставлено строк: {metrics['unmatched']} — проверьте формулировки запросов")
    return Calibration(pairs=pairs, metrics=metrics, recommendation=recommendation, warnings=warnings)


def init_ground_truth(path: Path, estimates: dict[str, int], *, limit: int = 10) -> tuple[int, int]:
    """Create/merge a template with distinct short head queries, most significant first."""
    existing = _read_rows(path)
    known = {normalize_query(row.get("query") or "") for row in existing}
    ranked = sorted(estimates.items(), key=lambda item: item[1], reverse=True)
    added = 0
    for query, _volume in ranked:
        key = normalize_query(query)
        if not key or key in known:
            continue
        existing.append({"query": query, "monthly_volume": "", "region": "ru", "match": "broad",
                         "checked_at": "", "source": "wordstat_manual"})
        known.add(key)
        added += 1
        if added >= limit:
            break
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=TRUTH_COLUMNS)
        writer.writeheader()
        writer.writerows(existing)
    return added, len(existing)


def render_report(calibration: Calibration, *, truth_path: Path, current_discount: float | None = None) -> str:
    metrics = calibration.metrics
    rec = calibration.recommendation
    lines = [
        "# Калибровка LLM-оценок спроса",
        "",
        f"Эталон: `{truth_path}`",
        "",
        "## Метрики",
        "",
        f"- строк: {metrics.get('samples', 0)}, сопоставлено: {metrics.get('matched', 0)}, "
        f"не сопоставлено: {metrics.get('unmatched', 0)}",
        f"- медианное отношение реального к оценке: {metrics.get('median_ratio_real_to_estimate')}",
        f"- геометрическое среднее отношения: {metrics.get('geomean_ratio')}",
        f"- MAE: {metrics.get('mae')}, медианная APE: {metrics.get('median_ape')}, "
        f"log RMSE: {metrics.get('log_rmse')}",
        f"- завышено: {metrics.get('overestimated', 0)}, занижено: {metrics.get('underestimated', 0)}",
        "",
        "## Рекомендация",
        "",
        f"- least squares: {rec.get('least_squares')}",
        f"- медианное отношение: {rec.get('median_ratio')}",
        f"- консервативный p25: {rec.get('conservative_p25')}",
        f"- **рекомендуемый `scoring.estimate_discount`: {rec.get('recommended')}**",
    ]
    if current_discount is not None:
        lines.append(f"- текущий в конфиге: {current_discount}")
    if calibration.warnings:
        lines += ["", "## Предупреждения", ""] + [f"- {w}" for w in calibration.warnings]
    lines += ["", "## Пары", "", "| Запрос | Реальное | Оценка | Отношение | Строка auto.csv |",
              "|---|---:|---:|---:|---|"]
    for p in calibration.pairs:
        ratio = f"{p.ratio:.2f}" if p.ratio is not None else "—"
        lines.append(f"| {p.query} | {p.real} | {p.estimate if p.estimate is not None else '—'} | "
                     f"{ratio} | {p.matched_query or '—'} |")
    lines += ["", "Оценки не переписывают YAML автоматически: впишите рекомендацию в "
                  "`scoring.estimate_discount` и перескорите карточки.", ""]
    return "\n".join(lines)
