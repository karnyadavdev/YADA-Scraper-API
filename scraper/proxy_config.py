"""Optional outbound proxy support.

Turned ON by setting ``YADA_PROXY`` (falls back to ``HTTPS_PROXY`` / ``HTTP_PROXY``).
Turned OFF again with ``YADA_PROXY_OFF=1`` even if a proxy is inherited from the shell.

Everything that talks to the network takes its session/proxy from here so the
switch is global instead of being wired into a single layer.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from curl_cffi.requests import AsyncSession as _AsyncSession

_TRUTHY = {"1", "true", "yes", "on"}

__all__ = [
    "AsyncSession",
    "browser_proxy_options",
    "curl_proxies",
    "curl_proxies_for",
    "proxy_domains",
    "proxy_enabled",
    "proxy_insecure",
    "proxy_matches",
    "proxy_pool_status",
    "proxy_timeout_bonus",
    "proxy_timeout_bonus_for",
    "proxy_url",
    "proxy_urls",
    "proxied",
    "record_proxy_failure",
    "record_proxy_success",
    "reset_proxy_pool",
    "resolve_proxy_urls",
    "verify_for",
]


def proxy_urls() -> list[str]:
    """Return the ordered proxy pool, or ``[]`` when proxying is off.

    ``YADA_PROXIES`` may list several comma-separated proxy URLs in priority
    order. Without it, the legacy single ``YADA_PROXY`` (then ``HTTPS_PROXY``
    / ``HTTP_PROXY``) is the whole pool.
    """
    if os.environ.get("YADA_PROXY_OFF", "").strip().lower() in _TRUTHY:
        return []
    raw = os.environ.get("YADA_PROXIES", "").strip()
    if raw:
        values = [part.strip() for part in raw.split(",") if part.strip()]
    else:
        values = []
        for key in ("YADA_PROXY", "HTTPS_PROXY", "HTTP_PROXY"):
            value = os.environ.get(key, "").strip()
            if value:
                values = [value]
                break
    deduped: list[str] = []
    for value in values:
        if value not in deduped:
            deduped.append(value)
    return deduped


def proxy_url() -> str | None:
    """Return the primary configured proxy URL, or ``None`` when off."""
    urls = proxy_urls()
    return urls[0] if urls else None


_state_lock = threading.Lock()
_states_cache: dict | None = None
_states_path_cache: str | None = None


def _state_path() -> str:
    override = os.environ.get("YADA_PROXY_STATE_PATH", "").strip()
    if override:
        return override
    return str(Path(__file__).resolve().parent.parent / "scratch" / "proxy_key_state.json")


def _proxy_id(url: str) -> str:
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:12]
    try:
        host = urlsplit(url).hostname or "proxy"
    except ValueError:
        host = "proxy"
    return f"{host}:{digest}"


def reset_proxy_pool() -> None:
    global _states_cache, _states_path_cache
    with _state_lock:
        _states_cache = None
        _states_path_cache = None


def _read_states() -> dict:
    global _states_cache, _states_path_cache
    path = _state_path()
    with _state_lock:
        if _states_cache is not None and _states_path_cache == path:
            return _states_cache
        states: dict = {}
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict) and isinstance(data.get("proxies"), dict):
                states = data["proxies"]
        except (OSError, ValueError):
            states = {}
        _states_cache = states
        _states_path_cache = path
        return states


def _write_states(states: dict) -> None:
    path = Path(_state_path())
    tmp_path = path.with_suffix(".json.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(tmp_path, "w", encoding="utf-8") as handle:
            json.dump({"version": 1, "proxies": states}, handle)
        os.replace(tmp_path, path)
    except OSError:
        pass


def _backoff_delay(failures: int) -> float:
    if failures <= 1:
        return 3600.0
    if failures == 2:
        return 21600.0
    return 86400.0


def _record_proxy_state(url: str, status: str, *, delay: float | None = None) -> None:
    if not url:
        return
    proxy_id = _proxy_id(url)
    now = time.time()
    states = _read_states()
    with _state_lock:
        if status == "ok":
            if proxy_id in states:
                del states[proxy_id]
                _write_states(states)
            return
        previous = states.get(proxy_id) if isinstance(states.get(proxy_id), dict) else {}
        failures = int(previous.get("failures") or 0) + 1
        wait = _backoff_delay(failures) if delay is None else delay
        states[proxy_id] = {
            "status": status,
            "failures": failures,
            "next_check": now + wait,
            "updated_at": now,
        }
        _write_states(states)


def record_proxy_success(url: str) -> None:
    _record_proxy_state(url, "ok")


def _state_for(url: str) -> dict | None:
    states = _read_states()
    with _state_lock:
        state = states.get(_proxy_id(url))
    return dict(state) if isinstance(state, dict) else None


def proxy_pool_status() -> list[dict]:
    states = _read_states()
    now = time.time()
    rows = []
    with _state_lock:
        items = sorted(states.items())
    for proxy_id, state in items:
        if not isinstance(state, dict):
            continue
        next_check = float(state.get("next_check") or 0)
        rows.append(
            {
                "proxy_id": proxy_id,
                "status": state.get("status") or "unknown",
                "seconds_until_check": max(0, int(next_check - now)),
            }
        )
    return rows


def _scraperapi_key(url: str) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.hostname or "").lower()
    if not host.endswith("scraperapi.com"):
        return None
    password = parts.password or ""
    if password:
        return password
    username = parts.username or ""
    if username and not username.lower().startswith("scraperapi"):
        return username
    return None


async def _scraperapi_credits_left(url: str) -> int | None:
    key = _scraperapi_key(url)
    if not key:
        return None
    try:
        import httpx

        async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
            response = await client.get(
                "https://api.scraperapi.com/account", params={"api_key": key}
            )
    except Exception:
        return None
    if response.status_code != 200:
        return None
    try:
        data = response.json()
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    credits = data.get("creditsLeft")
    if isinstance(credits, int) and not isinstance(credits, bool):
        return max(0, credits)
    limit = data.get("requestLimit")
    count = data.get("requestCount")
    if isinstance(limit, int) and isinstance(count, int):
        return max(0, limit - count)
    return None


async def record_proxy_failure(url: str, *, suspected_exhausted: bool = False) -> None:
    if not url:
        return
    if _scraperapi_key(url):
        credits = await _scraperapi_credits_left(url)
        if credits == 0:
            _record_proxy_state(url, "exhausted")
            return
        if credits is not None and credits > 0:
            _record_proxy_state(url, "cooldown", delay=120.0)
            return
    if suspected_exhausted:
        _record_proxy_state(url, "exhausted")
    else:
        _record_proxy_state(url, "cooldown", delay=120.0)


async def resolve_proxy_urls(urls: list[str]) -> list[str]:
    now = time.time()
    eligible: list[str] = []
    for url in urls:
        state = _state_for(url)
        if state is None or state.get("status") == "ok":
            eligible.append(url)
            continue
        if now < float(state.get("next_check") or 0):
            continue
        if state.get("status") == "cooldown":
            eligible.append(url)
            continue
        if _scraperapi_key(url):
            credits = await _scraperapi_credits_left(url)
            if credits is not None and credits > 0:
                _record_proxy_state(url, "ok")
                eligible.append(url)
                continue
            _record_proxy_state(url, str(state.get("status") or "exhausted"))
            continue
        eligible.append(url)
    return eligible


def proxy_enabled() -> bool:
    return proxy_url() is not None


def proxy_insecure() -> bool:
    """Skip TLS verification while proxying.

    Needed for TLS-inspecting proxies (ScraperAPI and friends re-issue the
    target certificate with their own CA).  Off by default on purpose.
    """
    if not proxy_url():
        return False
    return os.environ.get("YADA_PROXY_INSECURE", "").strip().lower() in _TRUTHY


def proxy_timeout_bonus() -> float:
    """Extra seconds allowed per HTTP attempt while proxying.

    The proxy gateway adds real round-trip time (measured median ~4s), so
    tight per-attempt budgets need a bonus when the proxy is on. Returns 0
    when proxying is off so direct budgets stay exactly as configured.
    """
    if not proxy_url():
        return 0.0
    raw = (os.getenv("YADA_PROXY_TIMEOUT_BONUS", "10") or "").strip()
    try:
        value = float(raw)
    except ValueError:
        value = 10.0
    return max(0.0, min(value, 120.0))


def curl_proxies() -> dict:
    """curl_cffi ``proxies=`` payload (``{}`` when proxying is off)."""
    url = proxy_url()
    if not url:
        return {}
    return {"http": url, "https": url}


def proxy_domains() -> list | None:
    """Per-domain proxy pool from ``YADA_PROXY_DOMAINS``.

    ``None`` when unset -> current global behavior (proxy everything).
    Set to a comma-separated list -> only those domains are proxied; every
    other site stays direct. Entries match a host exactly or as a suffix
    (``reddit.com`` matches ``www.reddit.com``); ``*.d`` / ``d`` both work;
    ``*`` or ``all`` proxies everything. Default pool to start: reddit
    (``reddit.com,*.reddit.com,redd.it,*.redd.it`` + reddit.com subdomains).
    """
    raw = os.environ.get("YADA_PROXY_DOMAINS", "").strip()
    if not raw:
        return None
    return [d.strip().lower().lstrip(".") for d in raw.split(",") if d.strip()]


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def proxy_matches(url: str) -> bool:
    """Whether ``url`` should go through the proxy under the current pool."""
    domains = proxy_domains()
    if domains is None:
        return True
    host = _host(url)
    for entry in domains:
        if entry in ("*", "all"):
            return True
        base = entry[2:] if entry.startswith("*.") else entry
        if host == base or host.endswith("." + base):
            return True
    return False


def proxied(url: str) -> bool:
    """Whether proxying is on AND ``url`` is in the pool."""
    return proxy_url() is not None and proxy_matches(url)


def curl_proxies_for(url: str) -> dict:
    """Per-request curl_cffi ``proxies=`` for ``url`` (``{}`` when direct)."""
    url_value = proxy_url()
    if not url_value or not proxied(url):
        return {}
    return {"http": url_value, "https": url_value}


def verify_for(url: str) -> bool:
    """TLS verification for ``url``; off only for proxied + insecure."""
    return not (proxied(url) and proxy_insecure())


def proxy_timeout_bonus_for(url: str) -> float:
    """Timeout bonus applies only to requests actually proxied."""
    return proxy_timeout_bonus() if proxied(url) else 0.0


def browser_proxy_options() -> dict | None:
    """Playwright ``launch(proxy=...)`` payload (``None`` when proxying is off)."""
    url = proxy_url()
    if not url:
        return None
    parts = urlsplit(url)
    if parts.username and parts.password:
        return {
            "server": f"{parts.scheme}://{parts.hostname}:{parts.port}",
            "username": parts.username,
            "password": parts.password,
        }
    return {"server": url}


def AsyncSession(*args, **kwargs):
    """Drop-in replacement for ``curl_cffi.requests.AsyncSession`` with proxy wiring.

    Unrestricted mode (no ``YADA_PROXY_DOMAINS``): proxy applied session-wide,
    as before. Pool mode (``YADA_PROXY_DOMAINS`` set): session stays clean and
    ``safe_request`` applies ``proxies``/``verify`` per request and per redirect
    hop, so non-pool sites remain direct and keep TLS verification.
    """
    proxies = curl_proxies()
    if proxies and proxy_domains() is None:
        kwargs.setdefault("proxies", proxies)
        if proxy_insecure():
            kwargs.setdefault("verify", False)
    return _AsyncSession(*args, **kwargs)
