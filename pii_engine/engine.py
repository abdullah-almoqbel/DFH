"""Orchestrator. Verifies ownership before any subject-specific collection
(verify-first, DECISIONS.md D3), then runs the pipeline and stores reduced
findings.

`require_verified_ownership` defaults to True and only selects the unverified
experience: rejection (True) or generic awareness output (False). Neither path
collects data or emits findings for an unverified subject — verification state,
never this flag, unlocks subject-specific output (PROJECT_RULES.md §2).
"""

from __future__ import annotations

from .normalize import SPECS_BY_KIND, dedup, normalize_record
from .ownership import NonceChallengeVerifier
from .report import render_awareness, render_owner_report, render_rejection
from .taxonomy import classify, default_taxonomy


class Engine:
    def __init__(
        self,
        *,
        source,
        store,
        verifier=None,
        taxonomy=None,
        require_verified_ownership: bool = True,
    ):
        self._source = source
        self._store = store
        self._verifier = verifier or NonceChallengeVerifier(source.fetch_profile)
        self._taxonomy = taxonomy or default_taxonomy()
        self.require_verified_ownership = require_verified_ownership

    # --- verification -----------------------------------------------------

    def begin_verification(self, subject: str, platform: str):
        return self._verifier.begin_challenge(subject, platform)

    def confirm_verification(self, challenge_id: str):
        return self._verifier.confirm_challenge(challenge_id)

    # --- audit ------------------------------------------------------------

    def request_audit(self, subject: str, platform: str) -> dict:
        if not self._verifier.is_verified(subject, platform):
            if self.require_verified_ownership:
                return render_rejection(subject)
            return render_awareness()

        raw_records = self._source.collect(subject, platform)
        normalized = []
        for record in raw_records:
            spec = SPECS_BY_KIND.get(record.kind)
            if spec is None:
                continue  # unknown record kinds are skipped, never guessed at
            normalized.append(normalize_record(record, spec))
        unique = dedup(normalized)

        findings = classify(subject, unique.records, self._taxonomy)
        for finding in findings:
            self._store.save(finding)

        report = render_owner_report(subject, findings, self._taxonomy)
        report["stats"] = {
            "records": len(normalized),
            "duplicates_dropped": unique.dropped_count,
            "findings": len(findings),
        }
        return report
