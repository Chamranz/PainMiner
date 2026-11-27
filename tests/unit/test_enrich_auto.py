"""Automatic enrichment: short-query matching, estimates in auto.csv, scoring discounts."""

from __future__ import annotations

import csv
from pathlib import Path

from painminer.config import CompetitorsConfig, WordstatConfig
from painminer.enrich.auto import merge_competitor_estimates, merge_wordstat_estimates
from painminer.enrich.competitors import Competitor
from painminer.enrich.competitors import CsvProvider as CompetitorsCsv
from painminer.enrich.query import is_estimate_source, lint_queries, query_matches, short_query
from painminer.enrich.wordstat import CsvProvider as WordstatCsv
from painminer.enrich.wordstat import WordstatResult
from painminer.schemas import EnrichCompetitorOut, EnrichWordstatOut
from painminer.score.factors import competition_score, demand_score

LONG = "wildberries задержка выплат что делать"
SHORT = "wildberries задержка выплат"


def _write(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def _read(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [dict(r) for r in csv.DictReader(f)]


def test_short_query_strips_question_words() -> None:
    assert short_query(LONG) == SHORT
    assert short_query("как поднять индекс качества поставки wildberries") == \
        "поднять индекс качества поставки"


def test_query_matches_short_row_to_long_card_query() -> None:
    assert query_matches(SHORT, LONG)
    assert query_matches("штраф wildberries отмена заказа", "штраф wildberries за отмену заказа покупателем")
    # A single token is not a wildcard.
    assert not query_matches("wildberries", LONG)


def test_lint_queries_shortens_questions_and_rejects_single_words() -> None:
    accepted, rejected = lint_queries([LONG, "wildberries", SHORT, "как оспорить штраф wb"])
    assert accepted == [SHORT, "оспорить штраф wb"]
    assert rejected == ["wildberries"]
    # A duplicate head phrase is not sent to Wordstat twice.
    accepted, _ = lint_queries([LONG, "wildberries задержка выплат за неделю"])
    assert accepted == [SHORT]


def test_wordstat_csv_matches_short_row(tmp_path: Path) -> None:
    path = tmp_path / "queries.csv"
    _write(path, ["query", "monthly_volume"], [{"query": SHORT, "monthly_volume": "1200"}])
    provider = WordstatCsv(WordstatConfig(provider="csv", csv_dir=str(tmp_path)))
    result = provider.lookup([LONG])[LONG]
    assert result.monthly_volume == 1200
    assert result.source == "csv"


def test_manual_row_wins_tie_but_not_a_stronger_estimate(tmp_path: Path) -> None:
    _write(tmp_path / "auto.csv", ["query", "monthly_volume", "source"],
           [{"query": LONG, "monthly_volume": "900", "source": "llm_estimate"},
            {"query": SHORT, "monthly_volume": "1200", "source": "llm_estimate"}])
    _write(tmp_path / "queries.csv", ["query", "monthly_volume"],
           [{"query": LONG, "monthly_volume": "3"}])
    provider = WordstatCsv(WordstatConfig(provider="csv", csv_dir=str(tmp_path)))
    assert provider.lookup([LONG])[LONG].monthly_volume == 1200


def test_merge_wordstat_does_not_overwrite_manual(tmp_path: Path) -> None:
    path = tmp_path / "auto.csv"
    _write(path, ["query", "monthly_volume"], [{"query": LONG, "monthly_volume": "3"}])
    written = merge_wordstat_estimates(path, [EnrichWordstatOut(query=LONG, head_query=SHORT,
                                                               monthly_volume=1500, confidence="medium")])
    rows = _read(path)
    manual = [r for r in rows if r["query"] == LONG][0]
    assert manual["monthly_volume"] == "3"
    # The short head phrase is written as a separate row and is usable by matching.
    head = [r for r in rows if r["query"] == SHORT][0]
    assert head["monthly_volume"] == "1500" and head["source"] == "llm_estimate"
    assert written == 1


def test_merge_competitors_keeps_manual_rows(tmp_path: Path) -> None:
    path = tmp_path / "auto.csv"
    _write(path, ["query", "name", "price_rub"], [{"query": LONG, "name": "MPSTATS", "price_rub": "4900"}])
    merge_competitor_estimates(path, [
        EnrichCompetitorOut(query=LONG, name="MPSTATS", price_rub=990),
        EnrichCompetitorOut(query=LONG, name="Юрист по маркетплейсам", price_rub=15000),
    ])
    rows = {(r["query"], r["name"]): r for r in _read(path)}
    assert rows[(LONG, "MPSTATS")]["price_rub"] == "4900"
    assert rows[(LONG, "Юрист по маркетплейсам")]["source"] == "llm_estimate"


def test_competitors_csv_matches_short_row(tmp_path: Path) -> None:
    _write(tmp_path / "queries.csv", ["query", "name", "url", "price_rub", "weakness"],
           [{"query": SHORT, "name": "Сервис", "url": "", "price_rub": "990", "weakness": ""}])
    provider = CompetitorsCsv(CompetitorsConfig(provider="csv", csv_dir=str(tmp_path)))
    found = provider.lookup([LONG])
    assert [(c.name, c.price_rub) for c in found] == [("Сервис", 990)]


def test_estimated_demand_is_discounted_and_can_beat_manual_zero() -> None:
    results = [WordstatResult(LONG, 3, "csv", "csv"),
               WordstatResult(SHORT, 2000, "csv", "llm_estimate")]
    score = demand_score(results, 100, estimate_discount=0.6)
    assert score.score > 0
    assert "оценка LLM" in score.notes


def test_estimated_competition_is_discounted() -> None:
    measured = competition_score([Competitor("a", price_rub=990, source="csv")])
    estimated = competition_score([Competitor("a", price_rub=990, source="llm_estimate")], 0.6)
    assert abs(estimated.score - measured.score * 0.6) < 1e-9
    assert is_estimate_source("llm_estimate")


def test_competition_is_averaged_per_query_not_per_card() -> None:
    competitors = [Competitor(f"a{i}", source="csv", query="q1") for i in range(2)]
    competitors += [Competitor(f"b{i}", source="csv", query="q2") for i in range(2)]
    # 2 rivals on each of 2 queries -> 5-2 = 3, not 5-4 = 1.
    assert competition_score(competitors).score == 3
