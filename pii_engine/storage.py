"""Storage with reduction enforced at storage time (PROJECT_RULES.md §2.5–2.7,
DECISIONS.md D1/D5). Only whitelisted fields persist; `meta` is reduced to the
source hostname. Anything richer — evidence, positions, diagnoses, inferred
details, full URLs — is dropped here, in the store, not in the renderer.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from urllib.parse import urlparse

from .models import Finding

log = logging.getLogger(__name__)

STORED_KEYS = ("id", "subject", "category", "level", "meta", "created_at")


def to_storage_dict(finding: Finding) -> dict:
    """Whitelist reduction. The ONLY meta key that survives is "domain" — the
    lowercased hostname of the source URL (urlparse lowercases .hostname)."""
    source_url = finding.meta.get("source_url")
    domain = urlparse(str(source_url)).hostname if source_url else None
    return {
        "id": finding.id,
        "subject": finding.subject,
        "category": finding.category,
        "level": int(finding.level),
        "meta": {"domain": domain},
        "created_at": finding.created_at.isoformat(),
    }


class FindingStore:
    """Append-only store. With `path`, persists JSON Lines; without, keeps
    records in memory. Either way, only reduced dicts are ever kept."""

    def __init__(self, path: str | Path | None = None):
        self._path = Path(path) if path else None
        self._records: list[dict] = []

    def save(self, finding: Finding) -> dict:
        record = to_storage_dict(finding)
        self._records.append(record)
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True) + "\n")
        # Log the id only — never evidence, URLs, or inferred details.
        log.info("stored finding id=%s category=%s", record["id"], record["category"])
        return record

    def all(self) -> list[dict]:
        return list(self._records)
