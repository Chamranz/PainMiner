from types import SimpleNamespace

import pytest

from painminer.farm.config import FarmConfig, ServiceConfig
from painminer.spec.brief import _acceptance_tests, _direct_keys, render_brief, slugify


def payload(**overrides):
    base = {
        "summary": "Штрафы приходят без уведомлений", "segment": "seller_active",
        "job": "оспорить штраф", "obstacles": ["нет уведомлений"], "workarounds": ["вручную"],
        "mvp_hypothesis": "калькулятор штрафа по габаритам",
        "search_queries": ["штраф wildberries", "оспорить штраф wb"],
        "price_hypothesis_rub": 990, "stoppers": [],
        "economics": {"expected_monthly_revenue_rub": 12000, "cac_ceiling_rub": 300,
                      "assumptions": {"ctr": 0.03, "paid_conversion": 0.02}},
        "evidence": [{"document_id": 1, "source": "telegram_web", "url": "https://t.me/x/1",
                      "quote": "WB выставил штраф за габариты"}],
    }
    base.update(overrides)
    return base


def test_slugify_transliterates_and_limits():
    assert slugify("Штрафы WB за габариты") == "shtrafy-wb-za-gabarity"
    assert slugify("") == "service"
    assert len(slugify("очень длинное название " * 10)) <= 50


def test_direct_keys_are_enough():
    keys = _direct_keys(payload(), "Штрафы WB")
    assert len(keys) >= 10
    assert "штраф wildberries" in keys


def test_render_brief_contains_contract_and_kill_criteria():
    card = SimpleNamespace(id="pain_2026_11_0001", title="Штрафы WB", price_hypothesis_rub=990,
                           payload=payload())
    cluster = SimpleNamespace(id=1)
    text = render_brief(card, cluster, payload(), farm=FarmConfig(), svc=ServiceConfig(slug="wb-fines"),
                        slug="wb-fines")
    assert "## Контракт фермы" in text
    assert "farm_funnel_events_total" in text
    assert "Критерии keep/kill" in text
    assert "Приёмочные тесты" in text
    assert "WB выставил штраф" in text


def test_render_brief_adds_business_logic_premortem_and_price_ladder():
    card = SimpleNamespace(id="p1", title="Штрафы WB", price_hypothesis_rub=990, payload=payload(
        trigger="после отмены заказа", who_pays="селлер из бюджета на аналитику",
        input="CSV выгрузки заказов", output="сумма удержаний",
        why_not_free="Excel не знает тарифов", wedge="учитывает новые тарифы",
        first_channel="чат селлеров в Telegram", kill_signal="меньше 5% загрузок",
    ))
    text = render_brief(card, SimpleNamespace(id=1), card.payload, farm=FarmConfig(),
                        svc=ServiceConfig(slug="wb-fines"), slug="wb-fines")
    assert "## Бизнес-логика" in text
    assert "**Когда болит:** после отмены заказа" in text
    assert "**Первые 10 клиентов:** чат селлеров" in text
    assert "## Пре-мортем" in text
    assert "Проверяемый провал: меньше 5% загрузок" in text
    assert "Лестница цен" in text
    assert "Буллет 3 (из цитаты)" in text


def test_render_brief_refuses_blocking_stoppers():
    card = SimpleNamespace(id="p1", title="Медицина", price_hypothesis_rub=990,
                           payload=payload(stoppers=[{"code": "medical", "reason": "медицина"}]))
    with pytest.raises(ValueError):
        render_brief(card, SimpleNamespace(id=1), card.payload, farm=FarmConfig(),
                     svc=ServiceConfig(slug="x"), slug="x")


def test_acceptance_tests_cover_funnel():
    tests = _acceptance_tests("svc", 490)
    assert len(tests) >= 8
    assert any("visit" in t for t in tests)
    assert any("paid" in t for t in tests)
