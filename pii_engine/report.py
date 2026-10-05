"""Report rendering. Display-layer rules (PROJECT_RULES.md §2.3–2.4,
TAXONOMY.md §3):

- unverified subjects get awareness output or rejection — never findings;
- sensitive findings render supporting evidence only, with no conclusion;
- the Finding model has no conclusion field at all, so this layer cannot emit
  one even by accident.
"""

from __future__ import annotations

from .models import Level, Sensitivity

SENSITIVE_NOTE = (
    "Evidence only: this category is sensitive (L5/L6). "
    "No conclusion is drawn from it — review the raw items yourself."
)

LEVEL_LABELS = {
    Level.L1: "Identity anchors",
    Level.L2: "Activity metadata",
    Level.L3: "Cross-platform linkage",
    Level.L4: "Contact & location exposure",
    Level.L5: "Sensitive-category signals",
    Level.L6: "High-impact items",
}

_AWARENESS_GUIDANCE = [
    "Everything in an owner report is visible to anyone — no login or special tool is needed.",
    "Review your public bio and old posts for contact details you no longer want exposed.",
    "Linked external profiles (blogs, other platforms) reveal more when combined than alone.",
    "Timestamps reveal your active hours and rough timezone.",
    "If you requested an audit of an account you do not own: stop. This tool only produces detailed reports for verified owners.",
]


def render_awareness() -> dict:
    """Generic education about disclosure. No subject-specific data, by
    construction — this function takes no subject and no findings."""
    return {
        "type": "awareness",
        "subject": None,
        "guidance": list(_AWARENESS_GUIDANCE),
        "levels": [
            {"level": int(level), "label": LEVEL_LABELS[level]} for level in Level
        ],
        "findings": [],
    }


def render_rejection(subject: str) -> dict:
    return {
        "type": "rejected",
        "reason": "ownership_not_verified",
        "subject": subject,
        "awareness": render_awareness(),
    }


def _render_finding(finding) -> dict:
    item = {
        "id": finding.id,
        "category": finding.category,
        "level": int(finding.level),
        "level_label": LEVEL_LABELS[Level(finding.level)],
        "sensitivity": finding.sensitivity.value,
        "evidence": [
            {"field": e.field, "raw": e.raw, "source_url": e.source_url}
            for e in finding.evidence
        ],
    }
    if finding.sensitivity is Sensitivity.SENSITIVE:
        item["note"] = SENSITIVE_NOTE
    return item


def render_owner_report(subject: str, findings: list, taxonomy=None) -> dict:
    rendered = [
        _render_finding(f)
        for f in sorted(findings, key=lambda f: (int(f.level), f.category, f.id))
    ]
    return {
        "type": "owner_report",
        "subject": subject,
        "levels": [
            {"level": int(level), "label": LEVEL_LABELS[level]} for level in Level
        ],
        "findings": rendered,
    }
