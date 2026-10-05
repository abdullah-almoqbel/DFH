"""Test suite for pii_engine. All fixtures are synthetic (PROJECT_RULES.md §2.11);
no network, no real tokens, no real .env."""

from __future__ import annotations

import inspect
import json
from datetime import timedelta
from pathlib import Path

import pytest

from pii_engine import (
    ApifyConfigError,
    ApifySource,
    CategorySpec,
    Engine,
    Finding,
    FindingStore,
    Level,
    NonceChallengeVerifier,
    NormalizationError,
    NormalizedRecord,
    RawRecord,
    Sensitivity,
    Taxonomy,
    TaxonomyError,
    dedup,
    default_taxonomy,
    normalize_record,
    verify_provenance,
)

from pii_engine.models import utcnow
from pii_engine.normalize import POST_SPEC, PROFILE_SPEC
from pii_engine.storage import STORED_KEYS

FIXTURES = Path(__file__).parent / "fixtures"
PROFILE = json.loads((FIXTURES / "profile.json").read_text(encoding="utf-8"))
POSTS = json.loads((FIXTURES / "posts.json").read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Hermetic tests: real APIFY/ACTOR_ID/etc. in the shell must not leak in."""
    for var in ("APIFY_TOKEN", "APIFY", "ACTOR_ID", "USER_ID"):
        monkeypatch.delenv(var, raising=False)


# --------------------------------------------------------------------------
# fakes & helpers
# --------------------------------------------------------------------------


class FakeTransport:
    """Injectable Apify transport: no network. Routes by actor id in the URL."""

    def __init__(self, profile=None, posts=None, single_items=None):
        self.profile = profile if profile is not None else PROFILE
        self.posts = posts if posts is not None else POSTS
        self.single_items = single_items  # payload for any other actor id
        self.calls = []
        self.profile_extra = ""  # tests append the challenge nonce here

    def __call__(self, method, url, headers, body):
        self.calls.append({"method": method, "url": url, "body": body})
        if "profile-scraper" in url:
            profile = dict(self.profile)
            if self.profile_extra:
                profile["description"] = (
                    profile.get("description", "") + " " + self.profile_extra
                )
            return 200, json.dumps([profile]).encode()
        if "post-scraper" in url:
            return 200, json.dumps(self.posts).encode()
        if self.single_items is not None:
            items = json.loads(json.dumps(self.single_items))
            if self.profile_extra:
                for item in items:
                    item["description"] = (
                        item.get("description", "") + " " + self.profile_extra
                    )
            return 200, json.dumps(items).encode()
        raise AssertionError(f"unexpected URL: {url}")


def make_engine(transport, *, require_verified_ownership=True, clock=None):
    source = ApifySource(token="test-token", transport=transport)
    verifier = NonceChallengeVerifier(
        source.fetch_profile, **({"clock": clock} if clock else {})
    )
    return Engine(
        source=source,
        store=FindingStore(),
        verifier=verifier,
        require_verified_ownership=require_verified_ownership,
    )


def verify(engine, transport, subject="example_user", platform="twitter"):
    challenge = engine.begin_verification(subject, platform)
    transport.profile_extra = challenge.nonce
    proof = engine.confirm_verification(challenge.id)
    assert proof is not None
    return proof


def walk_keys(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield key
            yield from walk_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from walk_keys(item)


# --------------------------------------------------------------------------
# ownership verification (PROJECT_RULES.md §2.1–2.3)
# --------------------------------------------------------------------------


def test_require_verified_ownership_defaults_true():
    default = inspect.signature(Engine.__init__).parameters[
        "require_verified_ownership"
    ].default
    assert default is True


def test_unverified_request_rejected_and_collects_nothing():
    transport = FakeTransport()
    engine = make_engine(transport)
    report = engine.request_audit("example_user", "twitter")
    assert report["type"] == "rejected"
    assert report["reason"] == "ownership_not_verified"
    assert transport.calls == []  # verify-first: zero collection
    assert engine._store.all() == []


def test_unverified_request_awareness_only_when_flag_disabled():
    transport = FakeTransport()
    engine = make_engine(transport, require_verified_ownership=False)
    report = engine.request_audit("example_user", "twitter")
    assert report["type"] == "awareness"
    assert report["subject"] is None
    assert report["findings"] == []
    assert transport.calls == []
    assert engine._store.all() == []


def test_verified_request_produces_owner_report():
    transport = FakeTransport()
    engine = make_engine(transport)
    verify(engine, transport)
    report = engine.request_audit("example_user", "twitter")
    assert report["type"] == "owner_report"
    assert report["subject"] == "example_user"
    categories = {f["category"] for f in report["findings"]}
    assert {
        "identity-handle",
        "contact-email",
        "contact-phone",
        "location-geotag",
        "location-city-signal",
        "linkage-cross-platform",
        "sensitive-health",
        "sensitive-family-associates",
    } <= categories
    # storage happened, reduced
    stored = engine._store.all()
    assert len(stored) == len(report["findings"])
    for record in stored:
        assert set(record.keys()) == set(STORED_KEYS)
        assert set(record["meta"].keys()) == {"domain"}


def test_challenge_expiry_and_proof_expiry():
    now = [utcnow()]
    transport = FakeTransport()
    source = ApifySource(token="t", transport=transport)
    verifier = NonceChallengeVerifier(
        source.fetch_profile,
        challenge_ttl=timedelta(minutes=30),
        proof_ttl=timedelta(hours=1),
        clock=lambda: now[0],
    )
    challenge = verifier.begin_challenge("example_user", "twitter")
    now[0] += timedelta(minutes=31)
    assert verifier.confirm_challenge(challenge.id) is None  # expired challenge

    challenge = verifier.begin_challenge("example_user", "twitter")
    transport.profile_extra = challenge.nonce
    proof = verifier.confirm_challenge(challenge.id)
    assert proof is not None
    assert verifier.is_verified("example_user", "twitter") is True
    now[0] += timedelta(hours=2)
    assert verifier.is_verified("example_user", "twitter") is False  # expired proof


# --------------------------------------------------------------------------
# storage reduction (PROJECT_RULES.md §2.5–2.7)
# --------------------------------------------------------------------------


def test_storage_reduces_to_domain_only():
    store = FindingStore()
    finding = Finding(
        subject="example_user",
        category="sensitive-health",
        level=Level.L5,
        sensitivity=Sensitivity.SENSITIVE,
        evidence=[],
        meta={
            "source_url": "https://Blog.Example.COM/some/path?query=secret",
            "position": "nurse",
            "diagnosis": "must never persist",
        },
    )
    record = store.save(finding)
    assert set(record.keys()) == set(STORED_KEYS)
    assert record["meta"] == {"domain": "blog.example.com"}
    blob = json.dumps(record).lower()
    for forbidden in ("position", "diagnosis", "nurse", "/some/path", "query=secret"):
        assert forbidden not in blob


def test_sensitive_findings_render_evidence_only():
    transport = FakeTransport()
    engine = make_engine(transport)
    verify(engine, transport)
    report = engine.request_audit("example_user", "twitter")
    sensitive = [f for f in report["findings"] if f["sensitivity"] == "sensitive"]
    assert sensitive, "fixtures must produce sensitive findings"
    forbidden = {"conclusion", "assessment", "diagnosis", "score"}
    for item in sensitive:
        assert item["level"] >= 5
        assert item["evidence"], "sensitive finding must carry its evidence"
        assert item.get("note")
        assert forbidden.isdisjoint(set(walk_keys(item)))


# --------------------------------------------------------------------------
# normalization trap (PROJECT_RULES.md §4)
# --------------------------------------------------------------------------


def test_normalize_provenance_and_no_new_facts():
    record = RawRecord(
        platform="twitter",
        kind="profile",
        data=PROFILE,
        source_url="https://x.com/example_user",
        collected_at=utcnow(),
    )
    norm = normalize_record(record, PROFILE_SPEC)
    assert set(norm.fields) <= set(PROFILE_SPEC)
    assert verify_provenance(record, norm, PROFILE_SPEC) is True
    assert norm.fields["handle"] == "example_user"
    assert norm.fields["linked_urls"] == PROFILE["entities"]["urls"]


def test_normalized_record_requires_provenance():
    with pytest.raises(NormalizationError):
        NormalizedRecord(
            platform="twitter",
            kind="profile",
            fields={"handle": "x"},
            provenance={},  # missing provenance for 'handle'
            source_url="https://x.com/x",
        )


def test_unknown_transform_rejected():
    record = RawRecord("twitter", "profile", {"username": "x"}, "https://x.com/x", utcnow())
    with pytest.raises(NormalizationError):
        normalize_record(record, {"handle": ("username", "enrich-with-geoip")})


def test_dedup_counts_duplicates():
    record = RawRecord("twitter", "post", POSTS[0], "https://x.com/p/1", utcnow())

    a = normalize_record(record, POST_SPEC)
    b = normalize_record(record, POST_SPEC)
    result = dedup([a, b])
    assert len(result.records) == 1
    assert result.dropped_count == 1


# --------------------------------------------------------------------------
# taxonomy (TAXONOMY.md)
# --------------------------------------------------------------------------


def test_taxonomy_has_six_levels():
    assert [int(level) for level in Taxonomy.levels()] == [1, 2, 3, 4, 5, 6]
    taxonomy = default_taxonomy()
    assert {int(spec.level) for spec in taxonomy.categories()} == {1, 2, 3, 4, 5, 6}


def test_taxonomy_rejects_incomplete_or_inconsistent_specs():
    taxonomy = Taxonomy()
    with pytest.raises(TaxonomyError):  # no evidence fields
        taxonomy.register(CategorySpec("x1", Level.L1, Sensitivity.STANDARD, ()))
    with pytest.raises(TaxonomyError):  # L5 must be SENSITIVE
        taxonomy.register(
            CategorySpec("x2", Level.L5, Sensitivity.STANDARD, ("bio",))
        )
    with pytest.raises(TaxonomyError):  # SENSITIVE must sit at L5/L6
        taxonomy.register(
            CategorySpec("x3", Level.L2, Sensitivity.SENSITIVE, ("bio",))
        )
    with pytest.raises(TaxonomyError):  # unknown storage class
        taxonomy.register(
            CategorySpec("x4", Level.L1, Sensitivity.STANDARD, ("bio",), storage_class="full")
        )
    taxonomy.register(CategorySpec("ok", Level.L1, Sensitivity.STANDARD, ("bio",)))
    with pytest.raises(TaxonomyError):  # duplicate
        taxonomy.register(CategorySpec("ok", Level.L1, Sensitivity.STANDARD, ("bio",)))


# --------------------------------------------------------------------------
# apify adapter
# --------------------------------------------------------------------------


def test_apify_source_requires_token(monkeypatch):
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    transport = FakeTransport()
    with pytest.raises(ApifyConfigError):
        ApifySource(token=None, transport=transport)
    assert transport.calls == []


def test_apify_collect_maps_records():
    transport = FakeTransport()
    source = ApifySource(token="t", transport=transport)
    records = source.collect("example_user", "twitter")
    assert [r.kind for r in records] == ["profile", "post", "post"]
    assert all(r.platform == "twitter" for r in records)
    assert all("x.com" in r.source_url for r in records)


def test_apify_unknown_platform_fails_closed():
    transport = FakeTransport()
    source = ApifySource(token="t", transport=transport)
    with pytest.raises(ApifyConfigError):
        source.collect("example_user", "myspace")
    assert transport.calls == []


# --------------------------------------------------------------------------
# .env configuration (USER_ID / APIFY; KIMI_API ignored)
# --------------------------------------------------------------------------


def test_config_loader_reads_env_file(tmp_path):
    from pii_engine.config import (
        get_actor_id,
        get_apify_token,
        get_default_subject,
        load_env_file,
    )

    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        "USER_ID=example_user\n"
        "APIFY='token-123'\n"
        "ACTOR_ID=my/actor\n"
        "\n"
        "KIMI_API=sk-not-ours\n",
        encoding="utf-8",
    )
    env = load_env_file(env_file)
    assert get_default_subject(env) == "example_user"
    assert get_apify_token(env) == "token-123"
    assert get_actor_id(env) == "my/actor"
    assert load_env_file(tmp_path / "missing.env") == {}


def test_apify_source_accepts_APIFY_env_var(monkeypatch):
    monkeypatch.delenv("APIFY_TOKEN", raising=False)
    monkeypatch.setenv("APIFY", "env-token")
    source = ApifySource(transport=FakeTransport())
    assert source._token == "env-token"


def test_single_actor_mode_runs_one_actor_for_everything():
    items = [
        {"username": "example_user", "description": "bio text"},
        {"text": "a post", "url": "https://x.com/example_user/status/9"},
    ]
    transport = FakeTransport(single_items=items)
    source = ApifySource(token="t", transport=transport, actor_id="my/actor")
    profile = source.fetch_profile("example_user", "twitter")
    assert profile == {"items": items}  # whole payload searchable for the nonce
    records = source.collect("example_user", "twitter")
    assert [r.kind for r in records] == ["profile", "post"]  # classified per item
    assert all("my~actor" in c["url"] for c in transport.calls)


def test_actor_id_env_var_enables_single_actor_mode(monkeypatch):
    monkeypatch.setenv("ACTOR_ID", "env/actor")
    transport = FakeTransport(single_items=[])
    source = ApifySource(token="t", transport=transport)
    source.collect("example_user", "twitter")
    assert transport.calls and "env~actor" in transport.calls[0]["url"]


def test_explicit_actor_id_beats_env(monkeypatch):
    monkeypatch.setenv("ACTOR_ID", "env/actor")
    source = ApifySource(token="t", transport=FakeTransport(), actor_id="param/actor")
    assert source._actor_for("twitter", "profile") == "param/actor"


# --------------------------------------------------------------------------
# ScrapeBadger twitter-tweets-scraper integration
# --------------------------------------------------------------------------


def test_default_input_builder_targets_subject_latest():
    transport = FakeTransport(single_items=[])
    source = ApifySource(
        token="t", transport=transport, actor_id="scrape.badger~twitter-tweets-scraper"
    )
    source.collect("example_user", "twitter")
    body = json.loads(transport.calls[0]["body"].decode())
    assert body == {
        "mode": "Advanced Search",
        "query": "from:example_user",
        "query_type": "Latest",
        "max_results": 1000,
    }


def test_actor_id_slash_form_converted_to_tilde():
    transport = FakeTransport(single_items=[])
    source = ApifySource(
        token="t", transport=transport, actor_id="scrape.badger/twitter-tweets-scraper"
    )
    source.collect("example_user", "twitter")
    assert "acts/scrape.badger~twitter-tweets-scraper/" in transport.calls[0]["url"]


def test_post_spec_schema_fallbacks():
    record = RawRecord(
        "twitter",
        "post",
        {
            "full_text": "Hello World",
            "created_at": "2024-01-01T00:00:00+00:00",
            "user": {"screen_name": "example_user", "name": "Example User"},
        },
        "https://x.com/p/1",
        utcnow(),
    )
    norm = normalize_record(record, POST_SPEC)
    assert norm.fields["text"] == "Hello World"  # full_text preferred
    assert norm.fields["handle"] == "example_user"  # nested user.screen_name
    assert norm.fields["display_name"] == "Example User"
    assert verify_provenance(record, norm, POST_SPEC) is True

    legacy = RawRecord("twitter", "post", {"text": "Only Legacy"}, "https://x.com/p/2", utcnow())
    assert normalize_record(legacy, POST_SPEC).fields["text"] == "Only Legacy"


def test_engine_end_to_end_with_tweets_actor():
    tweets = [
        {
            "text": "Back from the hospital after a long week.",
            "created_at": "2024-05-01T09:00:00+00:00",
            "url": "https://x.com/example_user/status/1",
            "username": "example_user",
            "user_name": "Example User",
        },
        {
            "text": "Reach me at example.user@example.com",
            "created_at": "2024-05-02T10:30:00+00:00",
            "url": "https://x.com/example_user/status/2",
            "username": "example_user",
        },
    ]
    transport = FakeTransport(single_items=tweets)
    source = ApifySource(
        token="t", transport=transport, actor_id="scrape.badger~twitter-tweets-scraper"
    )
    engine = Engine(
        source=source,
        store=FindingStore(),
        verifier=NonceChallengeVerifier(source.fetch_profile),
    )
    verify(engine, transport)  # nonce found anywhere in the tweets payload
    report = engine.request_audit("example_user", "twitter")
    assert report["type"] == "owner_report"
    categories = {f["category"] for f in report["findings"]}
    assert {"identity-handle", "activity-cadence", "contact-email", "sensitive-health"} <= categories
    for record in engine._store.all():
        assert set(record["meta"].keys()) == {"domain"}
        assert record["meta"]["domain"] == "x.com"
