"""Ownership verification: the boundary between awareness and profiling.

`require_verified_ownership=True` must remain the default, and no pathway may
bypass, weaken, or silently override verification (PROJECT_RULES.md §2). This
module implements the nonce-challenge mechanism: the requester proves control
of (subject, platform) by placing a nonce in the account's public bio.
"""

from __future__ import annotations

import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from .models import OwnershipProof, utcnow


class OwnershipError(RuntimeError):
    pass


@dataclass(frozen=True)
class Challenge:
    id: str
    subject: str
    platform: str
    nonce: str
    instruction: str
    expires_at: datetime


class NonceChallengeVerifier:
    """Verify ownership via a nonce placed in the public profile.

    `profile_fetcher(subject, platform) -> dict` fetches the *public profile
    only* — never the full dataset (DECISIONS.md D3). Proofs are held in memory
    and expire; they are never persisted.
    """

    def __init__(
        self,
        profile_fetcher,
        *,
        challenge_ttl: timedelta = timedelta(minutes=30),
        proof_ttl: timedelta = timedelta(hours=24),
        clock=utcnow,
        nonce_factory=None,
    ):
        self._fetch = profile_fetcher
        self._challenge_ttl = challenge_ttl
        self._proof_ttl = proof_ttl
        self._clock = clock
        self._nonce_factory = nonce_factory or (lambda: secrets.token_urlsafe(16))
        self._pending: dict[str, Challenge] = {}
        self._proofs: dict[tuple, OwnershipProof] = {}

    def begin_challenge(self, subject: str, platform: str) -> Challenge:
        nonce = self._nonce_factory()
        challenge = Challenge(
            id=uuid.uuid4().hex,
            subject=subject,
            platform=platform,
            nonce=nonce,
            instruction=(
                f"Prove ownership of {platform}:{subject}: place the token "
                f"{nonce!r} in the account's public bio or a recent public "
                "post, then confirm. Remove it after verification."
            ),
            expires_at=self._clock() + self._challenge_ttl,
        )
        self._pending[challenge.id] = challenge
        return challenge

    def confirm_challenge(self, challenge_id: str) -> OwnershipProof | None:
        challenge = self._pending.get(challenge_id)
        if challenge is None:
            raise OwnershipError(f"unknown challenge {challenge_id!r}")
        if self._clock() >= challenge.expires_at:
            del self._pending[challenge_id]
            return None
        profile = self._fetch(challenge.subject, challenge.platform)
        if challenge.nonce not in str(profile):
            return None  # challenge stays open until it expires
        del self._pending[challenge_id]
        now = self._clock()
        proof = OwnershipProof(
            subject=challenge.subject,
            platform=challenge.platform,
            verified_at=now,
            expires_at=now + self._proof_ttl,
        )
        self._proofs[(proof.subject, proof.platform)] = proof
        return proof

    def is_verified(self, subject: str, platform: str) -> bool:
        proof = self._proofs.get((subject, platform))
        if proof is None:
            return False
        if not proof.is_valid(self._clock()):
            del self._proofs[(subject, platform)]
            return False
        return True
