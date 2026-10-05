"""The 6-level disclosure taxonomy: registry, validation, classification.

Rules enforced here (TAXONOMY.md):
- exactly six levels; L5/L6 are sensitive;
- a category at L5/L6 must be SENSITIVE, and a SENSITIVE category must sit at
  L5/L6 (consistency rule);
- every category declares evidence fields and the "reduced" storage class;
- matching produces evidence only — term lists and regexes select raw snippets,
  they never interpret them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import SENSITIVE_MIN_LEVEL, Evidence, Finding, Level, Sensitivity


class TaxonomyError(ValueError):
    pass


@dataclass(frozen=True)
class CategorySpec:
    name: str
    level: Level
    sensitivity: Sensitivity
    evidence_fields: tuple
    storage_class: str = "reduced"
    terms: tuple = ()  # case-insensitive substrings selecting evidence snippets
    pattern: str | None = None  # regex selecting evidence snippets
    # Deliberately no conclusion/assessment template: sensitive categories must
    # not emit conclusions, and standard ones don't need schema support for them.


class Taxonomy:
    STORAGE_CLASSES = frozenset({"reduced"})

    def __init__(self):
        self._categories: dict[str, CategorySpec] = {}

    def register(self, spec: CategorySpec) -> None:
        self._validate(spec)
        self._categories[spec.name] = spec

    def _validate(self, spec: CategorySpec) -> None:
        if not spec.name:
            raise TaxonomyError("category name is required")
        if spec.name in self._categories:
            raise TaxonomyError(f"duplicate category {spec.name!r}")
        try:
            level = Level(spec.level)
        except ValueError:
            raise TaxonomyError(f"unknown level {spec.level!r}") from None
        if not isinstance(spec.sensitivity, Sensitivity):
            raise TaxonomyError(f"category {spec.name!r} must declare a Sensitivity")
        if not spec.evidence_fields:
            raise TaxonomyError(f"category {spec.name!r} must declare evidence_fields")
        if spec.storage_class not in self.STORAGE_CLASSES:
            raise TaxonomyError(
                f"category {spec.name!r}: unsupported storage_class "
                f"{spec.storage_class!r} (only 'reduced' is accepted)"
            )
        if level >= SENSITIVE_MIN_LEVEL and spec.sensitivity is not Sensitivity.SENSITIVE:
            raise TaxonomyError(
                f"category {spec.name!r} at {level.name} must be SENSITIVE "
                "(L5/L6 are the sensitive levels)"
            )
        if spec.sensitivity is Sensitivity.SENSITIVE and level < SENSITIVE_MIN_LEVEL:
            raise TaxonomyError(
                f"category {spec.name!r} is SENSITIVE and must sit at L5/L6, "
                f"not {level.name} (classify upward when unsure)"
            )

    def get(self, name: str) -> CategorySpec:
        return self._categories[name]

    def is_sensitive(self, name: str) -> bool:
        return self._categories[name].sensitivity is Sensitivity.SENSITIVE

    def categories(self) -> list:
        return list(self._categories.values())

    @staticmethod
    def levels() -> list:
        return list(Level)


def _values(record, field_name: str) -> list:
    if field_name not in record.fields:
        return []
    value = record.fields[field_name]
    return value if isinstance(value, list) else [value]


def _match_evidence(spec: CategorySpec, record) -> list:
    """Select raw evidence snippets for a category. Presence-based for plain
    fields; term/regex-based for text fields. The selected snippet IS the
    evidence — nothing is concluded from it."""
    evidence = []
    pattern = re.compile(spec.pattern, re.IGNORECASE) if spec.pattern else None
    terms = tuple(t.lower() for t in spec.terms)
    for field_name in spec.evidence_fields:
        for value in _values(record, field_name):
            text = str(value)
            if pattern is not None:
                evidence.extend(
                    Evidence(field=field_name, raw=m.group(0), source_url=record.source_url)
                    for m in pattern.finditer(text)
                )
            elif terms:
                lowered = text.lower()
                if any(t in lowered for t in terms):
                    evidence.append(
                        Evidence(field=field_name, raw=text, source_url=record.source_url)
                    )
            else:
                evidence.append(
                    Evidence(field=field_name, raw=text, source_url=record.source_url)
                )
    return evidence


def classify(subject: str, records: list, taxonomy: Taxonomy) -> list:
    findings = []
    for record in records:
        for spec in taxonomy.categories():
            evidence = _match_evidence(spec, record)
            if evidence:
                findings.append(
                    Finding(
                        subject=subject,
                        category=spec.name,
                        level=Level(spec.level),
                        sensitivity=spec.sensitivity,
                        evidence=evidence,
                        meta={"source_url": record.source_url},
                    )
                )
    return findings


_EMAIL_RE = r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
_PHONE_RE = r"\+\d[\d\s().-]{7,}\d"
_ADDRESS_RE = r"\d{1,5}\s+[A-Za-z0-9 .'-]+\s+(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Lane|Ln\.?|Boulevard|Blvd\.?)"

_TEXT_FIELDS = ("bio", "text")

_HEALTH_TERMS = ("therapy", "diagnosis", "hospital", "medication", "cancer", "diabetes")
_RELIGION_TERMS = ("muslim", "christian", "jewish", "atheist", "quran", "bible", "mosque", "church")
_POLITICS_TERMS = ("vote", "election", "president", "liberal", "conservative", "protest")
_FAMILY_TERMS = ("my mom", "my dad", "my wife", "my husband", "my son", "my daughter", "brother", "sister")
_FINANCE_TERMS = ("salary", "debt", "loan", "bank account", "crypto wallet", "rent")


def default_taxonomy() -> Taxonomy:
    """The v1 registry, mirroring TAXONOMY.md §2."""
    taxonomy = Taxonomy()
    std = Sensitivity.STANDARD
    sen = Sensitivity.SENSITIVE
    specs = [
        # L1 — identity anchors
        CategorySpec("identity-handle", Level.L1, std, ("handle",)),
        CategorySpec("identity-display-name", Level.L1, std, ("display_name",)),
        CategorySpec("identity-bio", Level.L1, std, ("bio",)),
        CategorySpec("identity-avatar", Level.L1, std, ("avatar_url",)),
        # L2 — activity metadata
        CategorySpec("activity-account-age", Level.L2, std, ("created_at",)),
        CategorySpec("activity-volume", Level.L2, std, ("post_count", "follower_count")),
        CategorySpec("activity-cadence", Level.L2, std, ("posted_at",)),
        CategorySpec("activity-timezone-inference", Level.L2, std, ("posted_at",)),
        # L3 — cross-platform linkage
        CategorySpec("linkage-cross-platform", Level.L3, std, ("cross_platform_handles",)),
        CategorySpec("linkage-external-domain", Level.L3, std, ("linked_urls",)),
        # L4 — contact & location exposure
        CategorySpec("contact-email", Level.L4, std, _TEXT_FIELDS, pattern=_EMAIL_RE),
        CategorySpec("contact-phone", Level.L4, std, _TEXT_FIELDS, pattern=_PHONE_RE),
        CategorySpec("location-geotag", Level.L4, std, ("geotag",)),
        CategorySpec("location-city-signal", Level.L4, std, ("location_text",)),
        # L5 — sensitive-category signals (evidence only, no conclusions)
        CategorySpec("sensitive-health", Level.L5, sen, _TEXT_FIELDS, terms=_HEALTH_TERMS),
        CategorySpec("sensitive-religion", Level.L5, sen, _TEXT_FIELDS, terms=_RELIGION_TERMS),
        CategorySpec("sensitive-politics", Level.L5, sen, _TEXT_FIELDS, terms=_POLITICS_TERMS),
        CategorySpec("sensitive-family-associates", Level.L5, sen, _TEXT_FIELDS, terms=_FAMILY_TERMS),
        CategorySpec("sensitive-finances", Level.L5, sen, _TEXT_FIELDS, terms=_FINANCE_TERMS),
        # L6 — high-impact items (evidence only, no conclusions)
        CategorySpec("highimpact-home-address", Level.L6, sen, _TEXT_FIELDS, pattern=_ADDRESS_RE),
        CategorySpec("highimpact-government-id", Level.L6, sen, ("government_ids",)),
        CategorySpec("highimpact-credential-leak", Level.L6, sen, ("leaked_credentials",)),
    ]
    for spec in specs:
        taxonomy.register(spec)
    return taxonomy
