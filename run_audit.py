"""Interactive audit runner.

Loads configuration from .env (USER_ID, APIFY — see README.md), verifies
ownership of the subject via the nonce challenge, then runs the audit and
stores reduced findings.

    .venv/Scripts/python run_audit.py [--subject HANDLE] [--platform twitter]

The subject defaults to USER_ID from .env. Ownership verification is mandatory:
you will be asked to place a nonce in the account's public bio before any
collection happens, and nothing is collected if verification fails
(PROJECT_RULES.md §2). KIMI_API is used by the web UI (run_web.py), not by
this runner.
"""

from __future__ import annotations

import argparse
import json
import sys

from pii_engine import ApifySource, Engine, FindingStore, NonceChallengeVerifier
from pii_engine.config import (
    apply_env,
    get_actor_id,
    get_apify_token,
    get_default_subject,
    load_env_file,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--subject", default=None, help="default: USER_ID from .env")
    parser.add_argument("--platform", default="twitter")
    parser.add_argument("--store", default="findings.jsonl")
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args()

    env = load_env_file(args.env_file)
    apply_env(env)

    subject = args.subject or get_default_subject(env)
    if not subject:
        print("No subject: pass --subject or set USER_ID in .env", file=sys.stderr)
        return 2
    token = get_apify_token(env)
    if not token:
        print(
            "No Apify token: set APIFY in .env (or APIFY_TOKEN in the environment)",
            file=sys.stderr,
        )
        return 2

    # ACTOR_ID from .env selects single-actor mode; otherwise per-platform
    # actors from DEFAULT_ACTORS (pii_engine/apify_source.py) are used.
    source = ApifySource(token=token, actor_id=get_actor_id(env))
    engine = Engine(
        source=source,
        store=FindingStore(args.store),
        verifier=NonceChallengeVerifier(source.fetch_profile),
    )

    challenge = engine.begin_verification(subject, args.platform)
    print(challenge.instruction)
    input("Press Enter once the nonce is in the bio...")
    proof = engine.confirm_verification(challenge.id)
    if proof is None:
        print(
            "Verification failed (nonce not found or challenge expired). "
            "Nothing was collected.",
            file=sys.stderr,
        )
        return 1

    report = engine.request_audit(subject, args.platform)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    print(f"\nReduced findings appended to {args.store}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
