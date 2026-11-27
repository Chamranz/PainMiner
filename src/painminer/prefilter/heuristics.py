from __future__ import annotations

import re
from dataclasses import dataclass, field

from painminer.config import PrefilterConfig

CYRILLIC_RE = re.compile(r"[а-яё]", re.I)


@dataclass
class PrefilterVerdict:
    label: str  # pass | reject
    score: float
    reasons: list[str] = field(default_factory=list)


class HeuristicScorer:
    """Weighted regex markers. Score >= pass_score -> pass. Thresholds live in config."""

    def __init__(self, cfg: PrefilterConfig):
        self.cfg = cfg
        self._markers = [(re.compile(p, re.I), w, p) for p, w in cfg.markers.items()]
        self._kind = {k: [(re.compile(p, re.I), w, p) for p, w in m.items()] for k, m in cfg.kind_markers.items()}

    def __call__(self, text: str, *, title: str | None = None, kind: str = "post", lang: str | None = "ru") \
            -> PrefilterVerdict:
        full = f"{title or ''}\n{text or ''}".strip()
        if len(full) < self.cfg.min_chars:
            return PrefilterVerdict("reject", 0.0, ["too_short"])
        # Technical Russian texts (1C/JSON/API) are Latin-heavy: keep them if Cyrillic is present.
        if lang not in (None, "ru", "unk") and not CYRILLIC_RE.search(full):
            return PrefilterVerdict("reject", 0.0, [f"lang:{lang}"])
        score, reasons = 0.0, []
        for rx, w, pat in self._markers + self._kind.get(kind, []):
            if rx.search(full):
                score += w
                reasons.append(f"{w:+g}:{pat[:40]}")
        label = "pass" if score >= self.cfg.pass_score else "reject"
        return PrefilterVerdict(label, round(score, 2), reasons)
