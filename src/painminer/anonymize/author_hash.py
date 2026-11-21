"""Keyed pseudonymous author id: lets us count unique authors without storing handles."""

from __future__ import annotations

import hashlib
import hmac


def author_hash(source: str, author_ref: str | None, salt: str) -> str | None:
    if not author_ref:
        return None
    if not salt:
        raise RuntimeError("AUTHOR_HASH_SALT is not set; refusing to hash authors with an empty key")
    msg = f"{source}:{author_ref.strip().lower()}".encode()
    return hmac.new(salt.encode(), msg, hashlib.sha256).hexdigest()[:32]
