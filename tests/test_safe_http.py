import pytest

from scraper import safe_http
from scraper import source_fast_paths
from scraper.safe_http import ResponseTooLargeError, TooManyRedirectsError, resolve_request_timeout, safe_request


class _Quit:
    def __init__(self):
        self.was_set = False

    def set(self):
        self.was_set = True


class FakeResponse:
    def __init__(self, status=200, headers=None, chunks=(), url=""):
        self.status_code = status
        self.headers = headers or {}
        self._chunks = list(chunks)
        self.url = url
        self.content = b""
        self.history = []
        self.quit_now = _Quit()
        self.closed = False

    async def aiter_content(self):
        for chunk in self._chunks:
            yield chunk
        await self.aclose()

    async def aclose(self):
        self.closed = True

    @property
    def text(self):
        return self.content.decode("utf-8", errors="replace")


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False


@pytest.fixture
def allow_test_urls(monkeypatch):
    seen = []

    async def normalize(url):
        seen.append(url)
        if "127.0.0.1" in url:
            raise ValueError("private")
        return url

    monkeypatch.setattr(safe_http, "normalize_public_url", normalize)
    return seen


@pytest.fixture(autouse=True)
def _isolated_proxy_pool(tmp_path, monkeypatch):
    from scraper import proxy_config

    for key in ("YADA_PROXY", "YADA_PROXIES", "YADA_PROXY_OFF", "HTTPS_PROXY",
                "HTTP_PROXY", "YADA_PROXY_DOMAINS", "YADA_PROXY_STATE_PATH",
                "YADA_PROXY_INSECURE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("YADA_PROXY_STATE_PATH", str(tmp_path / "proxy_state.json"))
    proxy_config.reset_proxy_pool()
    yield
    proxy_config.reset_proxy_pool()


@pytest.mark.asyncio
async def test_redirects_are_manually_validated_and_sensitive_headers_are_stripped(
    allow_test_urls,
):
    first = FakeResponse(
        302,
        {"location": "https://other.example/final"},
        url="https://start.example/path",
    )
    final = FakeResponse(200, chunks=[b"safe"], url="https://other.example/final")
    session = FakeSession([first, final])

    response = await safe_request(
        session,
        "GET",
        "https://start.example/path",
        headers={"Authorization": "secret", "Cookie": "a=b", "Accept": "text/html"},
        cookies={"session": "secret"},
        auth=("user", "pass"),
    )

    assert allow_test_urls == [
        "https://start.example/path",
        "https://other.example/final",
    ]
    assert response.content == b"safe"
    assert len(response.history) == 1
    _, _, second_kwargs = session.calls[1]
    assert second_kwargs["headers"] == {"Accept": "text/html"}
    assert "cookies" not in second_kwargs
    assert "auth" not in second_kwargs
    assert all(call[2]["allow_redirects"] is False for call in session.calls)
    assert all(call[2]["stream"] is True for call in session.calls)


@pytest.mark.asyncio
async def test_redirect_to_private_target_is_rejected_before_second_request(allow_test_urls):
    response = FakeResponse(302, {"location": "http://127.0.0.1/admin"})
    session = FakeSession([response])

    with pytest.raises(ValueError, match="private"):
        await safe_request(session, "GET", "https://public.example")

    assert len(session.calls) == 1


@pytest.mark.asyncio
async def test_rejected_redirect_releases_the_stream(allow_test_urls):
    response = FakeResponse(302, {"location": "http://127.0.0.1/admin"})
    session = FakeSession([response])

    with pytest.raises(ValueError, match="private"):
        await safe_request(session, "GET", "https://public.example")

    assert response.closed is True


@pytest.mark.asyncio
async def test_mid_stream_failure_releases_the_stream(allow_test_urls):
    class _BoomResponse(FakeResponse):
        async def aiter_content(self):
            yield b"partial"
            raise RuntimeError("connection reset")

    response = _BoomResponse(200, {"content-type": "text/html"})
    session = FakeSession([response])

    with pytest.raises(RuntimeError, match="connection reset"):
        await safe_request(session, "GET", "https://public.example")

    assert response.closed is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("module", "scrape"),
    [
        (source_fast_paths, lambda: source_fast_paths.scrape_http_meta_page(
            "https://public.example/article", "medium"
        )),
        (source_fast_paths, lambda: source_fast_paths.scrape_medium(
            "https://public.example/article"
        )),
    ],
)
async def test_named_source_transports_reject_private_redirects_before_following(
    monkeypatch, allow_test_urls, module, scrape
):
    session = FakeSession([
        FakeResponse(302, {"location": "http://127.0.0.1/admin"})
    ])
    monkeypatch.setattr(module, "AsyncSession", lambda *args, **kwargs: session)

    result = await scrape()

    assert result.success is False
    assert len(session.calls) == 1
    assert session.calls[0][2]["allow_redirects"] is False


