# pii_engine

A self-audit disclosure-awareness engine. Prove you own an online identity, and the engine
shows you what that identity publicly discloses, classified by a 6-level taxonomy
(`TAXONOMY.md`). It is governed by `PROJECT_RULES.md`; rejected alternatives live in
`DECISIONS.md`.

## How it works

```
begin_verification(subject, platform)
    -> engine issues a nonce challenge
    -> you place the nonce in the account's public bio / pinned post
confirm_verification(challenge_id)
    -> engine re-fetches the public profile and confirms the nonce
    -> you receive an OwnershipProof (in-memory, expires, never persisted)

request_audit(subject, platform)
    -> without a valid proof: rejection (default) or generic awareness output
    -> with a valid proof:
         collect (Apify) -> normalize (representation-only) -> classify (taxonomy)
         -> owner report (sensitive categories: evidence only, no conclusions)
         -> store (reduced at storage time: only meta["domain"] persists)
```

## Setup

```bash
python -m venv .venv
.venv/Scripts/python -m pip install pytest   # Windows; use .venv/bin/python elsewhere
.venv/Scripts/python -m pytest               # run the test suite
```

Runtime code is **stdlib-only**. Configuration comes from the `.env` file in
this directory (loaded by `pii_engine.config`, which never prints values):

- `APIFY` — Apify API token (`APIFY_TOKEN` is also accepted). Get one from
  [Apify Console → Integrations](https://console.apify.com/account/integrations).
- `ACTOR_ID` — the Apify actor to run (single-actor mode). Configured for
  `scrape.badger~twitter-tweets-scraper` (the `owner/name` form works too — it
  is converted to the tilde form the API needs). The default input builder
  sends its "Advanced Search" mode with `from:{subject}` / `Latest`, so the
  ownership nonce may live in a **recent public post**, not only the bio. That
  actor returns tweets only (`text`/`full_text`, `created_at`, `username`,
  `user_name`, `urls`, …) — no bio, location, or avatar fields, so categories
  needing those simply won't fire unless you add a profile actor. Items with a
  `text` key are treated as posts, everything else as profiles; the raw field
  mapping lives in `PROFILE_SPEC` / `POST_SPEC` (`pii_engine/normalize.py`) if
  you switch actors.
- `USER_ID` — default audit subject. **A value here grants nothing**: ownership
  verification is still mandatory before any collection.
- `KIMI_API` — Kimi (Moonshot) API key, used by the **web UI** (`run_web.py`)
  for LLM-based tweet classification. Get one from [crof.ai](https://crof.ai)
  (this project's default `KIMI_BASE_URL`), or use Moonshot's own key instead.
  `KIMI_BASE_URL` and `KIMI_MODEL` optionally override the endpoint (default
  `https://crof.ai/v1`, or set to `https://api.moonshot.ai/v1` for Moonshot
  directly) and model (default `kimi-k3-eco`). The CLI runner does not use it.

## Web UI (footprint platform)

```bash
.venv/Scripts/python run_web.py --port 8000
# open http://127.0.0.1:8000
```

Arabic RTL UI: enter a Twitter handle → submit → public tweets are collected
via Apify → classified via the Kimi API (rule-based taxonomy fallback when
`KIMI_API` is unset) → a full OSINT footprint report is rendered in the
browser (profile header, attack-value summary, findings table F01…, activity
charts, mentioned accounts, external domains — mirroring the sample
`OSINT_Footprint_mogendy20.pdf`).

Collection defaults to **10,000 tweets** (effectively all for most accounts;
the actor bills per result). Tune with `MAX_RESULTS` in `.env`. Activity
stats, mentions, and domains use every collected tweet; the Kimi
classification samples the newest 80 (`MAX_TWEETS` in `pii_engine/kimi.py`).

**Note (DECISIONS.md D9):** by explicit owner decision this entry point skips
ownership verification and works for any handle. The Engine library defaults
are unchanged; reports live in memory only and are never persisted.

## Usage

Interactive runner (subject defaults to `USER_ID` from `.env`):

```bash
.venv/Scripts/python run_audit.py --platform twitter
```

It prints a nonce, waits for you to place it in the account's public bio,
verifies it, then runs the audit. Programmatic use:

```python
from pii_engine import Engine, FindingStore, ApifySource, NonceChallengeVerifier

source = ApifySource()                      # token from APIFY / APIFY_TOKEN
engine = Engine(source=source, store=FindingStore("findings.jsonl"),
                verifier=NonceChallengeVerifier(source.fetch_profile))
# require_verified_ownership defaults to True — leave it that way.

challenge = engine.begin_verification("my_handle", "twitter")
print(challenge.instruction)                # place challenge.nonce in your bio
proof = engine.confirm_verification(challenge.id)

report = engine.request_audit("my_handle", "twitter")
# -> {"type": "owner_report", "findings": [...]}   (sensitive: evidence-only)
# -> {"type": "rejected", ...}                     (no valid proof)
```

## Upgrade path

- **New categories**: follow the expansion specification in `TAXONOMY.md` §4.
- **New sources**: implement the source interface (`fetch_profile`, `collect`) next to
  `ApifySource`; the engine does not care where `RawRecord`s come from.
- **eTLD+1 storage reduction**: tighten `storage.to_storage_dict` once a Public Suffix List
  dependency is accepted (see `DECISIONS.md` D8).
- **`apify-client`**: swap the `urllib` transport for the official client if actor
  workflows outgrow run-sync calls (see `DECISIONS.md` D7).
- **New verifier mechanisms** (OAuth, DNS TXT for domains): implement the verifier
  interface (`begin_challenge` / `confirm_challenge` / `is_verified`) and pass it to
  `Engine`. The nonce verifier stays the default.

## Boundaries (short version)

- Ownership verification is always on by default; nothing bypasses it.
- Unverified subjects get awareness output, never findings.
- Sensitive categories render evidence only — no conclusions.
- Storage keeps only `meta["domain"]`; reduction happens at storage time.
- No third-party pivoting, ever.
