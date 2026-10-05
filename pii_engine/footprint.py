"""Footprint report assembly for the web UI (run_web.py).

Builds the report data structure rendered by pii_engine.web: deterministic
statistics computed locally (activity hours, clients, mentions, external
domains) merged with the Kimi LLM classification (pii_engine.kimi), or with
the rule-based taxonomy as a fallback when no KIMI_API key is configured.

This is a reporting layer, not normalization: extraction and counting live
here by design (PROJECT_RULES.md §4 confines representation-only work to
normalize.py; interpretive work must stay visible as its own layer).

Scope notes (DECISIONS.md D9): the mentions section is aggregate statistics
of the subject's own tweets, and sensitive findings stay evidence-only.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse

from .models import Sensitivity

# The lookbehind keeps email addresses (me@example.com) out of mention matches.
MENTION_RE = re.compile(r"(?<![A-Za-z0-9_.])@([A-Za-z0-9_]{1,15})")
URL_RE = re.compile(r"https?://[^\s)\]>\"']+")
MAX_EVIDENCE_PER_FINDING = 5
MAX_MENTIONS = 15
MAX_DOMAINS = 15

CONFIDENCE_LABELS_AR = {
    "high": "عالية",
    "medium": "متوسطة",
    "low": "منخفضة",
}

LEVEL_LABELS_AR = {
    1: "مرتكزات الهوية",
    2: "بيانات النشاط الوصفية",
    3: "الربط عبر المنصات",
    4: "انكشاف التواصل والموقع",
    5: "إشارات الفئات الحساسة",
    6: "عناصر عالية التأثير",
}


def tweet_text(tweet: dict) -> str:
    return str(tweet.get("full_text") or tweet.get("text") or "")


def parse_tweet_time(value) -> datetime | None:
    """Tolerant timestamp parser: ISO-8601 and Twitter's legacy format
    ('Wed Apr 14 12:11:43 +0000 2021'). Returns None on failure."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.strptime(text, "%a %b %d %H:%M:%S %z %Y")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def extract_mentions(tweet: dict, subject: str) -> list:
    """@handles mentioned by the tweet, excluding the subject itself. Prefers
    the actor's user_mentions field; falls back to regex on the text."""
    handles = []
    raw = tweet.get("user_mentions")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                handle = item.get("screen_name") or item.get("username") or item.get("name")
            else:
                handle = str(item)
            if handle:
                handles.append(str(handle).lstrip("@"))
    else:
        handles = MENTION_RE.findall(tweet_text(tweet))
    return [h for h in handles if h.lower() != subject.lower()]


def extract_domains(tweet: dict) -> list:
    """Hostnames of URLs carried by the tweet (urls field or inline links)."""
    urls = []
    raw = tweet.get("urls")
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                url = item.get("expanded_url") or item.get("url")
            else:
                url = str(item)
            if url:
                urls.append(str(url))
    urls.extend(URL_RE.findall(tweet_text(tweet)))
    domains = []
    for url in urls:
        host = urlparse(url).hostname
        if host:
            domains.append(host.lower().removeprefix("www."))
    return domains


def _client_name(tweet: dict) -> str | None:
    """Twitter client label, when the actor exposes a source field (often
    HTML-anchored, e.g. '<a ...>Twitter for Android</a>')."""
    raw = tweet.get("source")
    if not raw:
        return None
    text = re.sub(r"<[^>]+>", "", str(raw)).strip()
    return text or None


def compute_activity(tweets: list) -> dict:
    """Deterministic activity shape: UTC hour histogram, weekday distribution,
    per-month counts, client breakdown, and clients by month. Tweets with
    unparseable timestamps are skipped for the time-based stats but still
    counted in `parsed_failures`."""
    hours = [0] * 24
    weekdays = [0] * 7  # Monday=0 .. Sunday=6
    months: Counter = Counter()
    clients: Counter = Counter()
    clients_by_month: dict[str, Counter] = {}
    parsed_failures = 0
    for tweet in tweets:
        moment = parse_tweet_time(tweet.get("created_at"))
        if moment is None:
            parsed_failures += 1
        else:
            utc = moment.astimezone(timezone.utc)
            hours[utc.hour] += 1
            weekdays[utc.weekday()] += 1
            month_key = utc.strftime("%Y-%m")
            months[month_key] += 1
        client = _client_name(tweet)
        if client:
            clients[client] += 1
            if moment is not None:
                month_key = utc.strftime("%Y-%m")
                clients_by_month.setdefault(client, Counter())[month_key] += 1
    return {
        "hours": hours,
        "weekdays": weekdays,
        "months": sorted(months.items()),
        "clients": clients.most_common(10),
        "clients_by_month": {
            client: sorted(counter.items())
            for client, counter in clients_by_month.items()
        },
        "parsed_failures": parsed_failures,
    }