@pytest.mark.asyncio
async def test_303_rewrites_post_to_get_but_307_preserves_method_and_body(allow_test_urls):
    session = FakeSession(
        [
            FakeResponse(307, {"location": "/still-post"}),
            FakeResponse(303, {"location": "/now-get"}),
            FakeResponse(200, chunks=[b"ok"]),
        ]
    )

    await safe_request(session, "POST", "https://public.example/start", data=b"body")

    assert [call[0] for call in session.calls] == ["POST", "POST", "GET"]
    assert session.calls[1][2]["data"] == b"body"
    assert "data" not in session.calls[2][2]


@pytest.mark.asyncio
async def test_decoded_body_is_stopped_at_limit(allow_test_urls):
    response = FakeResponse(200, chunks=[b"1234", b"5678"])
    session = FakeSession([response])

    with pytest.raises(ResponseTooLargeError, match="Decoded response body"):
        await safe_request(
            session, "GET", "https://public.example", response_limit=7
        )

    assert response.quit_now.was_set
    assert response.closed


@pytest.mark.asyncio
async def test_declared_oversize_body_is_rejected_without_reading(allow_test_urls):
    response = FakeResponse(200, {"content-length": "99"}, chunks=[b"unused"])
    session = FakeSession([response])

    with pytest.raises(ResponseTooLargeError, match="Content-Length"):
        await safe_request(
            session, "GET", "https://public.example", response_limit=10
        )

    assert response.quit_now.was_set


@pytest.mark.asyncio
async def test_redirect_limit_is_enforced(allow_test_urls):
    responses = [FakeResponse(302, {"location": f"/hop-{index}"}) for index in range(3)]
    session = FakeSession(responses)

    with pytest.raises(TooManyRedirectsError):
        await safe_request(
            session, "GET", "https://public.example/start", max_redirects=2
        )

    assert len(session.calls) == 3


class _SessionWithTimeout:
    def __init__(self, timeout=None):
        self.timeout = timeout


def test_bad_declared_timeout_falls_back_to_the_default():
    assert resolve_request_timeout(_SessionWithTimeout(), "banana") == (
        safe_http.request_timeout_seconds()
    )


def test_non_numeric_declared_timeout_falls_back():
    assert resolve_request_timeout(_SessionWithTimeout(), object()) == (
        safe_http.request_timeout_seconds()
    )


def test_valid_numeric_string_declared_timeout_is_honored():
    assert resolve_request_timeout(_SessionWithTimeout(), "45") == 45.0


@pytest.mark.asyncio
async def test_referer_and_origin_are_stripped_on_cross_origin_redirect(allow_test_urls):
    first = FakeResponse(
        302,
        {"location": "https://other.example/final"},
        url="https://start.example/path",
    )
    final = FakeResponse(200, chunks=[b"safe"], url="https://other.example/final")
    session = FakeSession([first, final])

    await safe_request(
        session,
        "GET",
        "https://start.example/path",
        headers={
            "Referer": "https://start.example/secret-page",
            "Origin": "https://start.example",
            "Accept": "text/html",
        },
    )

    _, _, second_kwargs = session.calls[1]
    assert second_kwargs["headers"] == {"Accept": "text/html"}


