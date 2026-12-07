"""Tests for the web footprint pipeline (kimi.py, footprint.py, web.py).
All fixtures are synthetic (PROJECT_RULES.md §2.11); no network — every
transport is injected."""

from __future__ import annotations

import json
import threading
import urllib.request

import pytest

from pii_engine.footprint import (
    build_report,
    compute_activity,
    extract_domains,
    extract_mentions,
    parse_tweet_time,
)
from pii_engine.kimi import (
    KimiClient,
    KimiConfigError,
    KimiRequestError,
    classify_tweets,
)
from pii_engine.models import RawRecord, utcnow
from pii_engine.web import (
    create_server,
    render_form,
    render_report,
    run_audit_job,
    sanitize_username,
)


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ("API_KEY", "KIMI_API", "KIMI_BASE_URL", "KIMI_MODEL"):
        monkeypatch.delenv(var, raising=False)


def make_post(text, created_at="2026-08-01T12:00:00Z", **extra):
    post = {"text": text, "created_at": created_at, "username": "testsubject"}
    post.update(extra)
    return post


# --------------------------------------------------------------------------
# footprint.py — parsing & extraction
# --------------------------------------------------------------------------


def test_parse_tweet_time_iso_and_legacy():
    assert parse_tweet_time("2026-08-01T12:00:00Z").hour == 12
    legacy = parse_tweet_time("Wed Apr 14 12:11:43 +0000 2021")
    assert legacy is not None and legacy.year == 2021 and legacy.hour == 12


def test_parse_tweet_time_garbage_returns_none():
    assert parse_tweet_time("not a date") is None
    assert parse_tweet_time("") is None
    assert parse_tweet_time(None) is None


def test_extract_mentions_from_field_and_text():
    tweet = make_post("hi", user_mentions=[{"screen_name": "Friend1"}, "friend2"])
    assert extract_mentions(tweet, "testsubject") == ["Friend1", "friend2"]
    tweet = make_post("thanks @SomeOne and @other_one!")
    assert extract_mentions(tweet, "testsubject") == ["SomeOne", "other_one"]


def test_extract_mentions_excludes_subject():
    tweet = make_post("I am @TestSubject and hi @friend")
    assert extract_mentions(tweet, "testsubject") == ["friend"]


def test_extract_domains_variants():
    tweet = make_post(
        "see https://blog.example.com/post",
        urls=[{"expanded_url": "https://www.SubStack.com/x"}, "https://t.co/abc"],
    )
    domains = extract_domains(tweet)
    assert "blog.example.com" in domains
    assert "substack.com" in domains  # www. stripped, lowercased
    assert "t.co" in domains


def test_compute_activity_hours_months_clients():
    tweets = [
        make_post("a", "2026-08-01T05:00:00Z", source="<a href='x'>Twitter for Android</a>"),
        make_post("b", "2026-08-01T05:30:00Z", source="Twitter for iPhone"),
        make_post("c", "2026-07-15T22:00:00Z"),
        make_post("d", "garbage-date"),
    ]
    activity = compute_activity(tweets)
    assert activity["hours"][5] == 2
    assert activity["hours"][22] == 1
    assert ("2026-08", 2) in activity["months"]
    assert ("2026-07", 1) in activity["months"]
    assert ("Twitter for Android", 1) in activity["clients"]
    assert ("Twitter for iPhone", 1) in activity["clients"]
    assert activity["parsed_failures"] == 1
    # clients_by_month: Android used in 2026-08
    assert "Twitter for Android" in activity["clients_by_month"]
    assert ("2026-08", 1) in activity["clients_by_month"]["Twitter for Android"]
    # weekdays: 2026-08-01 is Saturday (5), 2026-07-15 is Wednesday (2)
    assert activity["weekdays"][5] == 2  # Saturday
    assert activity["weekdays"][2] == 1  # Wednesday


# --------------------------------------------------------------------------
# footprint.py — report assembly
# --------------------------------------------------------------------------


