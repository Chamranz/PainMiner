"""Query normalisation and matching for enrichment lookups.

Pain cards get long, question-like `search_queries` from the LLM
("wildberries задержка выплат что делать"). Wordstat returns real volume only for
short head phrases, and manual CSV rows are usually short. Matching by exact string
therefore loses almost all data. This module derives a short head phrase and matches
rows by significant-token containment, so one short row covers all long variants.

Nothing here invents numbers: it only decides *which* row answers a query.
"""

from __future__ import annotations

import re

_TOKEN_RE = re.compile(r"[\w-]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")

# Question words and function words that carry no search meaning.
STOPWORDS: frozenset[str] = frozenset("""
а без более бы был была были было быть в вам вас весь во вот все всего всех вы где да даже
делать сделать для до его ее её если есть еще ещё же за зачем здесь и из или им их к как какая
какие каким каких какое какой когда кто ли либо мне меня мой моя мои мы на над надо наш наша
наши не него нее неё нет ни них но ну о об однако он она они оно от очень по под после
подскажите подсказать помогите посоветуйте при про с со так также такой там те тем то того тоже
той только том ты у уж уже чего чем через что чтоб чтобы чуть эта эти это этого этой этом этот я
""".split())


def _token_matches(row_token: str, card_token: str) -> bool:
    """Cheap Russian morphology: compare 5-char prefixes (отмена ~ отмену, заказа ~ заказу)."""
    if row_token == card_token:
        return True
    size = min(5, len(row_token), len(card_token))
    return size >= 4 and row_token[:size] == card_token[:size]


def normalize_query(query: str) -> str:
    """Lowercase, unify whitespace and ё, strip punctuation at the edges."""
    text = (query or "").lower().replace("ё", "е")
    text = _WS_RE.sub(" ", text).strip(" .,;:!?«»\"'()[]")
    return text


def query_tokens(query: str) -> list[str]:
    """Significant tokens, in order, without duplicates."""
    seen: set[str] = set()
    out: list[str] = []
    for token in _TOKEN_RE.findall(normalize_query(query)):
        if len(token) < 2 or token in STOPWORDS or token in seen:
            continue
        seen.add(token)
        out.append(token)
    return out


def short_query(query: str, max_tokens: int = 4) -> str:
    """A head phrase suitable for Wordstat: first few significant tokens."""
    tokens = query_tokens(query)
    if not tokens:
        return normalize_query(query)
    return " ".join(tokens[:max_tokens])


def lint_queries(queries: list[str], max_tokens: int = 4) -> tuple[list[str], list[str]]:
    """Turn card queries into Wordstat-ready head phrases.

    Long, question-like queries return 0 in Wordstat, so they are shortened instead
    of being sent as-is. A query with fewer than two significant tokens is rejected:
    a single word is too broad to prove demand for a specific pain.
    """
    accepted: list[str] = []
    rejected: list[str] = []
    seen: set[str] = set()
    for raw in queries:
        text = str(raw or "").strip()
        if not text:
            continue
        tokens = query_tokens(text)
        if len(tokens) < 2:
            rejected.append(text)
            continue
        head = " ".join(tokens[:max_tokens])
        key = normalize_query(head)
        # "wildberries задержка выплат" and "... выплат неделю" are the same head query.
        if any(key == old or key.startswith(old + " ") or old.startswith(key + " ") for old in seen):
            continue
        seen.add(key)
        accepted.append(head)
    return accepted, rejected


def is_estimate_source(source: str | None) -> bool:
    """True for values produced by an LLM estimate rather than a measurement."""
    text = (source or "").lower()
    return "estimate" in text or "llm" in text or "оценк" in text


def query_matches(row_query: str, card_query: str) -> bool:
    """Whether a CSV row for `row_query` may answer `card_query`.

    Exact normalised match, or all significant tokens of the row are present in the
    card query (a short head phrase covers its long variants). A one-token row is
    deliberately not used as a wildcard.
    """
    row, card = normalize_query(row_query), normalize_query(card_query)
    if not row or not card:
        return False
    if row == card:
        return True
    row_tokens, card_tokens = query_tokens(row), query_tokens(card)
    if len(row_tokens) < 2:
        return False
    return all(any(_token_matches(token, other) for other in card_tokens) for token in row_tokens)
