"""Regex + NER scrubbing of personal data from free text.

Order matters: URLs first (they contain '@' and digits), then emails, nicknames,
phones, card numbers, tax ids, and finally person names via Natasha NER.
"""

from __future__ import annotations

import re
from functools import cached_property
from urllib.parse import urlsplit

from painminer.config import AnonymizeConfig

URL_RE = re.compile(
    r"(?:https?://|www\.)[^\s<>\"'«»()]+"
    r"|\b(?:t\.me|telegram\.me|vk\.com|vk\.ru|wa\.me|ok\.ru|instagram\.com)/[^\s<>\"'«»()]+",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
NICK_RE = re.compile(r"(?<![\w.@/])@[A-Za-z][A-Za-z0-9_]{2,31}\b")
PHONE_RE = re.compile(
    r"(?<!\d)(?:\+7|8|7)[\s\-–()]*\(?\d{3}\)?[\s\-–()]*\d{3}[\s\-–]*\d{2}[\s\-–]*\d{2}(?!\d)"
)
CARD_RE = re.compile(r"(?<!\d)(?:\d{4}[ \-]?){3}\d{4}(?!\d)")
TAX_ID_RE = re.compile(r"(?i)\b(инн|огрнип|огрн|снилс)\s*[:№#]?\s*[\d\- ]{9,17}\d")
TRAILING_PUNCT = ".,;:!?)]}»"


class Anonymizer:
    def __init__(self, config: AnonymizeConfig):
        self.config = config
        self._keep = {t.lower() for t in config.keep_terms}
        self._profile_domains = [d.lower() for d in config.profile_domains]

    # -- public API -------------------------------------------------------
    def __call__(self, text: str | None) -> str:
        if not text:
            return ""
        text = URL_RE.sub(self._replace_url, text)
        text = EMAIL_RE.sub("[EMAIL]", text)
        text = NICK_RE.sub("[НИК]", text)
        text = PHONE_RE.sub("[ТЕЛЕФОН]", text)
        text = CARD_RE.sub("[НОМЕР]", text)
        text = TAX_ID_RE.sub(lambda m: f"{m.group(1)} [НОМЕР]", text)
        if self.config.ner:
            text = self._mask_person_names(text)
        return text

    # -- helpers ----------------------------------------------------------
    def _replace_url(self, m: re.Match[str]) -> str:
        raw = m.group(0)
        trail = ""
        while raw and raw[-1] in TRAILING_PUNCT:
            trail = raw[-1] + trail
            raw = raw[:-1]
        url = raw if "://" in raw else "https://" + raw
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        host_path = host + parts.path.lower()
        if any(host_path.startswith(d) or host == d for d in self._profile_domains):
            return "[ССЫЛКА]" + trail
        bare = host.removeprefix("www.")
        # Keep only the domain: paths can carry personal identifiers.
        return f"[ссылка: {bare}]{trail}" if bare else "[ССЫЛКА]" + trail

    @cached_property
    def _ner(self):  # lazy: model load ~0.5s, only when needed
        from natasha import Doc, NewsEmbedding, NewsNERTagger, Segmenter

        segmenter = Segmenter()
        tagger = NewsNERTagger(NewsEmbedding())

        def run(text: str):
            doc = Doc(text)
            doc.segment(segmenter)
            doc.tag_ner(tagger)
            return doc.spans

        return run

    def _mask_person_names(self, text: str) -> str:
        spans = [s for s in self._ner(text) if s.type == "PER" and not self._is_kept(s.text)]
        for span in sorted(spans, key=lambda s: s.start, reverse=True):
            text = text[: span.start] + "[ИМЯ]" + text[span.stop :]
        return text

    def _is_kept(self, span_text: str) -> bool:
        low = span_text.lower().strip()
        if low in self._keep:
            return True
        return any(tok in self._keep for tok in re.findall(r"[\w-]+", low))
