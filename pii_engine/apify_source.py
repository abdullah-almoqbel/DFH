"""Thin Apify REST adapter (DECISIONS.md D7). Stdlib only; the token comes from
the APIFY_TOKEN / APIFY environment variables — this module never reads .env or
any file itself. The transport is injectable so tests never touch the network.

Actor selection, in priority order:
1. `actors=` mapping: {"platform": {"profile": actor, "posts": actor}} (two-run mode)
2. `actor_id=` param or ACTOR_ID env var: one actor for everything (single-actor mode)
3. DEFAULT_ACTORS placeholders below

Actor ids accept both `owner/name` and `owner~name` forms (`/` is converted to
`~`, which is what the API path requires).

Single-actor mode runs the actor once per fetch and classifies each returned
item: items with a "text" key become "post" records, everything else becomes a
"profile" record. Adapt PROFILE_SPEC / POST_SPEC in normalize.py to your
actor's output schema.

Default input builder targets the ScrapeBadger `twitter-tweets-scraper` actor:
its "Advanced Search" mode with `from:{subject}` and query_type "Latest", which
returns the subject's most recent tweets — that is also what the ownership
verifier searches for the nonce (so the nonce may live in a recent post, not
only in the bio). Pass `input_builder=` for actors with a different schema.

The apidojo `tweet-scraper` actor (Tweet Scraper V2, id 61RPP7dywgiy0JPD0) is
detected automatically: it gets its own input schema (`twitterHandles`,
`maxItems`, `sort`), and its camelCase output (`createdAt`, `fullText`,
`author`, `entities`) is mapped onto the snake_case fields the report reads.
Its `{"noResults": true}` placeholder items are dropped.
"""

from __future__ import annotations

import functools
import json
import os
import urllib.request

from .models import RawRecord, utcnow

API_BASE = "https://api.apify.com/v2"
DEFAULT_MAX_RESULTS = 1000

# Fallback actor ids per platform/kind, used only when no actor_id / ACTOR_ID
# and no actors= mapping is provided. Placeholders: set these to the actor ids
# you actually use.
DEFAULT_ACTORS = {
    "twitter": {
        "profile": "synthetic/profile-scraper",
        "posts": "synthetic/post-scraper",
    }
}

PROFILE_URLS = {"twitter": "https://x.com/{subject}"}

# apidojo "Tweet Scraper V2" — both its numeric id and its owner/name forms.
APIDOJO_TWEET_SCRAPER_IDS = {
    "61RPP7dywgiy0JPD0",
    "apidojo/tweet-scraper",
    "apidojo~tweet-scraper",
}


class ApifyConfigError(RuntimeError):
    pass


class ApifyRequestError(RuntimeError):
    pass


def default_input_builder(subject: str, platform: str, max_results: int) -> dict:
    """ScrapeBadger twitter-tweets-scraper input: the subject's latest tweets."""
    return {
        "mode": "Advanced Search",
        "query": f"from:{subject}",
        "query_type": "Latest",
        "max_results": max_results,
    }


def apidojo_input_builder(subject: str, platform: str, max_results: int) -> dict:
    """apidojo tweet-scraper input: the subject's latest tweets."""
    return {
        # twitterHandles reads the account's own timeline; a "from:" search
        # misses accounts that X search does not index.
        "twitterHandles": [subject],
        "sort": "Latest",
        "maxItems": max_results,
    }


def _input_builder_for(actor_id: str | None):
    if actor_id and actor_id.strip() in APIDOJO_TWEET_SCRAPER_IDS:
        return apidojo_input_builder
    return default_input_builder


def _normalize_item(item: dict) -> dict:
    """Map camelCase tweet output (apidojo tweet-scraper) onto the snake_case
    fields used downstream. Existing snake_case fields are never overwritten."""
    item = dict(item)
    if "createdAt" in item:
        item.setdefault("created_at", item["createdAt"])
    if "fullText" in item:
        item.setdefault("full_text", item["fullText"])
        item.setdefault("text", item["fullText"])  # marks the item as a post
    author = item.get("author")
    if isinstance(author, dict):
        if author.get("name"):
            item.setdefault("user_name", author["name"])
        if author.get("userName"):
            item.setdefault("username", author["userName"])
    entities = item.get("entities")
    if isinstance(entities, dict):
        if entities.get("user_mentions") is not None:
            item.setdefault("user_mentions", entities["user_mentions"])
        if entities.get("urls") is not None:
            item.setdefault("urls", entities["urls"])
    return item


