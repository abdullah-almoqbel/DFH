"""pii_engine — self-audit disclosure-awareness engine.

Public API. Governing documents: PROJECT_RULES.md, TAXONOMY.md, DECISIONS.md,
README.md.
"""

from .apify_source import ApifyConfigError, ApifyRequestError, ApifySource
from .config import apply_env, get_actor_id, get_apify_token, get_default_subject, load_env_file
from .engine import Engine
from .models import (
    SENSITIVE_MIN_LEVEL,
    Evidence,
    Finding,
    Level,
    OwnershipProof,
    RawRecord,
    Sensitivity,
)
from .normalize import (
    DedupResult,
    NormalizationError,
    NormalizedRecord,
    dedup,
    normalize_record,
    verify_provenance,
)
from .ownership import Challenge, NonceChallengeVerifier, OwnershipError
from .report import render_awareness, render_owner_report, render_rejection
from .storage import FindingStore, to_storage_dict
from .taxonomy import CategorySpec, Taxonomy, TaxonomyError, classify, default_taxonomy

__all__ = [
    "ApifyConfigError",
    "ApifyRequestError",
    "ApifySource",
    "CategorySpec",
    "Challenge",
    "DedupResult",
    "Engine",
    "Evidence",
    "Finding",
    "FindingStore",
    "Level",
    "NonceChallengeVerifier",
    "NormalizationError",
    "NormalizedRecord",
    "OwnershipError",
    "OwnershipProof",
    "RawRecord",
    "SENSITIVE_MIN_LEVEL",
    "Sensitivity",
    "Taxonomy",
    "TaxonomyError",
    "apply_env",
    "classify",
    "dedup",
    "default_taxonomy",
    "get_actor_id",
    "get_apify_token",
    "get_default_subject",
    "load_env_file",
    "normalize_record",
    "render_awareness",
    "render_owner_report",
    "render_rejection",
    "to_storage_dict",
    "verify_provenance",
]
