"""Web UI entry point for the footprint platform.

Loads configuration from .env (APIFY, ACTOR_ID, KIMI_API — see README.md),
then serves the Arabic web UI: enter a Twitter handle, tweets are collected
via Apify, classified via the Kimi API, and a full OSINT footprint report is
rendered in the browser.

    .venv/Scripts/python run_web.py [--port 8000]

Note (DECISIONS.md D9): this entry point intentionally skips ownership
verification by explicit project-owner decision. The Engine library defaults
are unchanged. Reports are held in memory only — nothing is persisted.
"""

from __future__ import annotations

import argparse
import sys

from pii_engine import ApifySource
from pii_engine.config import (
    apply_env,
    get_actor_id,
    get_apify_token,
    get_kimi_api,
    load_env_file,
)
from pii_engine.kimi import KimiClient, KimiConfigError
from pii_engine.web import create_server


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--env-file", default=".env")
    args = parser.parse_args()

    env = load_env_file(args.env_file)
    apply_env(env)

    token = get_apify_token(env)
    if not token:
        print(
            "No Apify token: set APIFY in .env (or APIFY_TOKEN in the environment)",
            file=sys.stderr,
        )
        return 2
    # Web UI collects up to 1000 tweets by default (the actor's documented
    # cap). Override with MAX_RESULTS in .env.
    max_results = int(env.get("MAX_RESULTS") or 1000)
    source = ApifySource(
        token=token, actor_id=get_actor_id(env), max_results=max_results, timeout=300
    )

    kimi_client = None
    kimi_key = get_kimi_api(env)
    if kimi_key:
        try:
            kimi_client = KimiClient(api_key=kimi_key)
        except KimiConfigError as exc:
            print(f"Kimi disabled: {exc}", file=sys.stderr)
    else:
        print(
            "KIMI_API not set — falling back to the built-in rule-based "
            "classifier (set KIMI_API in .env for LLM classification).",
            file=sys.stderr,
        )

    server = create_server(
        args.port,
        source=source,
        kimi_client=kimi_client,
        secrets_to_scrub=(token, kimi_key or ""),
    )
    print(f"Serving on http://127.0.0.1:{args.port} — press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
