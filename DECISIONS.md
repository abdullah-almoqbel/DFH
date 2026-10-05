# DECISIONS.md

Rejected alternatives and the reasons they were rejected. **Do not re-propose these**
without a new amendment entry that argues against the recorded reasoning.

## D1 — Reduction at storage time, not display time

Rejected: reducing only in the report renderer.

If only the display layer reduces, every future consumer of stored data (exports, logs,
debug dumps, a new UI) must re-implement the reduction correctly, and any one of them can
leak. The store therefore whitelists fields itself (`to_storage_dict`), so persisted data is
safe regardless of who reads it.

## D2 — Ownership verification always gates detail

Rejected: optional/skippable verification via env var, config file, or hidden flag.

Any silent override converts the tool from self-audit to profiling with a one-line change
that reviewers may never notice. `require_verified_ownership` stays a constructor parameter
with default `True`, and it only selects the unverified experience (rejection vs. generic
awareness output). Neither setting produces subject-specific output without a valid proof.

## D3 — Verify-first collection

Rejected: collect-then-gate-output (collect the subject's data first, lock only the report
behind verification).

Collecting a non-consenting subject's data "just in case" already creates the harm the
ownership boundary exists to prevent (retention, logs, breach surface). With the default
configuration, no subject-specific collection runs before a valid proof exists. The
verification re-fetch reads only the public profile needed to confirm the nonce.

## D4 — Evidence-only for sensitive categories

Rejected: emitting conclusions, scores, or summaries for L5/L6 categories.

A conclusion ("subject is X", "subject supports Y") is precisely the profiling artifact this
tool must not produce, and it is also the least reliable output a keyword matcher can
produce. Sensitive findings render the matched raw evidence and an explicit note that no
conclusion is drawn.

## D5 — Store only `meta["domain"]`

Rejected: storing full source URLs, evidence content, positions, diagnoses, or other
inferred details.

A stored path (`/user/status/123`) or an inferred attribute is PII that outlives the
session and serves no purpose for an awareness tool. The hostname is sufficient for the
owner to recognize where a disclosure lives. Evidence hashes were considered for
tamper-evidence and deferred — minimalism wins until a concrete need exists.

## D6 — No third-party pivoting

Rejected: extracting people mentioned by the subject (friends, family, other handles) as
findings or as new audit subjects.

Mentioned people never consented to anything. A pivot feature is a people-search feature,
which is a different product with different ethics — out of scope here.

## D7 — Apify access via stdlib `urllib`

Deferred (not rejected): the official `apify-client` package.

Stdlib keeps the runtime dependency-free and the adapter auditable in one file. If actor
workflows grow (async runs, dataset pagination), adopting `apify-client` is an upgrade-path
item — see `README.md`.

## D8 — `meta["domain"]` is the hostname

Deferred (not rejected): eTLD+1 (registrable domain) reduction.

eTLD+1 reduces further (e.g. `blog.example.com` → `example.com`) but requires a Public
Suffix List dependency and update policy. Hostname via stdlib `urllib.parse` is the v1
choice; tightening is an upgrade-path item.

## D9 — Web UI without ownership verification (owner-sanctioned exception)

Accepted (2026-08-15, explicit project-owner decision, amending D2/D3/D6 for one
entry point): `run_web.py` serves a web UI that audits **any** Twitter handle
without the nonce ownership challenge, and its report includes a third-party
mentions section (aggregate counts of @handles the subject mentions) and
LLM-based classification via the Kimi API (`KIMI_API`, previously ignored).

Reasoning recorded: the owner explicitly requested this flow for the platform
UI, accepting that it converts the tool from verified self-audit into
arbitrary-account footprinting. The safeguards that survive the decision:

- The **Engine library is unchanged**: `require_verified_ownership=True` stays
  the default, and `run_audit.py` still enforces verification. The exception is
  isolated to the web entry point, which never calls `Engine.request_audit`.
- The web path **persists nothing**: reports are held in memory and lost on
  restart (no `FindingStore` writes, so D1/D5 storage reduction is moot there).
- Sensitive categories (L5/L6) remain **evidence-only**: the Kimi prompt
  (pii_engine/kimi.py) instructs verbatim quotes with no interpretation, and
  the renderer adds the same no-conclusion note (D4 preserved).
- The mentions section is aggregate statistics of the subject's own tweets;
  mentioned people are never turned into findings or new audit subjects.

If this exception is ever reconsidered, restore the nonce flow by wiring the
web handler through `Engine.begin_verification` / `confirm_verification`.
