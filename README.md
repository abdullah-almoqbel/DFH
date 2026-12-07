# pii_engine

A self-audit disclosure-awareness engine. Prove you own an online identity, and the engine
shows you what that identity publicly discloses, classified by a 6-level taxonomy
(`TAXONOMY.md`). Governed by `PROJECT_RULES.md`; rejected alternatives live in `DECISIONS.md`.

## How it works

```
begin_verification(subject, platform)  -> place a nonce in your public bio/post
confirm_verification(challenge_id)      -> engine confirms it -> OwnershipProof (in-memory only)
request_audit(subject, platform)
    -> no valid proof: rejected (or generic awareness output)
    -> valid proof:  collect (Apify) -> classify (taxonomy) -> owner report (sensitive: evidence only)
                      -> store (reduced at storage time: only meta["domain"] persists)
```

## Setup

```bash
python -m venv .venv
.venv/Scripts/python -m pip install pytest   # Windows; use .venv/bin/python elsewhere
.venv/Scripts/python -m pytest               # run the test suite
```

Copy `.env.example` to `.env` and fill in:

- `APIFY` — Apify API token. Get one from [Apify Console → Integrations](https://console.apify.com/account/integrations).
- `ACTOR_ID` — the Apify actor to run (default: a Twitter tweets scraper; returns tweets only, no bio/avatar fields).
- `USER_ID` — default audit subject (grants nothing — ownership verification is still required).
- `API_KEY` — W&B Inference API key for the web UI's Kimi classification (`KIMI_BASE_URL=https://api.inference.wandb.ai/v1`, `KIMI_MODEL=moonshotai/Kimi-K2.6` are the defaults). Optional — falls back to rule-based classification.

Step-by-step run instructions: see [RUNNING.md](RUNNING.md).

Runtime code is stdlib-only; `.env` values are never printed.

## Running it

**Web UI** (Arabic RTL, no ownership check — see `DECISIONS.md` D9):

```bash
.venv/Scripts/python run_web.py --port 8000   # open http://127.0.0.1:8000
```

Enter a Twitter handle → tweets are collected via Apify, classified via Kimi (or rule-based
fallback), and a full OSINT footprint report renders in the browser. Defaults to collecting
10,000 tweets (tune with `MAX_RESULTS` in `.env`); reports are in-memory only.

**CLI** (requires ownership verification):

```bash
.venv/Scripts/python run_audit.py --platform twitter
```

Prints a nonce, waits for you to place it in your bio, verifies it, then runs the audit.

Programmatic use:

```python
from pii_engine import Engine, FindingStore, ApifySource, NonceChallengeVerifier

source = ApifySource()
engine = Engine(source=source, store=FindingStore("findings.jsonl"),
                verifier=NonceChallengeVerifier(source.fetch_profile))

challenge = engine.begin_verification("my_handle", "twitter")
print(challenge.instruction)
proof = engine.confirm_verification(challenge.id)
report = engine.request_audit("my_handle", "twitter")
```

## Boundaries

- Ownership verification is always on by default; nothing bypasses it.
- Unverified subjects get awareness output, never findings.
- Sensitive categories render evidence only — no conclusions.
- Storage keeps only `meta["domain"]`; no third-party pivoting, ever.

See `DECISIONS.md` for rejected alternatives and `TAXONOMY.md` §4 for adding new categories.
