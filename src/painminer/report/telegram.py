"""Telegram delivery with raw Bot API calls (no extra dependency)."""

from __future__ import annotations

from typing import Any

import httpx
import structlog

from painminer.config import AppConfig, get_settings

log = structlog.get_logger(__name__)
API_BASE = "https://api.telegram.org"
MAX_MESSAGE = 3900


def split_text(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    chunks, current = [], ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > limit and current:
            chunks.append(current)
            current = ""
        current += line
        while len(current) > limit:
            chunks.append(current[:limit])
            current = current[limit:]
    if current:
        chunks.append(current)
    return chunks or [""]


def build_decision_keyboard(pain_id: str) -> dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "Делаем", "callback_data": f"decision:{pain_id}:do"},
        {"text": "Нет", "callback_data": f"decision:{pain_id}:no"},
        {"text": "Позже", "callback_data": f"decision:{pain_id}:later"},
    ]]}


def build_experiment_keyboard(experiment_id: int) -> dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "Оставить", "callback_data": f"experiment:{experiment_id}:keep"},
        {"text": "Убить", "callback_data": f"experiment:{experiment_id}:kill"},
        {"text": "Продлить", "callback_data": f"experiment:{experiment_id}:extend"},
    ]]}


def parse_callback_data(data: str) -> tuple[str, str, str] | None:
    parts = (data or "").split(":")
    if len(parts) != 3 or parts[0] not in {"decision", "experiment"}:
        return None
    kind, target, action = parts
    allowed = {"do", "no", "later"} if kind == "decision" else {"keep", "kill", "extend"}
    if action not in allowed:
        return None
    return kind, target, action


class TelegramClient:
    def __init__(self, token: str, chat_id: str, *, http: httpx.Client | None = None,
                 base_url: str = API_BASE):
        self.token = token
        self.chat_id = chat_id
        self.base_url = base_url.rstrip("/")
        self._http = http or httpx.Client(timeout=45)
        self._own = http is None

    def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            resp = self._http.post(f"{self.base_url}/bot{self.token}/{method}", json=payload)
            resp.raise_for_status()
            data = resp.json()
            return data if data.get("ok") else None
        except Exception as e:  # noqa: BLE001 - delivery failures are logged, not fatal
            log.warning("telegram.call_failed", method=method, error=type(e).__name__)
            return None

    def send_message(self, text: str, *, reply_markup: dict[str, Any] | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"chat_id": self.chat_id, "text": text[:MAX_MESSAGE],
                                   "disable_web_page_preview": True}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return self._call("sendMessage", payload)

    def edit_message_reply_markup(self, message_id: int, reply_markup: dict[str, Any] | None = None) -> None:
        self._call("editMessageReplyMarkup", {"chat_id": self.chat_id, "message_id": message_id,
                                              "reply_markup": reply_markup or {"inline_keyboard": []}})

    def answer_callback_query(self, callback_id: str, text: str | None = None) -> None:
        payload = {"callback_query_id": callback_id}
        if text:
            payload["text"] = text[:200]
        self._call("answerCallbackQuery", payload)

    def get_updates(self, offset: int | None = None, timeout: int = 30) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {"timeout": timeout, "allowed_updates": ["message", "callback_query"]}
        if offset is not None:
            payload["offset"] = offset
        data = self._call("getUpdates", payload)
        return list(data.get("result", [])) if data else []

    def close(self) -> None:
        if self._own:
            self._http.close()


def send_report(cfg: AppConfig, markdown: str, cards: list[dict[str, Any]], *, dry_run: bool = False,
                client: TelegramClient | None = None) -> list[int]:
    """Send the report and one decision message per top card. Returns message ids."""
    settings = get_settings()
    token = settings.telegram_bot_token.get_secret_value()
    chat_id = settings.telegram_chat_id
    if dry_run or not token or not chat_id:
        print(markdown)
        return []
    own = client is None
    client = client or TelegramClient(token, chat_id)
    sent: list[int] = []
    try:
        for chunk in split_text(markdown):
            res = client.send_message(chunk)
            if res and res.get("result", {}).get("message_id"):
                sent.append(int(res["result"]["message_id"]))
        for card in cards:
            res = client.send_message(f"{card['title']} — {card.get('total', 0):.2f}/5\nРешите: делать, нет или позже?",
                                      reply_markup=build_decision_keyboard(str(card["id"])))
            if res and res.get("result", {}).get("message_id"):
                sent.append(int(res["result"]["message_id"]))
        return sent
    finally:
        if own:
            client.close()
