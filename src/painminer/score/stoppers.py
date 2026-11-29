"""Rule-based stoppers. A stopped idea is listed separately and never enters the top."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

# Patterns are deliberately narrow: a seller's "страховка товара" or "аккредитация
# на маркетплейсе" is a pain, not a finance product. Broad substrings such as
# `кредит` also matched `аккредит…`, so every root starts on a word boundary.
RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("medical", "медицина, диагностика или лечение",
     re.compile(r"\bмедицин|\bврач|\bдиагноз|\bлечен|\bклиник|\bаптек", re.I)),
    ("finance", "финансовые советы, кредиты, инвестиции или страхование",
     # Only a financial *product* is a stopper. A bare "кредит" or "ипотека" is often
     # context (a seller's loan, a delivery insurance) and blocked real calculator ideas.
     re.compile(r"\bинвест\w* (?:фонд|портфел|брокер|совет|стратег|иде)"
                r"|\bтрейд\w* (?:совет|сигнал|стратег|платформ|бот)"
                r"|\bкредитн\w* (?:брокер|совет|подбор|услуг|продукт|организац)"
                r"|\b(?:брокер|подбор|совет)\w* (?:по )?кредит"
                r"|\bипотечн\w* (?:брокер|совет|подбор|услуг)"
                r"|\bстрахов\w* (?:услуг|компани|полис|агент|брокер|взнос|преми)"
                r"|финансов\w* совет|налогов\w* консульт", re.I)),
    ("legal", "юридические услуги как основной продукт",
     re.compile(r"юридическ\w* услуг|\bадвокат|\bсуд(?:е|а|ом|у)?\b|\bсудебн\w* представ", re.I)),
    ("gambling", "азартные игры и ставки",
     re.compile(r"\bказино|\bбукмекер|\bазарт|\bставк\w* на спорт", re.I)),
    ("pii", "чувствительные персональные данные",
     re.compile(r"персональн\w* данн|\bпаспорт|\bснилс|\bмедкарт", re.I)),
    ("bypass", "обход защит или нарушение правил платформ",
     re.compile(r"обход\w* (?:защит|капч|блокиров)|\bвзлом|\bнакрутк|\bпарсинг\w* закрыт", re.I)),
    ("gray", "серая или запрещённая тематика",
     re.compile(r"\bсер\w* схем|\bфейк|\bподдел|\bконтрафакт", re.I)),
]
BLOCKING_CODES = {code for code, _, _ in RULES}


@dataclass
class Stopper:
    code: str
    reason: str
    evidence: str = ""

    @property
    def blocking(self) -> bool:
        return self.code in BLOCKING_CODES


def check_stoppers(texts: list[str], extra: list[str | dict[str, Any]] | None = None) -> list[Stopper]:
    """Rule stoppers plus LLM-flagged ones.

    `extra` accepts both raw strings from the synthesize prompt and stored Stopper dicts
    (payload["stoppers"] after a previous scoring run). Stored rule codes are ignored:
    they are always re-derived from the current text, so a fixed rule can un-stop a card.
    """
    joined = " \n ".join(t for t in texts if t)
    out: list[Stopper] = []
    for code, reason, pattern in RULES:
        match = pattern.search(joined)
        if match:
            out.append(Stopper(code, reason, joined[max(0, match.start() - 60): match.end() + 60]))
    for item in extra or []:
        if isinstance(item, dict):
            code = str(item.get("code") or "llm")
            reason = str(item.get("reason") or code).strip()
        else:
            code, reason = "llm", str(item).strip()
        # Rule codes are re-derived from the current text above. Stored rule
        # stoppers are stale by definition and must not survive a re-score:
        # otherwise a regex bug keeps the card stopped forever.
        if code in BLOCKING_CODES:
            continue
        if reason:
            out.append(Stopper(code, reason[:300]))
    # Re-scoring re-reads stored stoppers: keep one entry per code/reason pair.
    unique: list[Stopper] = []
    seen: set[tuple[str, str]] = set()
    for stopper in out:
        key = (stopper.code, stopper.reason)
        if key not in seen:
            seen.add(key)
            unique.append(stopper)
    return unique
