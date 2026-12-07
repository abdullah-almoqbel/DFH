"""Kimi API client (served via W&B Inference by default) for LLM-based tweet classification.

Stdlib only, mirroring the transport-injection pattern of apify_source.py so
tests never touch the network. The API key comes from the ``API_KEY``
environment variable (legacy name ``KIMI_API``), loaded from .env by
pii_engine.config; this module never reads files and never prints key material.

The endpoint is OpenAI-compatible: POST {base_url}/chat/completions with a
Bearer token. ``base_url`` and ``model`` are configurable via the KIMI_BASE_URL
/ KIMI_MODEL environment variables.

Sensitive-category rule (TAXONOMY.md §3) is carried into the LLM path: the
prompt instructs the model to return verbatim evidence quotes only for
sensitive categories, with no interpretation or conclusions.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "https://api.inference.wandb.ai/v1"
DEFAULT_MODEL = "moonshotai/Kimi-K2.6"
# Kimi K2.6 is a reasoning model: it spends thousands of tokens thinking before
# it writes the JSON, so large audits need minutes, not seconds.
DEFAULT_TIMEOUT = 600
# Output budget (reasoning + JSON answer). Too low and the answer is cut off.
DEFAULT_MAX_TOKENS = 32000

# Prompt payload bounds: each tweet is truncated to MAX_TWEET_CHARS, and tweets
# are added newest-first until MAX_PROMPT_CHARS is reached, keeping the prompt
# well inside the model's context window.
MAX_TWEET_CHARS = 500
MAX_PROMPT_CHARS = 200_000


class KimiConfigError(RuntimeError):
    pass


class KimiRequestError(RuntimeError):
    pass


def _urllib_transport(method: str, url: str, headers: dict, body: bytes):
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=DEFAULT_TIMEOUT) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        # 4xx/5xx raise in urllib; normalize to (status, body) so callers get
        # the server's error message instead of a bare exception.
        return exc.code, exc.read()


def _extract_json(text: str) -> dict:
    """Parse a JSON object from model output, tolerating code fences and
    surrounding prose."""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            parsed = json.loads(text[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    raise KimiRequestError("Kimi returned output that is not a JSON object")


class KimiClient:
    """Minimal chat-completions client. `transport` is injectable for tests:
    callable(method, url, headers, body) -> (status, raw_bytes)."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str | None = None,
        model: str | None = None,
        transport=None,
    ):
        self._api_key = (
            api_key
            if api_key is not None
            else os.environ.get("API_KEY") or os.environ.get("KIMI_API")
        )
        if not self._api_key:
            raise KimiConfigError(
                "Kimi API key missing: pass api_key= or set API_KEY "
                "in the environment (e.g. via .env and pii_engine.config)"
            )
        self._base_url = (
            base_url or os.environ.get("KIMI_BASE_URL") or DEFAULT_BASE_URL
        ).rstrip("/")
        self._model = model or os.environ.get("KIMI_MODEL") or DEFAULT_MODEL
        self._max_tokens = int(os.environ.get("KIMI_MAX_TOKENS") or DEFAULT_MAX_TOKENS)
        self._transport = transport or _urllib_transport

    def chat_json(self, system: str, user: str) -> dict:
        """Send a chat completion constrained to a JSON object response."""
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "max_tokens": self._max_tokens,
            "response_format": {"type": "json_object"},
        }
        request = (
            "POST",
            f"{self._base_url}/chat/completions",
            {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
                "User-Agent": "pii-engine/1.0",
            },
            json.dumps(payload).encode(),
        )
        try:
            status, raw = self._transport(*request)
            if status == 429 or status >= 500:  # transient: retry once
                status, raw = self._transport(*request)
        except (TimeoutError, OSError) as exc:
            raise KimiRequestError(
                f"Kimi API request failed ({type(exc).__name__}: {exc})"
            ) from None
        if status >= 400:
            detail = raw[:200].decode("utf-8", "replace") if raw else ""
            raise KimiRequestError(f"Kimi API returned HTTP {status}: {detail}")
        try:
            body = json.loads(raw.decode("utf-8"))
            choice = body["choices"][0]
            content = choice["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError, json.JSONDecodeError):
            raise KimiRequestError("Kimi API returned an unexpected response shape") from None
        if choice.get("finish_reason") == "length":
            raise KimiRequestError(
                f"Kimi answer was cut off at max_tokens={self._max_tokens} "
                "(raise KIMI_MAX_TOKENS in .env)"
            )
        if not content or not str(content).strip():
            raise KimiRequestError("Kimi API returned an empty answer")
        return _extract_json(str(content))


_SYSTEM_PROMPT = """You are an OSINT disclosure-analysis engine. You analyze a Twitter
account's OWN public tweets and report what a stranger could learn from them,
classified by this 6-level disclosure taxonomy:

- L1 Identity anchors: handle, display name, religion ,self-descriptions.
- L2 Activity metadata: account age, posting cadence, active hours, timezone hints.
- L3 Cross-platform linkage: other platforms/handles, external domains.
- L4 Contact & location exposure: emails, phones, city-level location, geotags.
- L5 Sensitive-category signals (SENSITIVE): health, politics,
  family & associates, finances.
- L6 High-impact items (SENSITIVE): precise home address, government IDs,
  leaked credentials.

Rules:
- Base every finding ONLY on the provided tweets. Never invent facts.
- For every finding, quote the verbatim tweet snippets that support it in
  "evidence". No quote, no finding.
- SENSITIVE categories (L5/L6): provide evidence quotes ONLY. No
  interpretation, no conclusions, no labels about the person.
- When unsure about sensitivity, classify UPWARD (higher level).
- Write "title_ar", "subject_summary" and "attack_value" in Arabic.
- "attack_value": up to 5 short Arabic bullet points summarizing the most
  useful exposures an attacker would find in this footprint.
- Add a "confidence" field to every finding: "high" when the evidence is
  explicit and unambiguous, "medium" when it is inferable but not direct,
  "low" when it is speculative.
- Respond with a single JSON object, no prose:
{
  "subject_summary": "ملخص قصير بالعربية",
  "attack_value": ["نقطة", "..."],
  "findings": [
    {"category": "contact-email", "level": 4, "title_ar": "...",
     "confidence": "high", "evidence": ["verbatim quote", "..."]}
  ]
}
"""


def classify_tweets(client: KimiClient, subject: str, tweets: list) -> dict:
    """Classify the subject's tweets via Kimi. `tweets` are raw tweet dicts
    (text/full_text, created_at, url). Returns the parsed analysis dict."""
    lines = []
    used = 0
    for tweet in tweets:
        text = str(tweet.get("full_text") or tweet.get("text") or "")[:MAX_TWEET_CHARS]
        if not text.strip():
            continue
        when = str(tweet.get("created_at") or "")
        line = f"- [{when}] {text}"
        if used + len(line) > MAX_PROMPT_CHARS:
            break
        lines.append(line)
        used += len(line) + 1
    if not lines:
        raise KimiRequestError("no tweet text to classify")
    user_prompt = (
        f"Twitter handle under audit: @{subject}\n"
        f"Public tweets ({len(lines)} shown, newest first):\n" + "\n".join(lines)
    )
    return client.chat_json(_SYSTEM_PROMPT, user_prompt)
