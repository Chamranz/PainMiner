from datetime import UTC, datetime
from types import SimpleNamespace

from painminer.report.builder import _week_bounds, format_card
from painminer.report.quality import (
    format_missing,
    missing_requirements,
    money_line,
    quality_summary,
)


def test_week_bounds_cover_exactly_one_iso_week():
    start, end = _week_bounds("2026-W48")
    assert start == datetime(2026, 11, 23, tzinfo=UTC)
    assert end == datetime(2026, 11, 30, tzinfo=UTC)
    assert start.weekday() == 0


def card(**overrides):
    base = dict(
        id="pain_2026_11_0001", title="Селлеры не успевают следить за штрафами WB", total=3.8,
        confidence="medium", quota="core", price_hypothesis_rub=990,
        payload={
            "summary": "Штрафы приходят без уведомлений", "segment": "seller_active",
            "job": "оспорить штраф", "mvp_hypothesis": "калькулятор штрафа по габаритам",
            "scores": {"recurrence": 4.0, "money": 3.5, "demand": 0.0, "competition_inv": 0.0,
                       "buildability": 5.0, "niche_fit": 5.0, "economics": 0.0},
            "factor_notes": {"demand": "нет данных Wordstat"},
            "economics": {"expected_monthly_revenue_rub": None, "note": "нет данных о спросе"},
            "evidence": [{"document_id": 1, "source": "telegram_web",
                          "url": "https://t.me/x/1", "quote": "WB выставил штраф за габариты"}],
            "stats": {"size": 7, "unique_authors": 6, "sources": ["telegram_web", "kwork"]},
            "stoppers": [],
        },
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_format_card_contains_economics_and_evidence():
    text = format_card(card(), 1)
    assert "3.80/5" in text
    assert "WB выставил штраф" in text
    assert "нет данных о спросе" in text
    assert "Цена-гипотеза" in text


def test_format_card_shows_stoppers():
    c = card(payload={**card().payload, "stoppers": [{"code": "medical", "reason": "медицина"}]})
    assert "медицина" in format_card(c, 1)


def structured_payload(**overrides):
    base = {
        **card().payload,
        "spec": {"ok": True, "errors": [], "warnings": []},
        "money_signals": {"price_count": 2, "median_price_rub": 1500, "paid_competitors": 1, "losses": 0},
        "trigger": "после отмены заказа", "who_pays": "селлер, из бюджета на аналитику",
        "input": "CSV-выгрузка заказов", "output": "сумма удержаний и шаги претензии",
        "why_not_free": "Excel не знает тарифов площадки", "wedge": "учитывает тарифы после 1 ноября",
        "first_channel": "чат селлеров в Telegram", "kill_signal": "меньше 5% загрузок доходят до результата",
    }
    base.update(overrides)
    return base


def test_format_card_shows_business_idea_and_money():
    c = card(payload=structured_payload())
    text = format_card(c, 1, min_total=3.0)
    assert "**Бизнес-идея:**" in text
    assert "**Когда болит:** после отмены заказа" in text
    assert "**Деньги:** ценовых сигналов 2" in text
    assert "**Не хватает:** —" in text


def test_quality_gate_accepts_structured_card_with_money():
    c = card(payload=structured_payload())
    assert missing_requirements(c, min_total=3.0) == []


def test_quality_gate_explains_what_is_missing():
    c = card(payload={**card().payload, "money_signals": {"price_count": 0, "paid_competitors": 0}})
    missing = missing_requirements(c, min_total=3.0)
    assert "идея не структурирована" in missing
    assert "нет доказательства готовности платить" in missing
    text = format_missing(c, min_total=3.0)
    assert "перезапустите painminer cluster" in text


def test_quality_gate_rejects_low_confidence_and_single_source():
    c = card(confidence="low", payload=structured_payload(
        stats={"size": 4, "unique_authors": 2, "sources": ["telegram_web"]}))
    missing = missing_requirements(c, min_total=3.0)
    assert "мало независимых источников" in missing
    assert "один источник" in missing


def test_quality_summary_counts_structured_and_money():
    cards = [card(payload=structured_payload()),
             card(payload={**card().payload, "scores": {"demand": 2.0},
                           "factor_notes": {"demand": "оценка LLM: максимум 500/мес"}})]
    summary = quality_summary(cards)
    assert summary["cards"] == 2
    assert summary["spec_ok"] == 1
    assert summary["real_money"] == 1
    assert summary["measured_demand"] == 0
    assert summary["evidence_types"] == 2


def test_money_line_reports_evidence():
    line = money_line(structured_payload())
    assert "ценовых сигналов 2" in line
    assert "медиана 1500 ₽" in line
    assert "платных конкурентов 1" in line
