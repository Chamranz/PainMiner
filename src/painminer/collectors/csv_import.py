"""Manual CSV import for sources where automated collection is not allowed or not available.

Drop files into `imports/<origin>/*.csv` (UTF-8, header row). Required columns:
    external_id, url, published_at (ISO 8601), text
Optional: kind (default "post"), title, author_ref (hashed, never stored), quota (core|explore)
Each file is imported once (tracked by sha256 in the cursor); edits create a new hash and
re-import, but rows dedupe on (source, external_id) where external_id is prefixed by origin.
"""

from __future__ import annotations

import csv
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from painminer.collectors.base import Collector, CollectResult, RawItem, SourceConfig
from painminer.config import ROOT

REQUIRED = {"external_id", "url", "published_at", "text"}


class CsvImportConfig(SourceConfig):
    directory: str = "imports"
    max_items_per_run: int = 100_000


def parse_csv_file(path: Path, origin: str) -> tuple[list[RawItem], list[str]]:
    items, errors = [], []
    with open(path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        missing = REQUIRED - set(reader.fieldnames or [])
        if missing:
            return [], [f"{path.name}: missing columns {sorted(missing)}"]
        for n, row in enumerate(reader, start=2):
            try:
                items.append(RawItem(
                    external_id=f"{origin}:{row['external_id'].strip()}",
                    url=row["url"].strip(),
                    published_at=datetime.fromisoformat(row["published_at"].strip()),
                    kind=(row.get("kind") or "post").strip(),
                    title=(row.get("title") or "").strip() or None,
                    text=row["text"],
                    author_ref=(row.get("author_ref") or "").strip() or None,
                    quota_hint=(row.get("quota") or "").strip() or None,
                    meta={"origin": origin, "file": path.name},
                ))
            except (ValueError, ValidationError) as e:
                errors.append(f"{path.name}:{n}: {type(e).__name__}")
    return items, errors


class CsvImportCollector(Collector):
    slug = "csv_import"
    Config = CsvImportConfig
    config: CsvImportConfig

    async def collect(self, cursor: dict[str, Any] | None) -> CollectResult:
        cursor = dict(cursor or {})
        done: dict[str, str] = dict(cursor.get("files") or {})
        result = CollectResult(cursor=cursor)
        base = Path(self.config.directory)
        base = base if base.is_absolute() else ROOT / base
        for path in sorted(base.glob("*/*.csv")):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            key = f"{path.parent.name}/{path.name}"
            if done.get(key) == digest:
                continue
            items, errors = parse_csv_file(path, path.parent.name)
            result.items += items
            result.warnings += errors[:20]
            result.stats[key] = len(items)
            done[key] = digest
        cursor["files"] = done
        result.cursor = cursor
        return result
