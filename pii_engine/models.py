"""Core data model for pii_engine. See PROJECT_RULES.md and TAXONOMY.md."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum, IntEnum


class Level(IntEnum):
    """The six disclosure levels. L5/L6 are the sensitive boundary."""

    L1 = 1
    L2 = 2
    L3 = 3
    L4 = 4
    L5 = 5
    L6 = 6


SENSITIVE_MIN_LEVEL = Level.L5


class Sensitivity(str, Enum):
    STANDARD = "standard"
    SENSITIVE = "sensitive"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class RawRecord:
    """One unit of scraped data, exactly as collected from a source."""

    platform: str
    kind: str  # e.g. "profile", "post"
    data: dict
    source_url: str
    collected_at: datetime


@dataclass(frozen=True)
class Evidence:
    """A raw snippet supporting a finding. Displayed as-is; never interpreted
    for sensitive categories (TAXONOMY.md §3)."""

    field: str
    raw: str
    source_url: str


@dataclass
class Finding:
    """A classified disclosure. Deliberately has no conclusion/assessment field:
    sensitive categories must never carry one (PROJECT_RULES.md §2.4)."""

    subject: str
    category: str
    level: Level
    sensitivity: Sensitivity
    evidence: list[Evidence]
    meta: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class OwnershipProof:
    """Proof that the requester controls (subject, platform). In-memory only;
    never persisted (PROJECT_RULES.md §5)."""

    subject: str
    platform: str
    verified_at: datetime
    expires_at: datetime

    def is_valid(self, now: datetime) -> bool:
        return now < self.expires_at
