# YADA Scraper API

[![CI](https://github.com/karnyadavdev/YADA-Scraper-API/actions/workflows/ci.yml/badge.svg)](https://github.com/karnyadavdev/YADA-Scraper-API/actions/workflows/ci.yml)

Self-hosted web scraping API. Send one URL or a list of URLs, get clean
page content back. Built to get through common bot walls (Cloudflare,
DataDome, rate limits, JS-rendered pages) without per-site hacks.

**This library is also consumed in-process by
[askKara](https://github.com/karnyadavdev/askKara)** through `YADA_ROOT` /
`YADA_MODE=import`. In that setup there is no separate YADA server, and a
code change requires restarting **both** services. See
[Integration with askKara](#integration-with-askkara).

## Tech stack

- Python 3.12 (requires `>=3.10`) + FastAPI + uvicorn + pydantic
- curl_cffi for Chrome TLS impersonation
- BeautifulSoup + lxml for parsing
- Playwright + playwright-stealth for browser fallback
- python-dotenv (reads `.env`), httpx (test client)
- pytest, pytest-asyncio, ruff, Docker, GitHub Actions

## What it can do

- Capture a single URL or a batch of up to 100 (`/scrape/bulk`, grouped by site)
- 29 named source extractors: medium, quora, youtube, linkedin, instagram,
  reddit, hackernews, github, arxiv, crates, semantic_scholar, pubmed,
  acl_anthology, stackexchange, remotive, wellfound, clinicaltrials, discourse,
  mastodon, sec, walmart, bestbuy, ebay, zillow, homedepot, bloomberg,
  tripadvisor, belk, perimeterx — plus a generic fallback for any other site.
  The last seven retail names are gated behind `YADA_HARD_SOURCES`.
- Capture modes: `auto`, `mobile`, `structured`, `source`, plus the eight
  per-layer modes `layer1`, `layer1b`, `layer1c`, `layer2`, `layer3`,
  `layer4`, `layer5`, `layer6` (12 in total; `ScrapeMode` in
  `yada_scraper.py`)
- Remember cookies and failures per domain in `scratch/site_memory.json`, so
  later runs skip layers that already failed and reuse cookies that worked
- Return honest capture status: `captured`, `captured_with_warnings`, `no_capture`
- Compare strategies on one URL (`/scrape/compare`)
- Outbound proxy support, including a **per-domain proxy pool** so only
  chosen hosts (for example Reddit) go through the proxy and everything else
  goes direct

## Technical details

Auto mode walks a strategy ladder and stops at the first clean capture, in
this exact order (`ScraperEngine._try_auto`, `scraper/engine.py`):

1. Named source route (short-circuits: LinkedIn and Reddit return immediately)
2. Raw HTTP with Chrome TLS impersonation (`layer1_simple`) — skipped for a
   list of hard targets that would escalate a WAF session
3. Static request with cached cookies (`layer2_cookie`)
4. Mobile HTTP with Android Chrome fingerprint (`layer1b_mobile`) — only for
   hosts in `MOBILE_AUTO_DOMAINS` (currently `indeed.com`)
5. Advanced WAF request (`layer1c_advanced_waf`)
6. TLS impersonation fallback (`layer6_ultimate`)
7. Crawler personas (Googlebot, Bingbot, DuckDuckBot)
8. Playwright stealth browser capture (`layer4_stealth`)
9. Full browser capture (`layer5_full`) — **off by default at the API**;
   send `allow_layer5=true` to enable it

Notes:

- Every attempt has its own timeout. Defaults: 10s per HTTP attempt
  (`YADA_HTTP_ATTEMPT_TIMEOUT`), 30s per request (`YADA_HTTP_TIMEOUT`),
  90s per source call (`YADA_SOURCE_CALL_TIMEOUT`), **105s total ladder
  budget** (`YADA_SCRAPE_BUDGET`), 120s API wait.
- The ladder can also stop *without* a clean capture: a protected
  403/429/503 block stops escalation before crawler/browser stages, budget
  exhaustion returns the best capture so far, and `allow_browser=false`
  stops after stage 6.
- Auth via `X-API-Key` header; Docker image refuses to start without a key
  (`YADA_REQUIRE_API_KEY=1` is set in both `Dockerfile` and `Dockerfile.slim`)
- Only public HTTP(S) URLs on ports 80/443 by default; loopback and private
  ranges are rejected before any request **and on every redirect hop**.
  Escape hatches: `YADA_ALLOW_PRIVATE_URLS=1` disables the private-range
  guard entirely, `YADA_ALLOWED_URL_PORTS` reopens other ports.
- Credentials are stripped on cross-origin redirects; redirects are followed
  manually, max 5 hops
- Caps: URL 4096 chars, response body 8 MiB (`YADA_MAX_RESPONSE_BYTES`),
  returned content 8 MiB (`YADA_MAX_CONTENT_BYTES`), request body 256 KiB
- Test suite: 284 offline tests, no network needed; CI runs ruff plus pytest
  on every push to `main` and on pull requests

## Usage

Local:

```bash
git clone https://github.com/karnyadavdev/YADA-Scraper-API.git
cd YADA-Scraper-API
pip install -r requirements.txt
playwright install chromium
python yada_scraper.py
```

```bash
export YADA_API_KEY="$(openssl rand -hex 32)"
curl -H "X-API-Key: $YADA_API_KEY" "http://localhost:8000/scrape?url=example.com"
```

`yada_scraper.py` calls `load_dotenv()`, so a `.env` file next to it is read
on startup.

Docker:

```bash
export YADA_API_KEY="$(openssl rand -hex 32)"
printf 'YADA_API_KEY=%s\n' "$YADA_API_KEY" > .env
docker compose up -d --build
```

The `.env` file is **required** — `compose.yaml` declares `env_file: .env`
and Compose fails without it. Compose builds `Dockerfile.slim`, which has no
Playwright browsers installed, so the browser stages (8 and 9 above) are
unavailable in that image. For full browser support build `Dockerfile`
instead.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/scrape?url=...` | capture one URL |
| POST | `/scrape` | same, JSON body |
| GET | `/scrape/compare?url=...` | run the strategy set on one URL |
| POST | `/scrape/bulk` | up to 100 URLs |
| GET | `/health` | status and config flags (no key needed) |
| GET | `/memory` | per-domain memory (admin key) |
| DELETE | `/memory/clear` | reset memory (admin key) |

Swagger UI: `http://localhost:8000/docs`

`/memory` and `/memory/clear` need `YADA_ADMIN_API_KEY` or `YADA_API_KEY`;
with neither set they return **404** ("Memory administration is disabled").

Request parameters for `/scrape`: `mode`, `allow_browser` (default true),
`allow_layer5` (default **false**), `timeout_seconds` (default 120, max 600).
Bulk adds `max_concurrency` (default 3), `same_domain_fanout` (default 5).

### Environment variables

Read via `os.getenv`/`os.environ` across `yada_scraper.py` and `scraper/`.

| Variable | Meaning | Default |
| --- | --- | --- |
| `YADA_API_KEY` | client key (`X-API-Key`) | none |
| `YADA_ADMIN_API_KEY` | separate key for `/memory*` (falls back to `YADA_API_KEY`) | none |
| `YADA_REQUIRE_API_KEY` | refuse to start without a key | `0` (Docker sets `1`) |
| `YADA_CORS_ORIGINS` | CORS allow-list; CORS middleware is off unless set | off |
| `YADA_MAX_URL_LENGTH` | URL length cap (clamped 256..32768) | `4096` |
| `YADA_MAX_RESPONSE_BYTES` | downloaded response body cap | 8 MiB |
| `YADA_MAX_CONTENT_BYTES` | returned content cap (clamped <=64 MiB) | 8 MiB |
| `YADA_MAX_REQUEST_BYTES` | request body cap, returns 413 | 256 KiB |
| `YADA_HTTP_TIMEOUT` | single HTTP request timeout | `30` |
| `YADA_HTTP_ATTEMPT_TIMEOUT` | per-attempt timeout inside the ladder | `10` |
| `YADA_SOURCE_CALL_TIMEOUT` | per-source call timeout | `90` |
| `YADA_SCRAPE_BUDGET` | total ladder budget | `105` |
| `YADA_ALLOWED_URL_PORTS` | allowed destination ports | `80,443` |
| `YADA_ALLOW_PRIVATE_URLS` | **disables the private/loopback guard** | `0` |
| `YADA_BROWSER_SOURCE_CONCURRENCY` | parallel browser captures (clamped 1..10) | `2` |
| `YADA_BROWSER_VISIBLE` | run the browser headed | `0` |
| `YADA_BROWSER_EXECUTABLE` / `YADA_BROWSER_CHANNEL` / `YADA_CHROME_BINARY` | browser binary overrides | auto-detect |
| `YADA_MEMORY_PATH` | site memory file | `scratch/site_memory.json` |
| `YADA_MEMORY_EXPIRY` | memory entry lifetime, seconds | `3600` |
| `YADA_FAILURES_BEFORE_BLACKLIST` | failures before a layer is skipped | `3` |
| `YADA_HARD_SOURCES` | enable the gated hard retail sources | on |
| `YADA_EXPERIMENTAL_PX` | enable perimeterx-style handling | on |
| `YADA_EXPERIMENTAL_HARD_SOURCES` | enable experimental hard sources | `0` |

#### Outbound proxy

| Variable | Meaning | Default |
| --- | --- | --- |
| `YADA_PROXY` | proxy URL (also honours `HTTPS_PROXY` / `HTTP_PROXY`) | inherited from shell, else off |
| `YADA_PROXIES` | ordered proxy failover pool, comma-separated proxy URLs | unset = single legacy proxy |
| `YADA_PROXY_OFF` | force proxying off even if the shell sets one | `0` |
| `YADA_PROXY_DOMAINS` | **per-domain pool**: only these hosts use the proxy, everything else goes direct | unset = proxy everything |
| `YADA_PROXY_INSECURE` | disable TLS verification for proxied hosts | `0` |
| `YADA_PROXY_TIMEOUT_BONUS` | extra seconds per proxied attempt (clamped 0..120) | `10` |

Pool mode is what production uses: with `YADA_PROXY_DOMAINS` set, the session
stays clean and `proxies`/`verify`/timeout bonus are applied per request and
per redirect hop. The default pool shape is reddit-only
(`reddit.com,*.reddit.com,redd.it,*.redd.it`). `/health` reports the current
state as `proxy: off | on | on-insecure`.

With `YADA_PROXIES`, proxies are tried in order. When a proxy's quota is
exhausted it is skipped entirely until its ScraperAPI `/account` endpoint
shows credits again (checked lazily, only when a proxied request needs it),
then it becomes primary again automatically. If every proxy is exhausted,
the request goes direct instead of retrying dead proxies.

## Integration with askKara

askKara can load this package as a library instead of calling an HTTP server:

```bash
YADA_MODE=import
YADA_ROOT=/path/to/YADA-Scraper-API
```

`kara/scraper/yada.py` inserts `YADA_ROOT` into `sys.path` and imports
`scraper.ScraperEngine`. `YADA_MODE` is `import` by default; `http` calls a
separate server via `YADA_API_URL`, `off` disables scraping.

**Operational rule:** because askKara imports this code into its own process,
changing YADA files requires restarting **both** services:

```bash
sudo systemctl restart yada askkara
```

Restarting only `yada` leaves askKara running the old scraper. askKara's own
CI deploy job restarts only `askkara`, so it does not pick up YADA changes
by itself.

## Hosting

There are two different deployment paths, and only the first one is real for
the askKara production box.

**askKara production (systemd, no Docker)** — manual copy:

```bash
scp <changed scraper files> ubuntu@<host>:/opt/yada/scraper/
ssh ubuntu@<host> "sudo systemctl restart yada askkara && systemctl is-active yada askkara"
```

**Standalone Docker host:**

```bash
bash deploy/bootstrap.sh <public-ip> <email>
```

Installs Docker and nginx, gets a Let's Encrypt certificate, starts the API
behind HTTPS. It uses `<ip>.nip.io` as the hostname and wraps certbot in
`|| true`, so HTTPS can silently fail to be issued while the script still
reports success — check the certificate yourself.

**GitHub Actions:** `.github/workflows/deploy.yml` triggers on push to `main`
but every real step is gated on an `EC2_HOST` secret. Without that secret the
workflow only runs a "skipping deploy" echo. It also deploys with Docker over
SSH, which does not match the systemd production box, and it never restarts
`askkara` — so a green check there does not mean the running scraper changed.

## Use cases

- Feeding clean web content into LLM / RAG pipelines
- Price and availability monitoring across retailers
- Research and content aggregation that needs current page data
- Internal tools that need reliable page text without maintaining scrapers per site
