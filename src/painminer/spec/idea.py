"""Deterministic check that a pain card is a business idea, not a vague wish.

The LLM is good at naming a pain and bad at admitting that "make a dashboard" is not
an MVP. This module does not judge quality; it only verifies that the idea names a
concrete input, output, payer, trigger, first channel and kill signal, and that the
one action is not one of the known non-MVPs (monitoring, CRM, consulting).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

SPEC_VERSION = "v3"

REQUIRED_FIELDS = ("one_action", "input", "output", "who_pays", "trigger", "first_channel", "kill_signal")
MIN_FIELD_CHARS = 8

# Things that sound like a product but cannot be shipped as a one-action MVP.
VAGUE_RE = re.compile(
    r"дашборд|dashboard|мониторинг|отслеживан\w* (цен|конкурент|заказ)|"
    r"\bcrm\b|консультац|аудит\s+под\s+ключ|автоматизац\w* всего|"
    r"личн\w* кабинет|личный кабинет|закрыт\w* api",
    re.I,
)
# A channel is concrete when it names a place, not a media type.
CONCRETE_CHANNEL_RE = re.compile(
    r"t\.me/|vk\.com|telegram|телеграм|чат|канал|форум|авито|hh\.ru|поиск|тег|"
    r"сообществ|коммент|рассылк|профильн|сайт|лендинг|партн",
    re.I,
)
MEASURABLE_RE = re.compile(
    r"\d|%|руб|₽|конверс|оплат|загруз|визит|посет|отвал|возврат|регистрац|доход",
    re.I,
)


@dataclass
class IdeaSpecCheck:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    version: str = SPEC_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "errors": list(self.errors), "warnings": list(self.warnings),
                "version": self.version}


def _text(payload: dict[str, Any], key: str) -> str:
    return str(payload.get(key) or "").strip()


def validate_idea(payload: dict[str, Any]) -> IdeaSpecCheck:
    """Return every reason the idea is not yet structured enough to be ranked as a business."""
    errors: list[str] = []
    warnings: list[str] = []
    for key in REQUIRED_FIELDS:
        value = _text(payload, key)
        if not value:
            errors.append(f"не заполнено поле {key}")
        elif len(value) < MIN_FIELD_CHARS:
            errors.append(f"поле {key} слишком короткое")

    one_action = _text(payload, "one_action")
    if one_action and VAGUE_RE.search(one_action):
        errors.append("one_action описывает дашборд/мониторинг/консультацию, а не одно действие")

    mvp = _text(payload, "mvp_hypothesis")
    if mvp and VAGUE_RE.search(mvp):
        errors.append("mvp_hypothesis описывает дашборд/мониторинг вместо одного действия")

    summary = _text(payload, "summary")
    if summary:
        for key in ("input", "output"):
            if _text(payload, key) == summary:
                errors.append(f"{key} повторяет summary и не описывает действие")

    trigger = _text(payload, "trigger")
    title = _text(payload, "title")
    if trigger and title and trigger.lower() == title.lower():
        errors.append("trigger повторяет title и не говорит, когда возникает боль")

    channel = _text(payload, "first_channel")
    if channel and not CONCRETE_CHANNEL_RE.search(channel):
        errors.append("first_channel не указывает конкретный канал или сообщество")

    kill_signal = _text(payload, "kill_signal")
    if kill_signal and not MEASURABLE_RE.search(kill_signal):
        warnings.append("kill_signal не содержит измеримого порога")

    return IdeaSpecCheck(not errors, errors, warnings)


def spec_ok(payload: dict[str, Any]) -> bool | None:
    """Read the stored result without re-validating an old card that predates v3."""
    spec = payload.get("spec")
    if isinstance(spec, dict) and isinstance(spec.get("ok"), bool):
        return bool(spec["ok"])
    if isinstance(payload.get("spec_ok"), bool):
        return bool(payload["spec_ok"])
    return None
