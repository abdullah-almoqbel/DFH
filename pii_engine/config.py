"""Project configuration: load variables from a local .env file.

Stdlib-only by design (DECISIONS.md D7). Recognized variables:

- ``APIFY``        Apify API token (``APIFY_TOKEN`` is also accepted)
- ``ACTOR_ID``     Apify actor to run for verification fetches and collection
                   (single-actor mode; without it, per-platform actors from
                   ``DEFAULT_ACTORS`` are used)
- ``USER_ID``      default audit subject (handle). Ownership verification is
                   still mandatory for it — a value in .env grants nothing.
- ``API_KEY``      Kimi API key (W&B Inference by default), used by the web UI
                   (run_web.py) for LLM-based tweet classification. The legacy
                   name ``KIMI_API`` is still accepted. The CLI runner
                   (run_audit.py) does not use it. ``KIMI_BASE_URL`` and
                   ``KIMI_MODEL`` optionally override the endpoint and model.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping


def load_env_file(path: str | Path = ".env") -> dict:
    """Parse KEY=VALUE lines from `path`. Missing file → empty dict. Blank
    lines and `#` comments are ignored; surrounding quotes are stripped."""
    env: dict[str, str] = {}
    file_path = Path(path)
    if not file_path.is_file():
        return env
    for line in file_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            env[key] = value
    return env


def apply_env(env: Mapping[str, str], *, override: bool = False) -> None:
    """Merge `env` into os.environ; existing variables win unless override=True."""
    for key, value in env.items():
        if override or key not in os.environ:
            os.environ[key] = value


def get_apify_token(env: Mapping[str, str]) -> str | None:
    return env.get("APIFY_TOKEN") or env.get("APIFY")


def get_actor_id(env: Mapping[str, str]) -> str | None:
    return env.get("ACTOR_ID")


def get_default_subject(env: Mapping[str, str]) -> str | None:
    return env.get("USER_ID")


def get_kimi_api(env: Mapping[str, str]) -> str | None:
    return env.get("API_KEY") or env.get("KIMI_API")
