import httpx

from painminer.report.telegram import (
    REASON_LABELS,
    TelegramClient,
    build_decision_keyboard,
    build_reason_keyboard,
    markdown_to_telegram_html,
    parse_callback_data,
    send_report,
    split_text,
)


def test_split_text_respects_limit():
    text = "\n".join(f"line {i}" for i in range(2000))
    chunks = split_text(text, limit=200)
    assert len(chunks) > 1
    assert all(len(c) <= 200 for c in chunks)
    assert "".join(chunks) == text


def test_decision_keyboard_and_callback_parsing():
    kb = build_decision_keyboard("pain_2026_11_0001")
    assert kb["inline_keyboard"][0][0]["callback_data"] == "decision:pain_2026_11_0001:do"
    assert parse_callback_data("decision:pain_2026_11_0001:no") == ("decision", "pain_2026_11_0001", "no")
    assert parse_callback_data("decision:x:bad") is None
    assert parse_callback_data("unknown:x:do") is None


def test_reason_keyboard_and_callback_parsing():
    kb = build_reason_keyboard("pain_2026_11_0001")
    buttons = [button for row in kb["inline_keyboard"] for button in row]
    assert len(buttons) == len(REASON_LABELS)
    assert buttons[0]["callback_data"] == "reason:pain_2026_11_0001:no_demand"
    assert parse_callback_data("reason:pain_2026_11_0001:no_demand") == (
        "reason", "pain_2026_11_0001", "no_demand")
    assert parse_callback_data("reason:pain_2026_11_0001:bad") is None


def test_telegram_client_sends_message():
    seen = {}

    def handler(req: httpx.Request):
        seen["url"] = str(req.url)
        seen["json"] = req.content.decode()
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 42}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = TelegramClient("token", "chat", http=http)
    res = client.send_message("привет", reply_markup=build_decision_keyboard("p1"))
    assert res and res["result"]["message_id"] == 42
    assert "sendMessage" in seen["url"] and "decision:p1:do" in seen["json"]
    client.close()


def test_telegram_client_uses_explicit_proxy(monkeypatch):
    captured = {}
    real_client = httpx.Client

    def fake_client(*args, **kwargs):
        captured.update(kwargs)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", fake_client)
    client = TelegramClient("token", "chat", proxy="http://127.0.0.1:3128")
    assert captured["proxy"] == "http://127.0.0.1:3128"
    assert captured["trust_env"] is False
    client.close()


def test_telegram_client_passes_parse_mode():
    seen = {}

    def handler(req: httpx.Request):
        seen["json"] = req.content.decode()
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    client = TelegramClient("token", "chat", http=http)
    client.send_message("<b>жирный</b>", parse_mode="HTML")
    assert "parse_mode" in seen["json"] and "HTML" in seen["json"]
    client.close()


def test_markdown_to_telegram_html_formats_and_escapes():
    html = markdown_to_telegram_html(
        "## Заголовок\n\n- **жирный** и [ссылка](https://x.y/a?b=1&c=2)\n\n<тег> & текст"
    )
    assert "<b>Заголовок</b>" in html
    assert "• <b>жирный</b>" in html
    assert '<a href="https://x.y/a?b=1&c=2">ссылка</a>' in html
    assert "<тег> & текст" in html
    # Raw Markdown markers must be gone.
    assert "**" not in html
    assert "##" not in html


def test_markdown_to_telegram_html_blockquote():
    html = markdown_to_telegram_html("> **Мало данных.** Соберите больше")
    assert html.startswith("▎ ")
    assert "<b>Мало данных.</b>" in html


class _FakeClient:
    def __init__(self):
        self.calls = []

    def send_message(self, text, *, reply_markup=None, parse_mode=None):
        self.calls.append({"text": text, "parse_mode": parse_mode, "reply_markup": reply_markup})
        return {"ok": True, "result": {"message_id": len(self.calls)}}


def test_send_report_converts_markdown_and_attaches_buttons():
    fake = _FakeClient()
    markdown = (
        "# PainMiner: отчёт\n\n## Ядро\n\n### 1. Идея — 4.51/5\n\n"
        "- **Сегмент:** seller\n\n[источник](https://t.me/x/1)\n"
    )
    cards = [{"id": "p1", "title": "Идея", "total": 4.51}]
    sent = send_report(None, markdown, cards, client=fake)
    report_call = fake.calls[0]
    assert report_call["parse_mode"] == "HTML"
    assert "<b>PainMiner: отчёт</b>" in report_call["text"]
    assert 'href="https://t.me/x/1"' in report_call["text"]
    assert "**" not in report_call["text"]
    card_call = fake.calls[1]
    assert card_call["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "decision:p1:do"
    assert "painminer brief p1" in card_call["text"]
    assert len(sent) == 2


def test_send_report_decision_message_explains_idea_and_gaps():
    fake = _FakeClient()
    cards = [{
        "id": "p1", "title": "Идея", "total": 4.1, "confidence": "medium",
        "why": "учитывает новые тарифы", "money": "ценовых сигналов 2, медиана 1500 ₽",
        "missing": "нет доказательства готовности платить — заполните competitors.csv",
    }]
    send_report(None, "# Отчёт\n", cards, client=fake)
    text = fake.calls[-1]["text"]
    assert "уверенность medium" in text
    assert "Почему купят: учитывает новые тарифы" in text
    assert "Деньги: ценовых сигналов 2" in text
    assert "Не хватает: нет доказательства готовности платить" in text
