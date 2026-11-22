import httpx

from painminer.report.telegram import (
    TelegramClient,
    build_decision_keyboard,
    parse_callback_data,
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
