"""Rule-based stoppers. A stopped idea is listed separately and never enters the top."""

from __future__ import annotations

import re
from dataclasses import dataclass

RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("medical", "медицина, диагностика или лечение", re.compile(r"медицин|врач|диагноз|лечен|клиник|аптек", re.I)),
    ("finance", "финансовые советы, кредиты, инвестиции или страхование",
     re.compile(r"инвест|трейд|кредит|ипотек|страхов|финансов\w* совет|налогов\w* консульт", re.I)),
    ("legal", "юридические услуги как основной продукт",
     re.compile(r"юридическ\w* услуг|адвокат|суд\w* представ", re.I)),
    ("gambling", "азартные игры и ставки", re.compile(r"казино|букмекер|азарт|\bставк\w* на спорт", re.I)),
    ("pii", "чувствительные персональные данные", re.compile(r"персональн\w* данн|паспорт|снилс|медкарт", re.I)),
    ("bypass", "обход защит или нарушение правил платформ",
     re.compile(r"обход\w* защит|капч|взлом|накрутк|парсинг\w* закрыт", re.I)),
    ("gray", "серая или запрещённая тематика", re.compile(r"сер\w* схем|фейк|поддел|контрафакт", re.I)),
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


def check_stoppers(texts: list[str], extra: list[str] | None = None) -> list[Stopper]:
    joined = " \n ".join(t for t in texts if t)
    out: list[Stopper] = []
    for code, reason, pattern in RULES:
        match = pattern.search(joined)
        if match:
            out.append(Stopper(code, reason, joined[max(0, match.start() - 60): match.end() + 60]))
    for reason in extra or []:
        if reason.strip():
            out.append(Stopper("llm", reason.strip()[:300]))
    return out