def _coerce_kimi_findings(raw_findings) -> list:
    """Defensive coercion of Kimi's JSON findings into the report shape.
    Levels are clamped to 1..6; sensitivity is derived from the level."""
    findings = []
    if not isinstance(raw_findings, list):
        return findings
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        try:
            level = int(item.get("level", 1))
        except (TypeError, ValueError):
            level = 1
        level = min(max(level, 1), 6)
        evidence = item.get("evidence")
        if not isinstance(evidence, list):
            evidence = [evidence] if evidence else []
        evidence = [str(e) for e in evidence if str(e).strip()][:MAX_EVIDENCE_PER_FINDING]
        if not evidence:
            continue  # no quote, no finding
        findings.append(
            {
                "category": str(item.get("category") or "uncategorized"),
                "level": level,
                "title_ar": str(item.get("title_ar") or item.get("category") or ""),
                "evidence": evidence,
                "sensitive": level >= 5,
                "confidence": str(item.get("confidence") or "medium").lower(),
            }
        )
    return findings


def _fallback_findings(rule_findings) -> list:
    """Rule-based taxonomy findings (no LLM) grouped by category."""
    grouped: dict = {}
    for finding in rule_findings:
        slot = grouped.setdefault(
            finding.category,
            {
                "category": finding.category,
                "level": int(finding.level),
                "title_ar": finding.category,
                "evidence": [],
                "sensitive": finding.sensitivity is Sensitivity.SENSITIVE,
                "confidence": "medium",
            },
        )
        for evidence in finding.evidence:
            if len(slot["evidence"]) < MAX_EVIDENCE_PER_FINDING:
                slot["evidence"].append(evidence.raw)
    return list(grouped.values())


def build_report(
    subject: str,
    tweets: list,
    *,
    kimi_data: dict | None = None,
    rule_findings=None,
    generated_at: datetime | None = None,
) -> dict:
    """Assemble the full footprint report dict consumed by pii_engine.web.

    `tweets` are raw post dicts from the source. Provide `kimi_data` (parsed
    Kimi analysis) or `rule_findings` (rule-based taxonomy fallback).
    """
    if kimi_data is not None:
        findings = _coerce_kimi_findings(kimi_data.get("findings"))
        summary = str(kimi_data.get("subject_summary") or "") or None
        attack_value = [
            str(point) for point in kimi_data.get("attack_value") or [] if str(point).strip()
        ][:5]
    else:
        findings = _fallback_findings(rule_findings or [])
        summary = None
        attack_value = []

    findings.sort(key=lambda f: (f["level"], f["category"]))
    for index, finding in enumerate(findings, start=1):
        finding["id"] = f"F{index:02d}"

    display_names = [str(t.get("user_name")).strip() for t in tweets if t.get("user_name")]
    times = [parse_tweet_time(t.get("created_at")) for t in tweets]
    times = [t for t in times if t is not None]

    mentions: Counter = Counter()
    domains: Counter = Counter()
    for tweet in tweets:
        mentions.update(extract_mentions(tweet, subject))
        domains.update(extract_domains(tweet))

    return {
        "subject": subject,
        "platform": "twitter",
        "generated_at": (generated_at or datetime.now(timezone.utc)).isoformat(),
        "kimi_used": kimi_data is not None,
        "profile": {
            "handle": subject,
            "display_name": display_names[0] if display_names else None,
            "tweets_analyzed": len(tweets),
            "oldest_tweet": min(times).isoformat() if times else None,
            "newest_tweet": max(times).isoformat() if times else None,
        },
        "summary": summary,
        "attack_value": attack_value,
        "findings": findings,
        "activity": compute_activity(tweets),
        "mentions": mentions.most_common(MAX_MENTIONS),
        "domains": domains.most_common(MAX_DOMAINS),
    }
