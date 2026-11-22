from datetime import UTC, datetime, timedelta

from painminer.config import ScoringAssumptions, ScoringConfig
from painminer.enrich.competitors import Competitor
from painminer.enrich.money import MoneySignals
from painminer.enrich.wordstat import WordstatResult
from painminer.score.evidence import EvidenceCheck
from painminer.score.factors import (
    buildability_score,
    competition_score,
    demand_score,
    economics_breakdown,
    economics_score,
    money_score,
    niche_fit_score,
    recurrence_score,
)
from painminer.score.scoring import score_card
from painminer.score.stoppers import check_stoppers


def test_recurrence_grows_with_authors_and_sources():
    now = datetime.now(UTC)
    low = recurrence_score(1, ["kwork"], now, [1], now)
    high = recurrence_score(12, ["kwork", "telegram_web"], now - timedelta(days=1), [1, 2], now)
    assert high.score > low.score
    assert 0 <= high.score <= 5


def test_money_score_uses_median_and_b2b():
    money = MoneySignals(freelance_prices=[1500, 2500], b2b_docs=2, evidence_ids=[1, 2],
                         median_price_rub=2000, median_money_rub=2000)
    score = money_score(money)
    assert score.score >= 3
    assert score.evidence_ids == [1, 2]


def test_demand_without_data_is_zero():
    score = demand_score([], 100)
    assert score.score == 0 and "нет данных" in score.notes


def test_demand_below_threshold_is_zero():
    score = demand_score([WordstatResult("q", 50, "csv")], 100)
    assert score.score == 0


def test_competition_inverse():
    score = competition_score([Competitor("a", price_rub=990), Competitor("b", price_rub=1990),
                               Competitor("c")])
    assert score.score == 2  # 5 - 2 paid - 1 free


def test_buildability_penalizes_integrations_and_licenses():
    simple = buildability_score({"mvp_hypothesis": "калькулятор юнит-экономики"}, [1])
    hard = buildability_score({"mvp_hypothesis": "интеграция с 1С и закрытым кабинетом, лицензия"}, [1])
    assert simple.score > hard.score


def test_buildability_penalizes_monitoring_of_closed_cabinet():
    monitoring = buildability_score(
        {"mvp_hypothesis": "автоматический мониторинг личного кабинета Wildberries"}, [1])
    assert monitoring.score <= 1.5
    assert "self-contained" in monitoring.notes


def test_niche_fit_core_segment():
    assert niche_fit_score("seller_active", "core", [1]).score == 5
    assert niche_fit_score("consumer", "explore", [1]).score == 0


def test_economics_without_demand_is_zero():
    score, eco = economics_score(490, None, ScoringAssumptions(), 490, 100)
    assert score.score == 0 and eco["expected_monthly_revenue_rub"] is None


def test_economics_breakdown_has_assumptions():
    eco = economics_breakdown(1000, 5000, ScoringAssumptions(), 490)
    assert eco["expected_monthly_revenue_rub"] > 0
    assert eco["cac_ceiling_rub"] is not None
    assert "assumptions" in eco


def test_stoppers_block_medical_and_gray():
    stoppers = check_stoppers(["нужен сервис для медицинской клиники", "обход капчи и накрутка"])
    codes = {s.code for s in stoppers}
    assert {"medical", "bypass", "gray"} & codes
    assert any(s.blocking for s in stoppers)


def test_score_card_evidence_gate_zeroes_everything():
    payload = {"title": "Штрафы WB", "summary": "селлеры не успевают", "segment": "seller_active",
               "quota": "core", "mvp_hypothesis": "калькулятор штрафов", "price_hypothesis_rub": 990}
    meta = {"unique_authors": 12, "sources": ["kwork", "telegram_web"],
            "last_seen": datetime.now(UTC).isoformat(), "quota": "core"}
    money = MoneySignals(freelance_prices=[1500], b2b_docs=2, evidence_ids=[1], median_price_rub=1500)
    wordstat = [WordstatResult("штрафы wb", 5000, "csv")]
    competitors = [Competitor("Конкурент", price_rub=990)]
    result = score_card(payload=payload, cluster_meta=meta, money=money, wordstat=wordstat,
                        competitors=competitors, evidence_ids=[1], cfg=ScoringConfig(),
                        evidence_check=EvidenceCheck(False, ["bad quote"]))
    assert result.total == 0
    assert all(v == 0 for v in result.scores.values())


def test_score_card_rejects_unrealistic_price():
    payload = {"title": "Штрафы WB", "summary": "селлеры не успевают", "segment": "seller_active",
               "quota": "core", "mvp_hypothesis": "калькулятор штрафов", "price_hypothesis_rub": 200_000}
    meta = {"unique_authors": 12, "sources": ["kwork", "telegram_web"],
            "last_seen": datetime.now(UTC).isoformat(), "quota": "core"}
    money = MoneySignals(freelance_prices=[], b2b_docs=2, evidence_ids=[1], median_money_rub=200_000)
    result = score_card(payload=payload, cluster_meta=meta, money=money, wordstat=[],
                        competitors=[], evidence_ids=[1], cfg=ScoringConfig(),
                        evidence_check=EvidenceCheck(True))
    assert result.price_hypothesis_rub == ScoringConfig().default_price_rub


def test_score_card_with_evidence_has_positive_total():
    payload = {"title": "Штрафы WB", "summary": "селлеры не успевают", "segment": "seller_active",
               "quota": "core", "mvp_hypothesis": "калькулятор штрафов", "price_hypothesis_rub": 990}
    meta = {"unique_authors": 12, "sources": ["kwork", "telegram_web"],
            "last_seen": datetime.now(UTC).isoformat(), "quota": "core"}
    money = MoneySignals(freelance_prices=[1500], b2b_docs=2, evidence_ids=[1], median_price_rub=1500)
    wordstat = [WordstatResult("штрафы wb", 5000, "csv")]
    competitors = [Competitor("Конкурент", price_rub=990)]
    result = score_card(payload=payload, cluster_meta=meta, money=money, wordstat=wordstat,
                        competitors=competitors, evidence_ids=[1], cfg=ScoringConfig(),
                        evidence_check=EvidenceCheck(True))
    assert result.total > 0
    assert result.confidence in ("medium", "high")
    assert result.price_hypothesis_rub == 990
    assert result.economics["expected_monthly_revenue_rub"] > 0