def test_build_report_from_kimi_data():
    tweets = [
        make_post("email me at me@example.com", "2026-08-01T10:00:00Z", user_name="Tester"),
        make_post("hi @friend", "2026-08-02T11:00:00Z"),
    ]
    kimi_data = {
        "subject_summary": "ملخص تجريبي",
        "attack_value": ["نقطة أولى"],
        "findings": [
            {"category": "sensitive-health", "level": 5, "title_ar": "صحة",
             "evidence": ["quote one"]},
            {"category": "contact-email", "level": 4, "title_ar": "بريد",
             "evidence": ["me@example.com"]},
        ],
    }
    report = build_report("testsubject", tweets, kimi_data=kimi_data)
    assert report["kimi_used"] is True
    assert report["summary"] == "ملخص تجريبي"
    assert report["attack_value"] == ["نقطة أولى"]
    # sorted by level: L4 contact-email first, then L5
    assert [f["id"] for f in report["findings"]] == ["F01", "F02"]
    assert report["findings"][0]["category"] == "contact-email"
    assert report["findings"][1]["sensitive"] is True
    assert report["findings"][0]["confidence"] == "medium"  # default when missing
    assert report["profile"]["display_name"] == "Tester"
    assert report["profile"]["tweets_analyzed"] == 2
    assert report["mentions"] == [("friend", 1)]


def test_build_report_coerces_bad_kimi_output():
    kimi_data = {
        "findings": [
            {"category": "x", "level": 99, "evidence": ["q"]},      # level clamped
            {"category": "no-evidence", "level": 2},                # dropped
            "not-a-dict",                                           # dropped
            {"category": "y", "level": "bad", "evidence": "quote"}, # level default 1
        ]
    }
    report = build_report("s", [make_post("t")], kimi_data=kimi_data)
    levels = [f["level"] for f in report["findings"]]
    assert levels == [1, 6]  # "bad" -> 1, 99 -> clamped to 6
    assert all(f["evidence"] for f in report["findings"])


def test_build_report_rule_based_fallback():
    from pii_engine.models import Evidence, Finding, Level, Sensitivity

    finding = Finding(
        subject="s",
        category="contact-email",
        level=Level.L4,
        sensitivity=Sensitivity.STANDARD,
        evidence=[Evidence(field="text", raw="mail me x@y.com", source_url="u")],
    )
    report = build_report("s", [make_post("mail me x@y.com")], rule_findings=[finding])
    assert report["kimi_used"] is False
    assert report["findings"][0]["category"] == "contact-email"
    assert report["findings"][0]["evidence"] == ["mail me x@y.com"]


# --------------------------------------------------------------------------
# kimi.py — client
# --------------------------------------------------------------------------


def _chat_transport(payload, status=200):
    def transport(method, url, headers, body):
        return status, json.dumps(payload).encode()

    return transport


def test_kimi_client_requires_key():
    with pytest.raises(KimiConfigError):
        KimiClient(api_key="")


def test_kimi_chat_json_success():
    payload = {"choices": [{"message": {"content": '{"a": 1}'}}]}
    client = KimiClient(api_key="k", transport=_chat_transport(payload))
    assert client.chat_json("sys", "user") == {"a": 1}


def test_kimi_chat_json_tolerates_prose_and_fences():
    content = 'Sure! Here you go:\n```json\n{"a": 2}\n```'
    payload = {"choices": [{"message": {"content": content}}]}
    client = KimiClient(api_key="k", transport=_chat_transport(payload))
    assert client.chat_json("sys", "user") == {"a": 2}


def test_kimi_chat_json_http_error():
    body = b'{"error":{"message":"Invalid Authentication"}}'
    client = KimiClient(
        api_key="k",
        transport=lambda method, url, headers, req_body: (401, body),
    )
    with pytest.raises(KimiRequestError, match="Invalid Authentication"):
        client.chat_json("sys", "user")


def test_kimi_chat_json_bad_shape():
    client = KimiClient(api_key="k", transport=_chat_transport({"unexpected": 1}))
    with pytest.raises(KimiRequestError):
        client.chat_json("sys", "user")


def test_classify_tweets_prompt_contents():
    captured = {}

    def transport(method, url, headers, body):
        captured["body"] = json.loads(body.decode())
        captured["auth"] = headers.get("Authorization")
        return 200, json.dumps(
            {"choices": [{"message": {"content": '{"findings": []}'}}]}
        ).encode()

    client = KimiClient(api_key="secret-key", transport=transport)
    result = classify_tweets(client, "target", [make_post("hello world tweet")])
    assert result == {"findings": []}
    user_message = captured["body"]["messages"][1]["content"]
    assert "@target" in user_message
    assert "hello world tweet" in user_message
    assert captured["auth"] == "Bearer secret-key"


# --------------------------------------------------------------------------
# web.py — helpers & rendering
# --------------------------------------------------------------------------