def _urllib_transport(method: str, url: str, headers: dict, body: bytes, *, timeout=60):
    import urllib.error

    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        # 4xx/5xx raise in urllib; normalize to (status, body) so callers get
        # the server's error message instead of a bare exception.
        return exc.code, exc.read()


class ApifySource:
    """Source interface: `fetch_profile(subject, platform) -> dict` and
    `collect(subject, platform) -> list[RawRecord]`."""

    def __init__(
        self,
        token: str | None = None,
        *,
        transport=None,
        actors: dict | None = None,
        actor_id: str | None = None,
        input_builder=None,
        max_results: int = DEFAULT_MAX_RESULTS,
        timeout: int = 6000,
    ):
        self._token = (
            token
            if token is not None
            else (os.environ.get("APIFY_TOKEN") or os.environ.get("APIFY"))
        )
        if not self._token:
            raise ApifyConfigError(
                "Apify token missing: pass token=, or set APIFY_TOKEN / APIFY "
                "in the environment (e.g. via .env and pii_engine.config)"
            )
        self._transport = transport or functools.partial(
            _urllib_transport, timeout=timeout
        )
        self._actor_id = actor_id or os.environ.get("ACTOR_ID") or None
        self._actors = actors or DEFAULT_ACTORS
        self._input_builder = input_builder or _input_builder_for(self._actor_id)
        self._max_results = max_results
        self._timeout = timeout

    def _run_actor(self, actor_id: str, payload: dict) -> list:
        actor_path = actor_id.replace("/", "~")  # API paths need the tilde form
        url = (
            f"{API_BASE}/acts/{actor_path}/run-sync-get-dataset-items"
            f"?token={self._token}&timeout={self._timeout}"
        )
        status, raw = self._transport(
            "POST", url, {"Content-Type": "application/json"}, json.dumps(payload).encode()
        )
        if status >= 400:
            detail = raw[:300].decode("utf-8", "replace") if raw else ""
            raise ApifyRequestError(
                f"actor {actor_id!r} returned HTTP {status}: {detail}"
            )
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, list):
            raise ApifyRequestError(f"actor {actor_id!r} returned a non-list payload")
        return [
            _normalize_item(item)
            for item in data
            if isinstance(item, dict) and not item.get("noResults")
        ]

    def _actor_for(self, platform: str, kind: str) -> str:
        if self._actor_id:
            return self._actor_id
        try:
            return self._actors[platform][kind]
        except KeyError:
            raise ApifyConfigError(
                f"no actor configured for platform={platform!r} kind={kind!r}: "
                "set ACTOR_ID, pass actor_id= / actors=, or edit DEFAULT_ACTORS"
            ) from None

    def _payload(self, subject: str, platform: str) -> dict:
        return self._input_builder(subject, platform, self._max_results)

    @staticmethod
    def _classify_item(item: dict) -> str:
        return "post" if "text" in item else "profile"

    def fetch_profile(self, subject: str, platform: str) -> dict:
        """Public data used by the ownership verifier. In single-actor mode the
        whole payload is returned so the nonce can be found wherever the actor
        exposes it (a bio field or a recent post)."""
        items = self._run_actor(self._actor_for(platform, "profile"), self._payload(subject, platform))
        if self._actor_id:
            return {"items": items}
        return items[0] if items else {}

    def collect(self, subject: str, platform: str) -> list:
        """Subject-specific collection. Callers must verify ownership first
        (Engine enforces this; see PROJECT_RULES.md §2)."""
        now = utcnow()
        profile_url = PROFILE_URLS.get(platform, "https://{platform}/{subject}").format(
            subject=subject, platform=platform
        )
        if self._actor_id:
            items = self._run_actor(self._actor_id, self._payload(subject, platform))
            return [
                RawRecord(
                    platform,
                    self._classify_item(item),
                    item,
                    str(item.get("url") or profile_url),
                    now,
                )
                for item in items
            ]
        records = [
            RawRecord(platform, "profile", self.fetch_profile(subject, platform), profile_url, now)
        ]
        for post in self._run_actor(
            self._actor_for(platform, "posts"), self._payload(subject, platform)
        ):
            records.append(
                RawRecord(platform, "post", post, str(post.get("url") or profile_url), now)
            )
        return records
