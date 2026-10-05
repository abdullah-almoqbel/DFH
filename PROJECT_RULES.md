# PROJECT_RULES.md

Project rules, architecture, and the normalization trap for `pii_engine`.

## 1. Purpose

`pii_engine` is a **self-audit awareness tool**. A person proves they own an online
identity, and the engine shows them what that identity publicly discloses, classified by a
6-level disclosure taxonomy (see `TAXONOMY.md`). It exists to answer one question for the
account owner: *"what can a stranger learn about me?"* — nothing more.

It is not a profiling tool. The rules below are what keep it that way.

## 2. Non-negotiable constraints

These constraints are the constitution of this project. Changing them requires an explicit
entry in `DECISIONS.md`.

1. `require_verified_ownership=True` **must remain the default** on `Engine`.
2. **No pathway may bypass, weaken, or silently override ownership verification.**
   - No environment variables, config files, or hidden flags that skip verification.
   - The `require_verified_ownership` flag itself only changes the *unverified experience*
     (rejection vs. generic awareness output). Verification state — never the flag — is what
     unlocks subject-specific output.
   - **Scoped exception (DECISIONS.md D9):** the standalone web UI (`run_web.py` /
     `pii_engine/web.py`) intentionally skips verification by explicit owner decision.
     The exception is confined to that entry point; every library default above is
     unchanged.
3. After taxonomy expansion, this default is the **main boundary between awareness-style
   output and profiling-style output**. Unverified subjects receive awareness output only;
   no subject-specific collection or findings.
4. For **sensitive categories** (taxonomy levels L5 and L6), show **supporting evidence
   only; do not emit a conclusion**. Rendered output for sensitive findings contains the
   matched raw evidence and nothing interpretive — no assessments, scores, or labels beyond
   the category name.
5. **Store only `meta["domain"]`** (the hostname of the source URL).
6. **Do not store** position, diagnosis, or comparable inferred details — nor raw evidence,
   full URLs, or profile content.
7. **Reduction must happen at storage time, not only at display time.** The storage layer
   whitelists fields; bypassing the report renderer must not leak anything.

Additional standing rules:

8. **Verify-first**: no subject-specific data collection runs before a valid ownership proof
   exists (see `DECISIONS.md` D3).
9. **No third-party pivoting**: people mentioned by the subject (friends, family, other
   handles) are never extracted as findings or new subjects.
10. **Fail upward**: ambiguous sensitivity classifies to the higher level; ambiguous runs
    fail closed (abort, store nothing).
11. Test fixtures are **synthetic**. Real footprint reports or real third-party data are
    never committed as fixtures.

## 3. Architecture

```
request_audit(subject, platform)
        |
        v
 OwnershipVerifier  --(no proof)-->  rejected (default)  or  awareness output
        | proof OK
        v
 ApifySource.collect()        (subject-specific collection — only past this line)
        v
 normalize.normalize_record   (representation-only; provenance enforced)
        v
 taxonomy.classify            (match evidence; sensitive = evidence-only)
        v
 report.render_owner_report   (display layer — reads in-memory findings)
        v
 storage.FindingStore.save    (storage-time reduction: only meta["domain"] persists)
```

Layers are independently enforceable: the store reduces even if the renderer is bypassed;
the renderer omits conclusions even for hand-built findings.

## 4. The normalization trap

Normalization is where well-meaning pipelines quietly turn into profiling pipelines. The
rule:

- Normalization may transform **representation only**: trim, case-fold, URL parsing,
  timestamp canonicalization.
- Normalization may **never add facts**: no extraction, no inference, no enrichment, no
  merging of identities.
- Every normalized field must carry **provenance** to a raw field, and `verify_provenance`
  recomputes each field from the raw record to prove it.
- Dedup/merge must **never silently drop** evidence: duplicates are reported as counts.
- Anything interpretive (regex extraction, term matching, inference) belongs in the
  **classification** layer, where it is tagged by category and level — never in
  normalization, where it would be laundered into "just data".

## 5. Storage

Persistent records contain exactly:

```json
{"id": "...", "subject": "...", "category": "...", "level": 1,
 "meta": {"domain": "example.com"}, "created_at": "..."}
```

`meta["domain"]` is the lowercased hostname of the source URL (eTLD+1 reduction is a
documented upgrade-path item, see `README.md`). Ownership proofs live in memory only and
are never persisted.

## 6. Change process

Any change to taxonomy levels, storage behavior, or ownership verification must:

1. Update the corresponding doc (`TAXONOMY.md` / this file / `DECISIONS.md`).
2. Add or update tests in `tests/test_engine.py` covering the change.
3. Be reviewed against the constraints in §2 before implementation.