@pytest.mark.asyncio
async def test_referer_survives_same_origin_redirect(allow_test_urls):
    first = FakeResponse(
        302,
        {"location": "https://start.example/next"},
        url="https://start.example/path",
    )
    final = FakeResponse(200, chunks=[b"ok"], url="https://start.example/next")
    session = FakeSession([first, final])

    await safe_request(
        session,
        "GET",
        "https://start.example/path",
        headers={"Referer": "https://start.example/", "Accept": "text/html"},
    )

    _, _, second_kwargs = session.calls[1]
    assert second_kwargs["headers"]["Referer"] == "https://start.example/"


PROXY_ONE = "http://scraperapi:key-one@proxy-server.scraperapi.com:8001"
PROXY_TWO = "http://scraperapi:key-two@proxy-server.scraperapi.com:8001"
QUOTA_BODY = b"You have exhausted the API Credits available in this monthly cycle."


def _stub_zero_credits(monkeypatch):
    from scraper import proxy_config

    async def fake_credits(url):
        return 0

    monkeypatch.setattr(proxy_config, "_scraperapi_credits_left", fake_credits)


@pytest.mark.asyncio
async def test_quota_exhausted_proxy_fails_over_and_is_skipped_next_time(
    allow_test_urls, monkeypatch
):
    monkeypatch.setenv("YADA_PROXIES", f"{PROXY_ONE},{PROXY_TWO}")
    _stub_zero_credits(monkeypatch)
    session = FakeSession(
        [
            FakeResponse(403, chunks=[QUOTA_BODY], url="https://old.reddit.com/r/x"),
            FakeResponse(200, chunks=[b"ok"], url="https://old.reddit.com/r/x"),
        ]
    )

    response = await safe_request(session, "GET", "https://old.reddit.com/r/x")

    assert response.content == b"ok"
    assert "key-one" in session.calls[0][2]["proxies"]["https"]
    assert "key-two" in session.calls[1][2]["proxies"]["https"]

    second_session = FakeSession(
        [FakeResponse(200, chunks=[b"ok2"], url="https://old.reddit.com/r/x")]
    )
    response = await safe_request(second_session, "GET", "https://old.reddit.com/r/x")

    assert response.content == b"ok2"
    assert len(second_session.calls) == 1
    assert "key-two" in second_session.calls[0][2]["proxies"]["https"]


@pytest.mark.asyncio
async def test_all_proxies_exhausted_falls_back_to_direct(allow_test_urls, monkeypatch):
    monkeypatch.setenv("YADA_PROXIES", f"{PROXY_ONE},{PROXY_TWO}")
    _stub_zero_credits(monkeypatch)
    session = FakeSession(
        [
            FakeResponse(403, chunks=[QUOTA_BODY], url="https://old.reddit.com/r/x"),
            FakeResponse(403, chunks=[QUOTA_BODY], url="https://old.reddit.com/r/x"),
            FakeResponse(200, chunks=[b"direct"], url="https://old.reddit.com/r/x"),
        ]
    )

    response = await safe_request(session, "GET", "https://old.reddit.com/r/x")

    assert response.content == b"direct"
    assert session.calls[2][2]["proxies"] == {}


@pytest.mark.asyncio
async def test_non_pool_domain_stays_direct_with_proxy_pool(allow_test_urls, monkeypatch):
    monkeypatch.setenv("YADA_PROXIES", f"{PROXY_ONE},{PROXY_TWO}")
    monkeypatch.setenv("YADA_PROXY_DOMAINS", "reddit.com")
    session = FakeSession([FakeResponse(200, chunks=[b"ok"], url="https://example.com/")])

    response = await safe_request(session, "GET", "https://example.com/")

    assert response.content == b"ok"
    assert session.calls[0][2]["proxies"] == {}
