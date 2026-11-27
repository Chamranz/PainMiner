from painminer.schemas import ClusterOut
from painminer.spec.idea import spec_ok, validate_idea

VALID = {
    "title": "Селлеры теряют деньги на отменах заказов WB",
    "summary": "Селлер не понимает, сколько удержат при отмене заказа.",
    "mvp_hypothesis": "Загрузить CSV заказов и получить расчёт удержаний.",
    "trigger": "после отмены заказа на WB",
    "who_pays": "действующий селлер, из бюджета на сервисы аналитики",
    "input": "CSV-выгрузка заказов за месяц",
    "output": "сумма удержаний и три шага претензии",
    "one_action": "загрузить CSV и получить расчёт удержаний",
    "why_not_free": "Excel считает вручную и не знает тарифов площадки",
    "wedge": "учитывает тарифы после 1 ноября",
    "first_channel": "чат селлеров в Telegram, комментарии под постами",
    "pricing_model": "one_time",
    "kill_signal": "меньше 5% загрузок доходят до результата",
}


def test_valid_idea_passes():
    check = validate_idea(VALID)
    assert check.ok, check.errors
    assert check.errors == []


def test_empty_required_field_fails():
    check = validate_idea({**VALID, "input": ""})
    assert not check.ok
    assert any("input" in e for e in check.errors)


def test_dashboard_is_not_a_one_action_mvp():
    check = validate_idea({**VALID, "one_action": "сделать дашборд мониторинга выплат"})
    assert not check.ok
    assert any("one_action" in e for e in check.errors)


def test_monitoring_mvp_hypothesis_fails():
    check = validate_idea({**VALID, "mvp_hypothesis": "автоматический мониторинг личного кабинета"})
    assert not check.ok
    assert any("mvp_hypothesis" in e for e in check.errors)


def test_vague_first_channel_fails():
    check = validate_idea({**VALID, "first_channel": "реклама и соцсети"})
    assert not check.ok
    assert any("first_channel" in e for e in check.errors)


def test_trigger_must_not_repeat_title():
    check = validate_idea({**VALID, "trigger": VALID["title"]})
    assert not check.ok
    assert any("trigger" in e for e in check.errors)


def test_kill_signal_without_threshold_is_a_warning():
    check = validate_idea({**VALID, "kill_signal": "если людям не понравится"})
    assert check.ok
    assert any("kill_signal" in w for w in check.warnings)


def test_output_must_not_repeat_summary():
    check = validate_idea({**VALID, "output": VALID["summary"]})
    assert not check.ok
    assert any("output" in e for e in check.errors)


def test_spec_ok_reads_stored_result():
    assert spec_ok({"spec": {"ok": True}}) is True
    assert spec_ok({"spec_ok": False}) is False
    assert spec_ok({}) is None


def test_cluster_out_accepts_business_idea_fields():
    out = ClusterOut.model_validate(VALID)
    assert out.one_action == VALID["one_action"]
    assert out.pricing_model == "one_time"
    assert out.trigger == VALID["trigger"]
