"""Telegram delivery with raw Bot API calls (no extra dependency)."""

from __future__ import annotations

import re
from typing import Any

import httpx
import structlog

from painminer.config import AppConfig, get_settings

log = structlog.get_logger(__name__)
API_BASE = "https://api.telegram.org"
# Telegram hard limit for a single message is 4096 characters.
TELEGRAM_HARD_LIMIT = 4096
MAX_MESSAGE = 3900
# The Markdown report is split before HTML conversion; the limit leaves room for
# the tags added by markdown_to_telegram_html (bold/link tags), staying under 4096.
REPORT_CHUNK = 3500

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_INLINE_CODE = re.compile(r"`([^`]+)`")


def _escape_html(text: str) -> str:
    return text.replace("&", "&").replace("<", "<").replace(">", ">")


def _inline_html(text: str) -> str:
    """Escape text, then convert inline Markdown (links, bold, code) to HTML."""
    text = _escape_html(text)
    text = _LINK.sub(lambda m: f'<a href="{m.group(2)}">{m.group(1)}</a>', text)
    text = _BOLD.sub(r"<b>\1</b>", text)
    text = _INLINE_CODE.sub(r"<code>\1</code>", text)
    return text


def markdown_to_telegram_html(markdown: str) -> str:
    """Convert the report Markdown to the HTML subset Telegram renders.

    Headings become bold lines (Telegram has no heading tag), list markers become
    bullets and blockquotes get a bar. Plain text is HTML-escaped, so the message
    never shows raw ``#``/``**``/``[]()`` again.
    """
    out: list[str] = []
    for line in markdown.splitlines():
        if not line.strip():
            out.append("")
            continue
        heading = _HEADING.match(line)
        if heading:
            out.append(f"<b>{_inline_html(heading.group(2).strip())}</b>")
            continue
        stripped = line.lstrip()
        indent = line[: len(line) - len(stripped)]
        if stripped.startswith("- "):
            out.append(f"{indent}• {_inline_html(stripped[2:])}")
        elif stripped.startswith("> "):
            out.append(f"▎ {_inline_html(stripped[2:])}")
        else:
            out.append(_inline_html(line))
    return "\n".join(out)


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


# Reasons are the training signal for weight calibration: a bare "no" teaches nothing.
REASON_LABELS = {
    "no_demand": "Нет спроса",
    "too_hard": "Слишком сложно",
    "exists": "Уже есть",
    "not_niche": "Не наша ниша",
    "no_time": "Нет времени",
    "legal": "Юридически",
    "other": "Другое",
}


def build_decision_keyboard(pain_id: str) -> dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "Делаем", "callback_data": f"decision:{pain_id}:do"},
        {"text": "Нет", "callback_data": f"decision:{pain_id}:no"},
        {"text": "Позже", "callback_data": f"decision:{pain_id}:later"},
    ]]}


def build_reason_keyboard(pain_id: str) -> dict[str, Any]:
    rows = [[{"text": label, "callback_data": f"reason:{pain_id}:{code}"}]
            for code, label in REASON_LABELS.items()]
    # Two buttons per row keeps the keyboard readable on a phone.
    return {"inline_keyboard": [rows[i] + (rows[i + 1] if i + 1 < len(rows) else [])
                                for i in range(0, len(rows), 2)]}


def build_experiment_keyboard(experiment_id: int) -> dict[str, Any]:
    return {"inline_keyboard": [[
        {"text": "Оставить", "callback_data": f"experiment:{experiment_id}:keep"},
        {"text": "Убить", "callback_data": f"experiment:{experiment_id}:kill"},
        {"text": "Продлить", "callback_data": f"experiment:{experiment_id}:extend"},
    ]]}


def parse_callback_data(data: str) -> tuple[str, str, str] | None:
    parts = (data or "").split(":")
    if len(parts) != 3:
        return None
    kind, target, action = parts
    if kind == "decision":
        allowed = {"do", "no", "later"}
    elif kind == "experiment":
        allowed = {"keep", "kill", "extend"}
    elif kind == "reason":
        allowed = set(REASON_LABELS)
    else:
        return None
    if action not in allowed:
        return None
    return kind, target, action


class TelegramClient:
    def __init__(self, token: str, chat_id: str, *, http: httpx.Client | None = None,
                 base_url: str = API_BASE, proxy: str | None = None):
        self.token = token
        self.chat_id = chat_id
        self.base_url = base_url.rstrip("/")
        self.proxy = proxy
        # Explicit proxy only: a global HTTP(S)_PROXY must not leak into other clients.
        self._http = http or httpx.Client(timeout=45, proxy=proxy, trust_env=False)
        self._own = http is None

    def _call(self, method: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        try:
            resp = self._http.post(f"{self.base_url}/bot{self.token}/{method}", json=payload)
            resp.raise_for_status()
            data = resp.json()
            if not data.get("ok"):
                log.warning("telegram.api_error", method=method,
                            description=str(data.get("description") or "")[:300],
                            error_code=data.get("error_code"))
            return data if data.get("ok") else None
        except Exception as e:  # noqa: BLE001 - delivery failures are logged, not fatal
            response = getattr(e, "response", None)
            log.warning("telegram.call_failed", method=method, error=type(e).__name__,
                        status=getattr(response, "status_code", None),
                        body=(getattr(response, "text", "") or "")[:300])
            return None

    def send_message(self, text: str, *, reply_markup: dict[str, Any] | None = None,
                     parse_mode: str | None = None) -> dict[str, Any] | None:
        payload: dict[str, Any] = {"chat_id": self.chat_id, "text": text[:TELEGRAM_HARD_LIMIT],
                                   "disable_web_page_preview": True}
        if parse_mode:
            payload["parse_mode"] = parse_mode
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
    if dry_run:
        print(markdown)
        return []
    own = client is None
    if own:
        settings = get_settings()
        token = settings.telegram_bot_token.get_secret_value()
        chat_id = settings.telegram_chat_id
        if not token or not chat_id:
            print(markdown)
            return []
        client = TelegramClient(token, chat_id,
                                proxy=settings.telegram_proxy.get_secret_value() or None)
    sent: list[int] = []
    try:
        # Split the Markdown first, then convert each chunk: HTML tags never get cut.
        for chunk in split_text(markdown, limit=REPORT_CHUNK):
            res = client.send_message(markdown_to_telegram_html(chunk), parse_mode="HTML")
            if res is None:
                # Malformed markup or a rejected tag: fall back to readable plain text.
                res = client.send_message(chunk)
            if res and res.get("result", {}).get("message_id"):
                sent.append(int(res["result"]["message_id"]))
        for card in cards:
            lines = [f"{card['title']} — {card.get('total', 0):.2f}/5 · "
                     f"уверенность {card.get('confidence') or '?'}"]
            if str(card.get("why") or "").strip():
                lines.append(f"Почему купят: {card['why']}")
            if str(card.get("money") or "").strip():
                lines.append(f"Деньги: {card['money']}")
            lines.append(f"Не хватает: {str(card.get('missing') or '').strip() or '—'}")
            lines.append("Решите: делать, нет или позже?")
            lines.append(f"«Делаем» создаст BRIEF и шаблон сервиса. Вручную: painminer brief {card['id']}")
            res = client.send_message("\n".join(lines),
                                      reply_markup=build_decision_keyboard(str(card["id"])))
            if res and res.get("result", {}).get("message_id"):
                sent.append(int(res["result"]["message_id"]))
        return sent
    finally:
        if own:
            client.close()
