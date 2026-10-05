"""Representation-only normalization with enforced provenance.

The normalization trap (PROJECT_RULES.md §4): this layer may change how a value
is *represented* (trim, case-fold, URL host, timestamp canonicalization) but may
never add facts — no extraction, inference, or enrichment. Every normalized
field must trace to a raw field, and `verify_provenance` recomputes it to prove
the trace is honest. Interpretive work (regexes, term lists) lives in
taxonomy.py, the classification layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlparse

from .models import RawRecord


class NormalizationError(ValueError):
    pass


def _identity(value):
    return value


def _strip(value):
    return str(value).strip()


def _lower(value):
    return str(value).strip().lower()


def _host(value):
    return urlparse(str(value).strip()).hostname


def _iso_ts(value):
    """Canonicalize an ISO-8601 timestamp. On parse failure, return the stripped
    original — preserving representation without inventing a fact."""
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text
    return parsed.isoformat()


TRANSFORMS = {
    "identity": _identity,
    "strip": _strip,
    "lower": _lower,
    "host": _host,
    "iso_ts": _iso_ts,
}


def _resolve(data: dict, dotted_path: str):
    """Resolve 'a.b.c' against nested dicts. Missing keys resolve to None."""
    current = data
    for part in dotted_path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _resolve_first(data: dict, paths: tuple):
    """First non-None hit across alternative raw paths (schema variants).
    Returns (hit_path, value) or (None, None)."""
    for path in paths:
        value = _resolve(data, path)
        if value is not None:
            return path, value
    return None, None


@dataclass
class NormalizedRecord:
    """Normalized view of a RawRecord. `provenance` maps every field to the raw
    dotted path it came from; the constructor refuses fields without provenance."""

    platform: str
    kind: str
    fields: dict
    provenance: dict
    source_url: str

    def __post_init__(self):
        if set(self.fields) != set(self.provenance):
            raise NormalizationError(
                "every normalized field must carry provenance to a raw field "
                f"(fields={sorted(self.fields)}, provenance={sorted(self.provenance)})"
            )


def normalize_record(record: RawRecord, spec: dict) -> NormalizedRecord:
    """Build a NormalizedRecord per `spec`: {field: (paths, transform)} where
    `paths` is a dotted path or a tuple of alternative paths (first hit wins).

    Unknown transforms raise; missing raw values are skipped (never defaulted —
    a default would be an added fact).
    """
    fields: dict = {}
    provenance: dict = {}
    for field_name, (paths, transform_name) in spec.items():
        transform = TRANSFORMS.get(transform_name)
        if transform is None:
            raise NormalizationError(f"unknown transform {transform_name!r}")
        if isinstance(paths, str):
            paths = (paths,)
        hit_path, value = _resolve_first(record.data, tuple(paths))
        if value is None:
            continue
        fields[field_name] = transform(value)
        provenance[field_name] = hit_path
    return NormalizedRecord(
        platform=record.platform,
        kind=record.kind,
        fields=fields,
        provenance=provenance,
        source_url=record.source_url,
    )


def verify_provenance(record: RawRecord, norm: NormalizedRecord, spec: dict) -> bool:
    """Recompute every normalized field from the raw record and compare. This is
    the guard against the normalization trap: normalized output must be exactly
    'raw value + declared representation transform', nothing more."""
    for field_name, path in norm.provenance.items():
        declared = spec.get(field_name)
        if declared is None:
            return False
        paths, transform_name = declared
        if isinstance(paths, str):
            paths = (paths,)
        if path not in paths:
            return False  # provenance claims a path the spec never declared
        transform = TRANSFORMS.get(transform_name)
        if transform is None:
            return False
        hit_path, raw_value = _resolve_first(record.data, tuple(paths))
        if hit_path != path or raw_value is None:
            return False
        if transform(raw_value) != norm.fields.get(field_name):
            return False
    return True


@dataclass(frozen=True)
class DedupResult:
    records: list
    dropped_count: int  # duplicates are counted, never silently dropped


def dedup(records: list) -> DedupResult:
    seen = set()
    unique = []
    dropped = 0
    for record in records:
        key = (record.platform, record.kind, repr(sorted(record.fields.items())))
        if key in seen:
            dropped += 1
            continue
        seen.add(key)
        unique.append(record)
    return DedupResult(records=unique, dropped_count=dropped)


# Specs for the default raw-record shapes. Paths may be tuples of alternatives
# to tolerate actor schema variants (e.g. full_text vs text, top-level username
# vs nested user.screen_name). The ScrapeBadger twitter-tweets-scraper returns
# tweet objects with: id, text/full_text, created_at, username, user_name,
# urls, hashtags, user_mentions, engagement counts — and no bio/location/geo.
PROFILE_SPEC = {
    "handle": (("username", "screen_name", "user.screen_name"), "strip"),
    "display_name": (("name", "user_name", "user.name"), "strip"),
    "bio": (("description", "user.description"), "strip"),
    "avatar_url": (("profile_image_url", "user.profile_image_url"), "strip"),
    "created_at": ("created_at", "iso_ts"),
    "post_count": (("tweets", "statuses_count"), "identity"),
    "follower_count": (("followers", "followers_count"), "identity"),
    "linked_urls": ("entities.urls", "identity"),
    "location_text": (("location", "user.location"), "strip"),
    "cross_platform_handles": ("cross_platform", "identity"),
}

POST_SPEC = {
    "text": (("full_text", "text"), "strip"),
    "posted_at": ("created_at", "iso_ts"),
    "handle": (("username", "user.screen_name"), "strip"),
    "display_name": (("user_name", "user.name"), "strip"),
    "linked_urls": ("urls", "identity"),
    "geotag": ("geo", "identity"),
}

SPECS_BY_KIND = {"profile": PROFILE_SPEC, "post": POST_SPEC}
