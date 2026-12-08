# YADA Scraper API

<p>
  <a href="https://github.com/karnyadavdev/YADA-Scraper-API/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/karnyadavdev/YADA-Scraper-API/ci.yml?branch=main&style=flat-square&label=CI" alt="CI" /></a>
</p>

Custom web scraping API and Python library built to pull bot-walled sites in bulk in ~0.5 to 1.2 seconds per page without spinning up slow browsers.

Built for live 1:1 web access across:

- **E-commerce & price intelligence:** Live prices, stockouts, reviews, and real-time deal alerts on Amazon, Flipkart, and Walmart
- **Scientific, legal & financial research:** SEC filings, regulatory updates, and papers from arXiv, Nature, ACL Anthology, and PubMed
- **Journalism & public sentiment:** Fact-checking, breaking discussions, and user feedback across Reddit, X, YouTube, Quora, and Hacker News
- **Sales, recruiting & market tracking:** LinkedIn company profiles, job boards (Indeed, Glassdoor, Wellfound, Greenhouse), and competitor updates
- **AI agents & data pipelines:** Live web access for Claude Code, Codex, local LLMs, deep researchers (like [AskKara](https://github.com/karnyadavdev/askKara)), and clean dataset collection

<p>
  <a href="#why-i-built-this">Why I built this</a> &nbsp;·&nbsp;
  <a href="#how-it-works">How it works</a> &nbsp;·&nbsp;
  <a href="#api">API</a> &nbsp;·&nbsp;
  <a href="#under-the-hood">Under the hood</a> &nbsp;·&nbsp;
  <a href="#stack">Stack</a>
</p>

<br>

## Why I built this

Plain HTTP requests get blocked immediately on sites like Reddit, LinkedIn, Amazon, or Walmart. Browser-based scrapers and patched browser forks (like Camoufox) eat gigabytes of RAM and take 10+ seconds per page, which kills recursive or bulk workflows. Paid scraping APIs charge per credit and rate-limit you.

I built YADA to stay HTTP-first so non-browser scrapes average **0.5 to 1.2 seconds**, with optional lightweight headless fallback only when a site actually needs it:

- **Cookie reuse across batches:** Even when a stubborn site needs headless Playwright once to pass an initial challenge, YADA saves the cookies and tokens for that domain so the remaining URLs in a batch run straight over fast HTTP without touching a browser.
- **No heavy patched browsers:** Uses lightweight headless Playwright only as an optional fallback (no Camoufox, no headed browsers eating GBs of RAM).
- **Works out of the box on hard sites:** Tested across Walmart, Reddit, LinkedIn, YouTube, Instagram, Quora, Amazon, Flipkart, Medium, Indeed, Glassdoor, SEC EDGAR, arXiv, and more.
- **Honest capture validation:** Every response returns `usable: true/false` and `capture_state` (`captured`, `captured_with_warnings`, `no_capture`) instead of silently passing Cloudflare block pages or empty JS shells as valid HTML.
<br>

## How it works

In `auto` mode, YADA walks an escalating strategy ladder and stops at the first usable capture:

1. **28 built-in site extractors:** Dedicated parsers for sites like Walmart, Reddit, LinkedIn, YouTube, Instagram, Quora, Amazon, Flipkart, Medium, GitHub, Hacker News, and Stack Exchange, plus a generic extractor for any other site.

2. **HTTP-first ladder (0.5 to 1.2s avg):** Escalates through Chrome TLS impersonation (`curl_cffi`), cached cookies, mobile fingerprints, WAF headers, and crawler personas so most pages finish without a browser.

3. **Smart headless fallback & cookie reuse:** If a tough domain needs headless Playwright once, YADA captures its cookies and reuses them in per-domain memory so follow-up requests fly over pure HTTP. Pass `allow_browser=false` to stay strictly HTTP-only.

4. **Honest capture validation:** Every response checks for bot challenges and block shells before returning `usable` and `capture_state`, so downstream AI agents never feed block pages into a prompt.

<br>

## API

```bash
curl -H "X-API-Key: $YADA_API_KEY" "http://localhost:8000/scrape?url=[https://example.com](https://example.com)"
```

```json
{
  "success": true,
  "usable": true,
  "capture_state": "captured",
  "url": "[https://example.com](https://example.com)",
  "status_code": 200,
  "layer_used": "layer1_simple",
  "total_time": 0.74,
  "content": { "title": "...", "text": "..." }
}
```

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` / `POST` | `/scrape` | Scrape one URL (`mode`, `allow_browser`, `timeout_seconds`) |
| `POST` | `/scrape/bulk` | Bulk-scrape URLs grouped by domain |
| `GET` | `/scrape/compare` | Compare strategies side-by-side on one URL |
| `GET` | `/health` | Health status and proxy/config state |
| `GET` / `DELETE` | `/memory`, `/memory/clear` | View or reset per-domain cookie/failure memory (admin key) |

Swagger UI is served at `http://localhost:8000/docs`. You can also import `ScraperEngine` directly in Python without running an HTTP server.

<br>

## Under the hood

- **Optional per-domain proxy pool:** Not needed for most local runs. If you host on a cloud datacenter IP (like AWS EC2) where specific domains block datacenter ranges, route only those domains through an ordered proxy pool with lazy quota recovery while everything else goes direct.
- **SSRF & redirect safety:** Blocks private/loopback IPs before every request and on every redirect hop, strips credentials across origins, and enforces strict URL/body limits and API key auth.
- **CI:** GitHub Actions runs linting and offline tests on every push.

<br>

## Stack

Python, FastAPI, uvicorn, curl_cffi, BeautifulSoup, lxml, Playwright, Docker, GitHub Actions

<br>

<details>
<summary><strong>Run locally</strong></summary>
<br>

```bash
git clone [https://github.com/karnyadavdev/YADA-Scraper-API.git](https://github.com/karnyadavdev/YADA-Scraper-API.git)
cd YADA-Scraper-API
pip install -r requirements.txt
playwright install chromium   # optional, only for headless browser fallback
python yada_scraper.py
```

Docker is also included (`docker compose up -d --build` uses the slim HTTP-only image; use `Dockerfile` if you want headless Playwright inside the container).

</details>