def test_sanitize_username():
    assert sanitize_username("@user_name") == "user_name"
    assert sanitize_username("  plain  ") == "plain"
    assert sanitize_username("bad name!") is None
    assert sanitize_username("") is None


def test_render_form_is_rtl_arabic():
    page = render_form()
    assert 'dir="rtl"' in page
    assert 'name="username"' in page


def test_render_report_escapes_evidence():
    report = build_report(
        "s",
        [make_post("x")],
        kimi_data={
            "findings": [
                {"category": "c", "level": 4, "title_ar": "t",
                 "evidence": ["<script>alert(1)</script>"]}
            ]
        },
    )
    page = render_report(report)
    assert "<script>alert(1)</script>" not in page
    assert "&lt;script&gt;" in page
    assert "F01" in page
    assert 'dir="rtl"' in page


def test_render_report_shows_confidence_and_download():
    report = build_report(
        "s",
        [make_post("x")],
        kimi_data={
            "findings": [
                {"category": "c", "level": 4, "title_ar": "t",
                 "confidence": "high", "evidence": ["quote"]}
            ]
        },
    )
    page = render_report(report)
    assert "موثوقية" in page  # confidence column header
    assert "عالية" in page   # confidence label
    assert "/download/" in page  # download button


def test_build_xlsx_produces_valid_zip():
    import io
    import zipfile

    from pii_engine.excel import build_xlsx

    report = build_report(
        "s",
        [make_post("x", "2026-08-01T10:00:00Z", source="Twitter for Android")],
        kimi_data={
            "subject_summary": "ملخص",
            "findings": [
                {"category": "c", "level": 4, "title_ar": "t",
                 "confidence": "high", "evidence": ["quote"]}
            ],
        },
    )
    raw = build_xlsx(report)
    assert raw[:2] == b"PK"  # ZIP magic
    archive = zipfile.ZipFile(io.BytesIO(raw))
    names = archive.namelist()
    assert "[Content_Types].xml" in names
    assert "xl/workbook.xml" in names
    assert any("sheet" in n for n in names)


# --------------------------------------------------------------------------
# end-to-end: run_audit_job and the HTTP server (injected fakes, no network)
# --------------------------------------------------------------------------


class FakeSource:
    def __init__(self, posts):
        self._posts = posts

    def collect(self, subject, platform):
        return [
            RawRecord("twitter", "post", dict(p), "https://x.com/s", utcnow())
            for p in self._posts
        ]


class FakeKimi:
    def chat_json(self, system, user):
        return {
            "subject_summary": "ملخص",
            "attack_value": ["نقطة"],
            "findings": [
                {"category": "contact-email", "level": 4, "title_ar": "بريد",
                 "evidence": ["mail me x@y.com"]}
            ],
        }


def test_run_audit_job_with_kimi():
    source = FakeSource([make_post("mail me x@y.com")])
    report = run_audit_job("s", source=source, kimi_client=FakeKimi())
    assert report["kimi_used"] is True
    assert report["findings"][0]["id"] == "F01"


def test_run_audit_job_rule_fallback():
    source = FakeSource([make_post("mail me x@y.com")])
    report = run_audit_job("s", source=source, kimi_client=None)
    assert report["kimi_used"] is False
    categories = [f["category"] for f in report["findings"]]
    assert "contact-email" in categories


class FailingKimi:
    def chat_json(self, system, user):
        raise RuntimeError("Kimi API returned HTTP 401: Invalid Authentication")


def test_run_audit_job_kimi_failure_falls_back():
    source = FakeSource([make_post("mail me x@y.com")])
    report = run_audit_job("s", source=source, kimi_client=FailingKimi())
    assert report["kimi_used"] is False
    assert "401" in report["kimi_error"]
    categories = [f["category"] for f in report["findings"]]
    assert "contact-email" in categories  # rule-based results still produced
    page = render_report(report)
    assert "فشل تصنيف Kimi" in page  # failure banner, not the "key unset" one


