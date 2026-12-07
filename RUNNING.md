# Running the project

Step-by-step guide to set up and run `pii_engine`. Commands below are for Windows
(PowerShell or Git Bash). On macOS/Linux, replace `.venv/Scripts/python` with
`.venv/bin/python`.

## 1. Requirements

- Python 3.10 or newer (the project's runtime code uses only the standard library)
- An [Apify](https://console.apify.com/account/integrations) API token, used to collect tweets
- A [W&B Inference](https://wandb.ai/authorize) API key, used for Kimi classification
  (optional: without one, the web UI falls back to the built-in rule-based classifier)

## 2. Create the virtual environment

From the project root:

```bash
python -m venv .venv
.venv/Scripts/python -m pip install pytest   # needed only to run the tests
```

## 3. Configure `.env`

Copy the template and fill in your values:

```bash
cp .env.example .env        # PowerShell: Copy-Item .env.example .env
```

| Variable        | Required | Purpose |
|-----------------|----------|---------|
| `APIFY`         | Yes      | Apify API token for collecting tweets (`APIFY_TOKEN` also works) |
| `ACTOR_ID`      | No       | Apify actor to run (the template has a Twitter scraper preset) |
| `USER_ID`       | No       | Default handle for the CLI audit |
| `API_KEY`       | No       | W&B Inference key for Kimi classification (`KIMI_API` still works as the old name) |
| `KIMI_BASE_URL` | No       | LLM endpoint. Default: `https://api.inference.wandb.ai/v1` |
| `KIMI_MODEL`    | No       | LLM model. Default: `moonshotai/Kimi-K2.6` |
| `MAX_RESULTS`   | No       | Most tweets the web UI collects. Default: 1000 |
| `KIMI_MAX_TOKENS` | No     | Kimi output budget (reasoning + answer). Default: 32000 |

`.env` is git-ignored. Keep real keys there, never in `.env.example`.

## 4. Run the tests

```bash
.venv/Scripts/python -m pytest
```

The tests never call the network, so they need no keys.

## 5. Run the web UI

```bash
.venv/Scripts/python run_web.py --port 8000
```

Open <http://127.0.0.1:8000>, enter a Twitter handle and start the analysis. The app
collects tweets through Apify, classifies them with Kimi (or with the rule-based fallback
if `API_KEY` is unset or the call fails) and shows the footprint report. Reports are kept in
memory only. Press `Ctrl+C` to stop the server.

Options:

- `--port N`: port to listen on (default 8000)
- `--env-file PATH`: use a different env file (default `.env`)

## 6. Run the CLI audit (with ownership verification)

```bash
.venv/Scripts/python run_audit.py --subject your_handle --platform twitter
```

The CLI prints a nonce. Put it in your public bio, then confirm. The engine checks that the
nonce is there before it runs the audit. Findings are written to `findings.jsonl`. The CLI
does not use the Kimi API.

Options: `--subject` (default: `USER_ID` from `.env`), `--platform` (default `twitter`),
`--store PATH` (default `findings.jsonl`), `--env-file PATH`.

## Supported Apify actors

- **apidojo Tweet Scraper V2** (`ACTOR_ID=61RPP7dywgiy0JPD0`): detected automatically. On
  Apify's free plan it returns at most 10 tweets per run and has a monthly run limit. Past
  that limit it returns empty results, and the web UI says no tweets were found.
- **ScrapeBadger twitter-tweets-scraper**: the default input format for any other actor.

Kimi K2.6 is a reasoning model, so classification takes one to several minutes. Keep the
results page open while it works.

## Troubleshooting

| Message | Fix |
|---------|-----|
| `No Apify token` | Set `APIFY` in `.env` |
| `API_KEY not set — falling back...` | Add your W&B key as `API_KEY` in `.env` to turn on Kimi classification |
| `Kimi API returned HTTP 401` | The `API_KEY` value is wrong or has expired |
| No tweets found | Check the handle, check that the account is public, and check your Apify plan limits (see above) |
| `Kimi answer was cut off` | Raise `KIMI_MAX_TOKENS` in `.env` |
| `No module named pytest` | Run `.venv/Scripts/python -m pip install pytest` |
