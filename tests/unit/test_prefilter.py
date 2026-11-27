from painminer.prefilter import HeuristicScorer, SimHashIndex, hamming, simhash64
from painminer.prefilter.simhash import to_signed, to_unsigned


def test_pain_texts_pass_noise_rejected(cfg):
    score = HeuristicScorer(cfg.prefilter)
    assert score("Когда уже начнутся выплаты в срок? Задержка третью неделю", kind="comment").label == "pass"
    assert score("WB выставил штраф за габариты, как оспорить?", kind="question").label == "pass"
    assert score("Каждый день вручную сверяю остатки в таблице, трачу 2 часа", kind="post").label == "pass"
    assert score("Розыгрыш! Подписывайтесь и получайте промокод на скидку", kind="post").label == "reject"
    assert score("ок", kind="comment").reasons == ["too_short"]


def test_freelance_kind_markers(cfg):
    score = HeuristicScorer(cfg.prefilter)
    automation = score("Нужен скрипт: выгрузка остатков Ozon в Google таблицу и расчёт поставок",
                       title="Автоматизация отчёта", kind="freelance_order")
    creative = score("Нужен логотип для кофейни, 3 варианта", title="Создать логотип", kind="freelance_order")
    assert automation.label == "pass" and creative.label == "reject"


def test_non_russian_rejected(cfg):
    v = HeuristicScorer(cfg.prefilter)("How do I fix this error? Nothing works", kind="question", lang="other")
    assert v.label == "reject" and v.reasons == ["lang:other"]


def test_latin_heavy_russian_text_kept(cfg):
    """1C/OData questions are Latin-heavy but Russian: the language gate must not drop them."""
    text = ("Делаю интеграцию с 1с через OData. Есть регистр AccountingRegister_Хозрасчетный/"
            "RecordsWithExtDimensions, возвращает odata.metadata и value, но поиск по текстовому полю не работает.")
    v = HeuristicScorer(cfg.prefilter)(text, kind="question", lang="other")
    assert "lang:other" not in v.reasons


def test_simhash_near_duplicates():
    a = "Подскажите, WB выставил штраф за несоответствие габаритов, как оспорить и вернуть деньги?"
    b = "Подскажите, WB выставил штраф за несоответствие габаритов, как оспорить и вернуть деньги??"
    c = "Ищу сервис для автоматического расчёта юнит-экономики по каждому артикулу на Ozon"
    ha, hb, hc = simhash64(a), simhash64(b), simhash64(c)
    assert hamming(ha, hb) <= 3 < hamming(ha, hc)
    idx = SimHashIndex(3)
    idx.add(1, ha)
    assert idx.find(hb) == 1 and idx.find(hc) is None


def test_simhash_ignores_placeholders_and_signed_roundtrip():
    assert simhash64("Позвоните [ТЕЛЕФОН] по поводу заказа поставки") == simhash64(
        "Позвоните [EMAIL] по поводу заказа поставки")
    h = simhash64("любой текст про маркетплейс и поставки")
    assert to_unsigned(to_signed(h)) == h and -(2**63) <= to_signed(h) < 2**63
