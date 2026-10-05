# TAXONOMY.md

The 6-level disclosure taxonomy and the expansion specification.

## 1. Levels

Disclosure sensitivity increases with level. Levels L5 and L6 are **sensitive**; everything
below is **standard**.

| Level | Class | What it covers | Examples | Sensitive |
|-------|-------|----------------|----------|-----------|
| L1 | Identity anchors | Public naming/presentation of the account | handle, display name, avatar, bio text | no |
| L2 | Activity metadata | Behavioral shape of the account | account age, post/follower counts, posting cadence, active-hours/timestamps | no |
| L3 | Cross-platform linkage | Where else the identity appears | same handle on other platforms, linked external domains | no |
| L4 | Contact & location exposure | Direct reachability and whereabouts signals | email addresses, phone numbers, geotags, city-level location text | no |
| L5 | Sensitive-category signals | Content touching protected/intimate life areas | health, religion, politics, family & associates, finances | **yes** |
| L6 | High-impact items | Things that enable direct harm if abused | precise home address, government IDs, leaked credentials | **yes** |

Consistency rule (enforced in code): a category at L5/L6 **must** be declared
`SENSITIVE`, and a `SENSITIVE` category **must** sit at L5 or L6. Ambiguous sensitivity
classifies **upward**.

## 2. Categories (v1)

| Category | Level | Evidence fields | Match basis |
|----------|-------|-----------------|-------------|
| `identity-handle` | L1 | `handle` | presence |
| `identity-display-name` | L1 | `display_name` | presence |
| `identity-bio` | L1 | `bio` | presence |
| `identity-avatar` | L1 | `avatar_url` | presence |
| `activity-account-age` | L2 | `created_at` | presence |
| `activity-volume` | L2 | `post_count`, `follower_count` | presence |
| `activity-cadence` | L2 | `posted_at` | presence |
| `activity-timezone-inference` | L2 | `posted_at` | presence (timestamps shown as evidence) |
| `linkage-cross-platform` | L3 | `cross_platform_handles` | presence |
| `linkage-external-domain` | L3 | `linked_urls` | presence |
| `contact-email` | L4 | `bio`, `text` | regex extraction (classification layer) |
| `contact-phone` | L4 | `bio`, `text` | regex extraction (classification layer) |
| `location-geotag` | L4 | `geotag` | presence |
| `location-city-signal` | L4 | `location_text` | presence |
| `sensitive-health` | L5 | `bio`, `text` | term list (evidence = raw snippet only) |
| `sensitive-religion` | L5 | `bio`, `text` | term list (evidence = raw snippet only) |
| `sensitive-politics` | L5 | `bio`, `text` | term list (evidence = raw snippet only) |
| `sensitive-family-associates` | L5 | `bio`, `text` | term list (evidence = raw snippet only) |
| `sensitive-finances` | L5 | `bio`, `text` | term list (evidence = raw snippet only) |
| `highimpact-home-address` | L6 | `bio`, `text` | address-pattern regex (evidence = raw snippet only) |
| `highimpact-government-id` | L6 | `government_ids` | presence |
| `highimpact-credential-leak` | L6 | `leaked_credentials` | presence |

Term lists live in `pii_engine/taxonomy.py` and are deliberately minimal and reviewable.
They produce **evidence matches, not interpretations**.

## 3. Sensitive-category rendering rule

For every finding at L5/L6:

- The report shows the **supporting evidence only**: the raw matched snippets with their
  source URLs.
- The report **never emits a conclusion**: no "is religious", "supports X", "has condition
  Y", no scores, no summaries. The rendered item carries a `note` stating that no
  conclusion is drawn.
- Standard-level findings follow the same evidence-first shape; the constraint is absolute
  for sensitive levels and structural everywhere.

## 4. Expansion specification

Adding a **category**:

1. Choose its level per §1. If unsure about sensitivity, classify upward.
2. Declare a `CategorySpec` with: `name`, `level`, `sensitivity`, `evidence_fields`
   (non-empty), `storage_class` (only `"reduced"` is accepted), and optionally `terms` or a
   custom `matcher`.
3. Registration is validated by `Taxonomy.register`; incomplete or inconsistent specs raise
   `TaxonomyError`.
4. Add tests covering the new category's matching and (if sensitive) its evidence-only
   rendering.

Adding a **level**:

1. Requires an amendment entry in `DECISIONS.md` justifying why existing levels cannot
   express the new class.
2. Update the `Level` enum, the sensitivity boundary (`SENSITIVE_MIN_LEVEL`) if affected,
   this document, and all level-count tests.

Removing or re-leveling a category follows the same amendment process as adding a level —
level assignments are part of the safety boundary, not cosmetic metadata.
