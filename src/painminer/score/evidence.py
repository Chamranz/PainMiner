"""Evidence verification: every quoted proof must exist verbatim in the stored text."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.engine import Engine

from painminer.db.models import Document
from painminer.db.session import session_scope
from painminer.pipeline.process import quote_in_text


@dataclass
class EvidenceCheck:
    ok: bool
    errors: list[str] = field(default_factory=list)
    checked_ids: int = 0
    checked_quotes: int = 0


def verify_evidence(engine: Engine, evidence_ids: list[int], quotes: list[tuple[int, str]]) -> EvidenceCheck:
    ids = list(dict.fromkeys(int(i) for i in evidence_ids))
    if not ids:
        return EvidenceCheck(False, ["нет evidence_id"])
    with session_scope(engine) as s:
        rows = s.execute(select(Document.id, Document.text_anon).where(Document.id.in_(ids))).all()
    found = {int(doc_id): (text or "") for doc_id, text in rows}
    errors: list[str] = []
    for doc_id in ids:
        if doc_id not in found:
            errors.append(f"evidence_id {doc_id} не существует")
    for doc_id, quote in quotes:
        if doc_id not in found:
            errors.append(f"цитата ссылается на несуществующий {doc_id}")
        elif not quote_in_text(quote, found[doc_id]):
            errors.append(f"цитата не найдена дословно в документе {doc_id}")
    return EvidenceCheck(not errors, errors, len(ids), len(quotes))