def test_http_server_end_to_end():
    source = FakeSource([make_post("mail me x@y.com", user_name="Tester")])
    server = create_server(0, source=source, kimi_client=FakeKimi())
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        # form page
        with urllib.request.urlopen(base + "/") as resp:
            assert 'name="username"' in resp.read().decode()
        # submit -> redirect -> status page (urllib follows the 303)
        data = b"username=testsubject"
        request = urllib.request.Request(base + "/audit", data=data, method="POST")
        with urllib.request.urlopen(request, timeout=10) as resp:
            final_url = resp.geturl()
            body = resp.read().decode()
        assert "/audit/" in final_url
        # poll until the background job finishes
        for _ in range(50):
            if "جدول النتائج" in body:
                break
            import time

            time.sleep(0.1)
            with urllib.request.urlopen(final_url, timeout=10) as resp:
                body = resp.read().decode()
        assert "جدول النتائج" in body
        assert "F01" in body
        assert "mail me x@y.com" in body
        assert "Tester" in body
    finally:
        server.shutdown()
        server.server_close()


# --------------------------------------------------------------------------
# kimi.py — reasoning-model hardening
# --------------------------------------------------------------------------


def test_kimi_sends_max_tokens_and_reports_truncation():
    sent = {}

    def transport(method, url, headers, body):
        sent["body"] = json.loads(body.decode())
        return 200, json.dumps(
            {"choices": [{"finish_reason": "length", "message": {"content": '{"a"'}}]}
        ).encode()

    client = KimiClient(api_key="k", transport=transport)
    with pytest.raises(KimiRequestError, match="cut off"):
        client.chat_json("sys", "user")
    assert sent["body"]["max_tokens"] > 0


def test_kimi_empty_content_is_clear_error():
    payload = {"choices": [{"finish_reason": "stop", "message": {"content": None}}]}
    client = KimiClient(api_key="k", transport=_chat_transport(payload))
    with pytest.raises(KimiRequestError, match="empty answer"):
        client.chat_json("sys", "user")


def test_kimi_retries_once_on_server_error():
    responses = [
        (503, b"busy"),
        (200, json.dumps({"choices": [{"message": {"content": '{"ok": 1}'}}]}).encode()),
    ]
    client = KimiClient(api_key="k", transport=lambda *a: responses.pop(0))
    assert client.chat_json("sys", "user") == {"ok": 1}


def test_kimi_timeout_becomes_request_error():
    def transport(*args):
        raise TimeoutError("timed out")

    client = KimiClient(api_key="k", transport=transport)
    with pytest.raises(KimiRequestError, match="timed out"):
        client.chat_json("sys", "user")


def test_classify_tweets_bounds_prompt_size():
    from pii_engine import kimi

    captured = {}

    def transport(method, url, headers, body):
        captured["user"] = json.loads(body.decode())["messages"][1]["content"]
        return 200, json.dumps({"choices": [{"message": {"content": "{}"}}]}).encode()

    client = KimiClient(api_key="k", transport=transport)
    classify_tweets(client, "s", [make_post("x" * 500) for _ in range(2000)])
    assert len(captured["user"]) < kimi.MAX_PROMPT_CHARS + 1000


def test_classify_tweets_without_text_raises():
    client = KimiClient(api_key="k", transport=_chat_transport({}))
    with pytest.raises(KimiRequestError):
        classify_tweets(client, "s", [])


def test_run_audit_job_without_tweets_raises():
    with pytest.raises(RuntimeError, match="Apify"):
        run_audit_job("s", source=FakeSource([]), kimi_client=FakeKimi())


# --------------------------------------------------------------------------
# apify_source.py — apidojo tweet-scraper support
# --------------------------------------------------------------------------


def test_apidojo_actor_gets_its_input_and_normalized_output():
    from pii_engine.apify_source import ApifySource

    calls = []
    items = [
        {"noResults": True},
        {
            "fullText": "hello world",
            "createdAt": "Wed Apr 14 12:11:43 +0000 2021",
            "author": {"name": "Display", "userName": "handle"},
            "entities": {"urls": [{"expanded_url": "https://example.com"}]},
        },
    ]

    def transport(method, url, headers, body):
        calls.append(json.loads(body.decode()))
        return 200, json.dumps(items).encode()

    source = ApifySource(
        token="t", transport=transport, actor_id="61RPP7dywgiy0JPD0", max_results=50
    )
    records = source.collect("handle", "twitter")
    assert calls[0] == {"twitterHandles": ["handle"], "sort": "Latest", "maxItems": 50}
    assert [r.kind for r in records] == ["post"]  # noResults placeholder dropped
    tweet = records[0].data
    assert tweet["full_text"] == "hello world"
    assert tweet["user_name"] == "Display"
    assert parse_tweet_time(tweet["created_at"]) is not None
    assert tweet["urls"][0]["expanded_url"] == "https://example.com"
