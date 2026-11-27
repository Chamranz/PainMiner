"""Calibration of LLM demand estimates against a small Wordstat ground-truth set."""

from __future__ import annotations

import csv
from pathlib import Path

from painminer.enrich.calibrate import (
    build_pairs,
    calibrate,
    init_ground_truth,
    load_estimates,
    load_ground_truth,
    match_estimate,
    recommend_discount,
    render_report,
)


def _write(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _truth(path: Path, rows: list[tuple[str, str]]) -> Path:
    _write(path, ["query", "monthly_volume", "region", "match", "checked_at", "source"],
           [{"query": q, "monthly_volume": v, "region": "ru", "match": "broad",
             "checked_at": "", "source": "wordstat_manual"} for q, v in rows])
    return path


def _auto(path: Path, rows: list[tuple[str, str]]) -> Path:
    _write(path, ["query", "monthly_volume", "head_query", "source", "confidence", "basis"],
           [{"query": q, "monthly_volume": v, "head_query": q, "source": "llm_estimate",
             "confidence": "medium", "basis": ""} for q, v in rows])
    return path


def test_perfect_estimates_recommend_full_discount(tmp_path: Path) -> None:
    truth = _truth(tmp_path / "ground_truth.csv", [("a b", "1200"), ("c d", "800"), ("e f", "2500")])
    estimates = load_estimates(_auto(tmp_path / "auto.csv",
                                     [("a b", "1200"), ("c d", "800"), ("e f", "2500")]))
    cal = calibrate(truth, estimates, min_samples=3)
    assert cal.metrics["matched"] == 3
    assert cal.recommendation["recommended"] == 1.0


def test_twofold_overestimate_recommends_conservative_half(tmp_path: Path) -> None:
    truth = _truth(tmp_path / "ground_truth.csv", [("a b", "600"), ("c d", "400")])
    estimates = load_estimates(_auto(tmp_path / "auto.csv", [("a b", "1200"), ("c d", "800")]))
    cal = calibrate(truth, estimates, min_samples=2)
    assert cal.metrics["median_ratio_real_to_estimate"] == 0.5
    assert cal.recommendation["recommended"] == 0.5
    assert cal.metrics["overestimated"] == 2


def test_short_head_estimate_matches_long_truth_query(tmp_path: Path) -> None:
    truth = _truth(tmp_path / "ground_truth.csv", [("wildberries задержка выплат что делать", "1000")])
    estimates = load_estimates(_auto(tmp_path / "auto.csv", [("wildberries задержка выплат", "1200")]))
    hit = match_estimate("wildberries задержка выплат что делать", estimates)
    assert hit == ("wildberries задержка выплат", 1200)
    cal = calibrate(truth, estimates, min_samples=1)
    assert cal.pairs[0].matched_query == "wildberries задержка выплат"
    assert round(cal.pairs[0].ratio, 3) == 0.833


def test_unmatched_truth_rows_are_reported(tmp_path: Path) -> None:
    truth = _truth(tmp_path / "ground_truth.csv", [("a b", "100"), ("совсем другой запрос", "200")])
    estimates = load_estimates(_auto(tmp_path / "auto.csv", [("a b", "100")]))
    cal = calibrate(truth, estimates, min_samples=2)
    assert cal.metrics["matched"] == 1
    assert cal.metrics["unmatched"] == 1
    assert cal.recommendation["recommended"] is None
    assert any("не сопоставлено" in w for w in cal.warnings)


def test_empty_ground_truth_is_not_an_error(tmp_path: Path) -> None:
    truth = _truth(tmp_path / "ground_truth.csv", [])
    cal = calibrate(truth, {"a b": 100}, min_samples=5)
    assert cal.metrics["samples"] == 0
    assert cal.recommendation["recommended"] is None
    assert any("нет строк" in w for w in cal.warnings)


def test_init_ground_truth_creates_placeholders_once(tmp_path: Path) -> None:
    path = tmp_path / "ground_truth.csv"
    estimates = {"a b": 2500, "c d": 1200, "e f": 800}
    added, total = init_ground_truth(path, estimates, limit=2)
    assert (added, total) == (2, 2)
    rows = list(csv.DictReader(path.open(newline="", encoding="utf-8-sig")))
    assert [r["query"] for r in rows] == ["a b", "c d"]
    assert all(r["monthly_volume"] == "" for r in rows)
    assert init_ground_truth(path, estimates, limit=2) == (1, 3)
    assert init_ground_truth(path, estimates, limit=2) == (0, 3)


def test_load_ground_truth_ignores_placeholders(tmp_path: Path) -> None:
    path = _truth(tmp_path / "ground_truth.csv", [("a b", ""), ("c d", "500")])
    rows = load_ground_truth(path)
    assert [r["query"] for r in rows] == ["c d"]


def test_recommend_discount_never_boosts_estimates() -> None:
    truth = [{"query": "a b", "monthly_volume": 5000}]
    estimates = {"a b": 100}
    pairs = build_pairs(truth, estimates)
    assert recommend_discount(pairs)["recommended"] == 1.0


def test_report_contains_pairs_and_recommendation(tmp_path: Path) -> None:
    truth = _truth(tmp_path / "ground_truth.csv", [("a b", "600")])
    estimates = load_estimates(_auto(tmp_path / "auto.csv", [("a b", "1200")]))
    cal = calibrate(truth, estimates, min_samples=1)
    report = render_report(cal, truth_path=truth, current_discount=0.6)
    assert "Калибровка" in report
    assert "| a b | 600 | 1200 | 0.50 | a b |" in report
    assert "текущий в конфиге: 0.6" in report
