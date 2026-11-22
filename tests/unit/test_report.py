from types import SimpleNamespace

from painminer.report.builder import format_card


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
