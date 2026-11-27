"""CSV enrichment templates: merge without losing filled data, providers read them."""

from __future__ import annotations

import csv

from painminer.config import CompetitorsConfig, WordstatConfig
from painminer.enrich.competitors import CsvProvider as CompetitorsCsv
from painminer.enrich.template import (
    covered_queries,
    merge_competitors_template,
    merge_wordstat_template,
)
from painminer.enrich.wordstat import CsvProvider as WordstatCsv


def _rows(path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8-sig") as f:
        return [dict(r) for r in csv.DictReader(f)]


def test_wordstat_template_merges_and_keeps_volumes(tmp_path) -> None:
    path = tmp_path / "queries.csv"
    path.write_text("query,monthly_volume\nстарый запрос,1200\n", encoding="utf-8")

    assert merge_wordstat_template(path, ["старый запрос", "новый запрос"]) == (1, 2)
    assert _rows(path) == [
        {"query": "старый запрос", "monthly_volume": "1200"},
        {"query": "новый запрос", "monthly_volume": ""},
    ]
    # Idempotent: a second merge adds nothing.
    assert merge_wordstat_template(path, ["старый запрос", "новый запрос"]) == (0, 2)


def test_competitors_template_merges_without_duplicating_queries(tmp_path) -> None:
    path = tmp_path / "queries.csv"
    path.write_text("query,name,url,price_rub,weakness\nq1,Конкурент,https://x,990,медленно\n", encoding="utf-8")

    assert merge_competitors_template(path, ["q1", "q2"]) == (1, 2)
    rows = _rows(path)
    assert rows[0]["name"] == "Конкурент"
    assert rows[1] == {"query": "q2", "name": "", "url": "", "price_rub": "", "weakness": ""}


def test_covered_queries_reads_every_csv(tmp_path) -> None:
    (tmp_path / "a.csv").write_text("query,monthly_volume\nq1,100\nq2,\n", encoding="utf-8")
    (tmp_path / "b.csv").write_text("query,monthly_volume\nq3,300\n", encoding="utf-8")
    assert covered_queries(tmp_path, "monthly_volume") == {"q1", "q3"}


def test_csv_providers_read_generated_files(tmp_path) -> None:
    wordstat_dir, competitors_dir = tmp_path / "wordstat", tmp_path / "competitors"

    merge_wordstat_template(wordstat_dir / "queries.csv", ["запрос"])
    rows = _rows(wordstat_dir / "queries.csv")
    rows[0]["monthly_volume"] = "1500"
    with (wordstat_dir / "queries.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["query", "monthly_volume"])
        writer.writeheader()
        writer.writerows(rows)

    wordstat = WordstatCsv(WordstatConfig(provider="csv", csv_dir=str(wordstat_dir)))
    assert wordstat.lookup(["запрос"])["запрос"].monthly_volume == 1500

    merge_competitors_template(competitors_dir / "queries.csv", ["запрос"])
    comp_rows = _rows(competitors_dir / "queries.csv")
    comp_rows[0] |= {"name": "Сервис", "price_rub": "490"}
    with (competitors_dir / "queries.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["query", "name", "url", "price_rub", "weakness"])
        writer.writeheader()
        writer.writerows(comp_rows)

    competitors = CompetitorsCsv(CompetitorsConfig(provider="csv", csv_dir=str(competitors_dir)))
    assert [(c.name, c.price_rub) for c in competitors.lookup(["запрос"])] == [("Сервис", 490)]
