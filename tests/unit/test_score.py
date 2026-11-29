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
    wedge_score,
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


def test_money_b2b_only_is_not_max():
    # Regression: `b2b_part = 5.0` inside `max()` made one B2B document a perfect score.
    money = MoneySignals(b2b_docs=2, evidence_ids=[1])
    assert money_score(money).score <= 1.0


def test_money_paid_competitors_are_willingness_to_pay():
    money = MoneySignals(b2b_docs=1, evidence_ids=[1])
    competitors = [Competitor("A", price_rub=990), Competitor("B", price_rub=1990)]
    assert money_score(money, competitors).score >= 3.0


def test_money_losses_are_risk_not_price():
    money = MoneySignals(losses_rub=[50_000], evidence_ids=[1])
    score = money_score(money)
    assert score.score <= 1.0
    assert "ценовых сигналов 0" in score.notes


def test_recurrence_same_source_type_is_capped():
    now = datetime.now(UTC)
    same_type = recurrence_score(5, ["telegram_web", "telegram_web"], now, [1], now)
    assert same_type.score <= 3.0


def test_recurrence_distinct_source_types_are_stronger():
    now = datetime.now(UTC)
    same = recurrence_score(6, ["kwork", "fl_ru"], now, [1], now)  # both freelance
    diverse = recurrence_score(6, ["kwork", "telegram_web", "habr_qna"], now, [1], now)
    assert diverse.score > same.score


def test_wedge_without_data_is_zero():
    assert wedge_score({}, [], [1]).score == 0


def test_wedge_uses_competitor_weakness_and_trigger():
    payload = {"trigger": "после отмены заказа", "wedge": "учитывает новые тарифы"}
    competitors = [Competitor("A", weakness="не знает тарифов", source="csv")]
    assert wedge_score(payload, competitors, [1]).score >= 2.0


def test_buildability_caps_unstructured_idea():
    loose = buildability_score({"mvp_hypothesis": "калькулятор"}, [1], spec_ok=False)
    structured = buildability_score({"mvp_hypothesis": "калькулятор", "pricing_model": "one_time"},
                                    [1], spec_ok=True)
    assert loose.score <= 2.5
    assert structured.score > loose.score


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


def test_economics_below_infra_is_small_but_positive():
    # 128 searches/month at 990 ₽ does not cover the 300 ₽ infra floor, but the
    # factor must not be a structural zero: that would cap every idea at 0.85.
    score, _ = economics_score(990, 128, ScoringAssumptions(), 990, 100)
    assert 0 < score.score <= 1.0
    assert "не покрывает инфраструктуру" in score.notes


def test_economics_breakdown_has_assumptions():
    eco = economics_breakdown(1000, 5000, ScoringAssumptions(), 490)
    assert eco["expected_monthly_revenue_rub"] > 0
    assert eco["cac_ceiling_rub"] is not None
    assert "assumptions" in eco


def test_stoppers_block_medical_and_bypass():
    stoppers = check_stoppers(["нужен сервис для медицинской клиники", "обход капчи и накрутка"])
    codes = {s.code for s in stoppers}
    assert {"medical", "bypass"} & codes
    assert any(s.blocking for s in stoppers)


def test_stoppers_do_not_match_seller_pains():
    # These were false positives of the old substring regexes (кредит/страхов/инвест/суд).
    texts = [
        "аккредитация на маркетплейсе не проходит",
        "страховка товара при доставке не покрывает ущерб",
        "инвестиции в закупку товара не окупаются",
        "судьба заказа неизвестна",
        "калькулятор упущенной выгоды и стоимости обслуживания кредита",
        "ипотека продавца выросла после смены ставки",
    ]
    assert check_stoppers(texts) == []


def test_stoppers_still_block_financial_products():
    codes = {s.code for s in check_stoppers(["сервис подбора кредитов и кредитный брокер"])}
    assert "finance" in codes
    codes = {s.code for s in check_stoppers(["ипотечный брокер для самозанятых"])}
    assert "finance" in codes


def test_stoppers_drop_stale_rule_codes_on_rescoring():
    stored = [{"code": "medical", "reason": "медицина", "evidence": ""},
              {"code": "medical", "reason": "медицина", "evidence": ""},
              {"code": "llm", "reason": "нужна лицензия", "evidence": ""}]
    stoppers = check_stoppers(["обычный текст"], stored)
    assert [s.code for s in stoppers] == ["llm"]
    assert not any(s.blocking for s in stoppers)
    assert check_stoppers([], [{"code": "llm", "reason": "  "}]) == []


def test_stoppers_recompute_rule_codes_from_current_text():
    stored = [{"code": "medical", "reason": "медицина", "evidence": ""}]
    codes = {s.code for s in check_stoppers(["медицинская клиника"], stored)}
    assert codes == {"medical"}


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
