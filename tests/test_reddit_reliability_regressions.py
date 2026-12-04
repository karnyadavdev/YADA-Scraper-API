import asyncio
from types import SimpleNamespace

import pytest

from scraper import engine as engine_mod
from scraper import source_fast_paths as source_mod
from scraper.site_memory import SiteMemory


def _post_html(title="Test Title", sub="r/python", author="alice", body="", content_href="", comments=None):
    comments_html = "".join(
        f'<shreddit-comment author="{c_author}"><p>{c_text}</p></shreddit-comment>'
        for c_author, c_text in (comments or [])
    )
    body_html = f"<shreddit-post-text-body><p>{body}</p></shreddit-post-text-body>" if body else ""
    sub_attr = f'subreddit-prefixed-name="{sub}"' if sub else ""
    href_attr = f'content-href="{content_href}"' if content_href else ""
    return (
        f'<html><body><shreddit-post post-title="{title}" {sub_attr} author="{author}" {href_attr}>'
        f"{body_html}</shreddit-post>{comments_html}</body></html>"
    )


class _CookieJarStub:
    def __init__(self, store=None):
        self.store = dict(store or {})

    def set(self, name, value, domain=None):
        self.store[name] = value

    def items(self):
        return list(self.store.items())

    def clear(self):
        self.store.clear()


@pytest.mark.asyncio
async def test_valid_memory_cookies_override_stale_seed_cookies(tmp_path):
    memory = SiteMemory(str(tmp_path / "mem.json"))
    await memory.save_cookies(
        "https://www.reddit.com",
        [
            {"name": "token_v2", "value": "fresh_token"},
            {"name": "loid", "value": "fresh_loid"},
        ],
    )
    stale = [
        {"name": "token_v2", "value": "stale_token"},
        {"name": "loid", "value": "stale_loid"},
        {"name": "extra", "value": "keep"},
    ]

    merged = source_mod._merge_reddit_seed_cookies(seed_cookies=stale, memory=memory)

    assert merged["token_v2"] == "fresh_token"
    assert merged["loid"] == "fresh_loid"
    assert merged["extra"] == "keep"


@pytest.mark.asyncio
async def test_concurrent_cookie_solve_uses_single_flight_lock(monkeypatch, tmp_path):
    memory = SiteMemory(str(tmp_path / "mem.json"))
    source_mod._reddit_solved_at = 0.0
    solve_calls = 0

    async def fake_solve(session, url, timeout=10.0):
        nonlocal solve_calls
        solve_calls += 1
        await asyncio.sleep(0.02)
        return [
            {"name": "token_v2", "value": "solved_tok"},
            {"name": "loid", "value": "solved_loid"},
        ]

    monkeypatch.setattr(source_mod, "_solve_reddit_js_challenge", fake_solve)

    r1, r2, r3 = await asyncio.gather(
        source_mod._ensure_reddit_cookies(memory=memory, force_refresh=True, seen_at=0.0),
        source_mod._ensure_reddit_cookies(memory=memory, force_refresh=True, seen_at=0.0),
        source_mod._ensure_reddit_cookies(memory=memory, force_refresh=True, seen_at=0.0),
    )

    assert solve_calls == 1
    assert r1[0]["token_v2"] == "solved_tok"
    assert r2[0]["token_v2"] == "solved_tok"
    assert r3[0]["token_v2"] == "solved_tok"


@pytest.mark.asyncio
async def test_reddit_http_concurrency_is_bounded_to_two(monkeypatch):
    active = 0
    max_active = 0

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def fake_safe_get(session, url, **kwargs):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        try:
            await asyncio.sleep(0.02)
            return SimpleNamespace(
                status_code=200,
                text="<html><body></body></html>",
                headers={"content-type": "text/html"},
                url=url,
            )
        finally:
            active -= 1

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)

    results = await source_mod.scrape_reddit_bulk(
        [
            "https://www.reddit.com/search/?q=python",
            "https://www.reddit.com/search/?q=fastapi",
            "https://www.reddit.com/r/python/comments/a1/t1/",
            "https://www.reddit.com/r/python/comments/a2/t2/",
        ],
        cookies=[{"name": "token_v2", "value": "t"}, {"name": "loid", "value": "l"}],
    )

    assert len(results) == 4
    assert max_active == 2


@pytest.mark.asyncio
async def test_true_zero_comment_post_and_external_link_stay_valid(monkeypatch):
    seen_urls = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    post_html = _post_html(
        title="Release announcement v2",
        sub="r/python",
        body="Full changelog and migration instructions for release version two are over one hundred twenty characters long.",
        content_href="https://example.com/release-notes",
    )

    async def fake_safe_get(session, url, **kwargs):
        seen_urls.append(url)
        if url.endswith(".json"):
            return SimpleNamespace(status_code=403, text="blocked", headers={"content-type": "text/html"}, url=url)
        if "/svc/shreddit/comments/" in url:
            return SimpleNamespace(status_code=200, text="<html><body>Be the first to comment</body></html>", headers={"content-type": "text/html"}, url=url)
        return SimpleNamespace(status_code=200, text=post_html, headers={"content-type": "text/html"}, url=url)

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)

    res = await source_mod.scrape_reddit(
        "https://www.reddit.com/r/python/comments/rel2/release/",
        cookies=[{"name": "token_v2", "value": "t"}, {"name": "loid", "value": "l"}],
    )

    assert res.success is True
    assert "https://example.com/release-notes" not in seen_urls


@pytest.mark.asyncio
async def test_queryless_search_fails_fast_with_400_without_network(monkeypatch):
    calls = 0

    async def forbidden_get(*args, **kwargs):
        nonlocal calls
        calls += 1
        raise AssertionError("network request must not run for empty search query")

    monkeypatch.setattr(source_mod, "safe_get", forbidden_get)

    res_root = await source_mod.scrape_reddit("https://www.reddit.com/search/")
    res_sub = await source_mod.scrape_reddit("https://www.reddit.com/r/python/search/?sort=top")

    assert calls == 0
    assert res_root.success is False and res_root.status_code == 400
    assert res_sub.success is False and res_sub.status_code == 400


@pytest.mark.asyncio
async def test_shell_check_preserves_canonical_refetch_and_blocks_empty_shell(monkeypatch):
    seen_urls = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub({"token_v2": "t", "loid": "l"})

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def fake_safe_get(session, url, **kwargs):
        seen_urls.append(url)
        if url == "https://www.reddit.com/r/python/":
            return SimpleNamespace(
                status_code=200,
                text='<input id="canonical-url-updater" value="https://www.reddit.com/r/Python/">',
                headers={"content-type": "text/html"},
                url=url,
            )
        if url == "https://www.reddit.com/r/Python/":
            long_title = "How to parse HTML reliably in Python with BeautifulSoup and lxml today"
            return SimpleNamespace(
                status_code=200,
                text=(
                    f'<shreddit-post post-title="{long_title} 1" subreddit-prefixed-name="r/Python" author="a" permalink="/r/Python/comments/1/a/"></shreddit-post>'
                    f'<shreddit-post post-title="{long_title} 2" subreddit-prefixed-name="r/Python" author="b" permalink="/r/Python/comments/2/b/"></shreddit-post>'
                ),
                headers={"content-type": "text/html"},
                url=url,
            )
        return SimpleNamespace(
            status_code=200,
            text="<html><body>Skip to main content Open navigation Log in to Reddit</body></html>",
            headers={"content-type": "text/html"},
            url=url,
        )

    async def fake_solve(*args, **kwargs):
        return None

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)
    monkeypatch.setattr(source_mod, "_solve_reddit_js_challenge", fake_solve)

    listing = await source_mod.scrape_reddit_bulk(
        ["https://www.reddit.com/r/python/"],
        cookies=[{"name": "token_v2", "value": "t"}, {"name": "loid", "value": "l"}],
    )
    assert listing[0].success is True
    assert "https://www.reddit.com/r/Python/" in seen_urls

    seen_urls.clear()
    shell = await source_mod.scrape_reddit_bulk(
        ["https://www.reddit.com/r/python/comments/999/test/"],
        cookies=[{"name": "token_v2", "value": "t"}, {"name": "loid", "value": "l"}],
    )
    assert shell[0].success is False
    assert "bot challenge" in shell[0].reason.lower()
    assert not any("/svc/shreddit/comments/" in u for u in seen_urls)


@pytest.mark.asyncio
async def test_blocked_comments_endpoint_fails_even_with_post_body_and_retries_in_fresh_session(monkeypatch, tmp_path):
    memory = SiteMemory(str(tmp_path / "mem.json"))
    await memory.save_cookies(
        "https://www.reddit.com",
        [{"name": "token_v2", "value": "stale_tok"}, {"name": "loid", "value": "stale_loid"}],
    )
    sessions_created = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub()
            sessions_created.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    post_page = _post_html(
        title="Great mechanical keyboards",
        sub="r/keyboards",
        body="This body text is deliberately longer than one hundred and twenty characters so post body alone used to mask blocked comments.",
    )
    comments_page = _post_html(
        title="Great mechanical keyboards",
        sub="r/keyboards",
        comments=[("bob", "Check out Topre or HHKB switches for long coding sessions." * 2)],
    )

    async def fake_safe_get(session, url, **kwargs):
        token = session.cookies.store.get("token_v2")
        if url.endswith(".json"):
            return SimpleNamespace(status_code=403, text="blocked", headers={"content-type": "text/html"}, url=url)
        if "/svc/shreddit/comments/" in url:
            if token == "fresh_tok":
                return SimpleNamespace(status_code=200, text=comments_page, headers={"content-type": "text/html"}, url=url)
            return SimpleNamespace(status_code=403, text="Prove your humanity", headers={"content-type": "text/html"}, url=url)
        return SimpleNamespace(status_code=200, text=post_page, headers={"content-type": "text/html"}, url=url)

    async def fake_solve(session, url, timeout=10.0):
        return [{"name": "token_v2", "value": "fresh_tok"}, {"name": "loid", "value": "fresh_loid"}]

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)
    monkeypatch.setattr(source_mod, "_solve_reddit_js_challenge", fake_solve)

    results = await source_mod.scrape_reddit_bulk(
        ["https://www.reddit.com/r/keyboards/comments/abc123/great_mechanical_keyboards/"],
        memory=memory,
    )

    assert len(results) == 1
    assert results[0].success is True
    assert "Comments" in results[0].html
    assert "bob: Check out Topre" in results[0].html
    assert any(s.cookies.store.get("token_v2") == "fresh_tok" for s in sessions_created)
    assert len({id(s) for s in sessions_created}) >= 2


@pytest.mark.asyncio
async def test_input_sub_fallback_share_redirect_and_crosspost_follow(monkeypatch):
    seen_urls = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    crosspost_html = _post_html(
        title="Need to buy a new phone",
        sub="r/indianphones",
        author="SS_07070",
        content_href="/r/samsunggalaxy/comments/1qy6n6x/need_to_buy_a_new_phone/",
    )
    target_post_html = _post_html(
        title="Need to buy a new phone",
        sub="r/samsunggalaxy",
        author="SS_07070",
        body="Looking for camera and battery life recommendations under budget around 40k.",
    )
    target_comments_html = _post_html(
        comments=[("Super_Lawfulness_284", "S24 ultra if you can stretch the budget or S23 FE for something reasonable.")],
    )
    share_post_html = _post_html(
        title="Redirected share link post",
        sub="",
        author="carol",
        body="Short body here." * 3,
    )
    share_comments_html = _post_html(
        comments=[("dan", "Here is a helpful comment with lots of real context for testing share redirects." * 2)],
    )

    async def fake_safe_get(session, url, **kwargs):
        seen_urls.append(url)
        if url.endswith(".json"):
            return SimpleNamespace(status_code=403, text="blocked", headers={"content-type": "text/html"}, url=url)
        if url == "https://www.reddit.com/comments/1qy8y68/":
            return SimpleNamespace(status_code=200, text=crosspost_html, headers={"content-type": "text/html"}, url=url)
        if url == "https://www.reddit.com/svc/shreddit/comments/r/indianphones/1qy8y68":
            return SimpleNamespace(status_code=200, text="<html><body><shreddit-comment-composer></shreddit-comment-composer>Comments Section Nobody responded yet.</body></html>", headers={"content-type": "text/html"}, url=url)
        if url == "https://www.reddit.com/comments/1qy6n6x/need_to_buy_a_new_phone/":
            return SimpleNamespace(status_code=200, text=target_post_html, headers={"content-type": "text/html"}, url=url)
        if url == "https://www.reddit.com/svc/shreddit/comments/r/samsunggalaxy/1qy6n6x":
            return SimpleNamespace(status_code=200, text=target_comments_html, headers={"content-type": "text/html"}, url=url)
        if url == "https://www.reddit.com/r/askindia/s/shareToken":
            return SimpleNamespace(
                status_code=200,
                text=share_post_html,
                headers={"content-type": "text/html"},
                url="https://www.reddit.com/r/askindia/comments/xyz999/redirected_share_link_post/",
            )
        if url == "https://www.reddit.com/svc/shreddit/comments/r/askindia/xyz999":
            return SimpleNamespace(status_code=200, text=share_comments_html, headers={"content-type": "text/html"}, url=url)
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)

    creds = [{"name": "token_v2", "value": "tok"}, {"name": "loid", "value": "loid"}]
    results = await source_mod.scrape_reddit_bulk(
        [
            "https://www.reddit.com/r/indianphones/comments/1qy8y68/",
            "https://www.reddit.com/r/askindia/s/shareToken",
        ],
        cookies=creds,
    )

    assert results[0].success is True
    assert "Super_Lawfulness_284: S24 ultra" in results[0].html
    assert "r/indianphones" in results[0].html
    assert "https://www.reddit.com/svc/shreddit/comments/r/indianphones/1qy8y68" in seen_urls

    assert results[1].success is True
    assert "dan: Here is a helpful comment" in results[1].html
    assert results[1].final_url == "https://www.reddit.com/comments/xyz999/redirected_share_link_post/"


@pytest.mark.asyncio
async def test_engine_short_circuits_failed_reddit_without_layer2_shell_leak(monkeypatch, tmp_path):
    async def fake_failed_reddit(url, **kwargs):
        return source_mod.SourceResult(
            False,
            html="<html><body>Skip to main content Open navigation Log in to Reddit</body></html>",
            status_code=200,
            reason="Reddit HTML source path got bot challenge",
            final_url=url,
        )

    async def forbidden_fallback(*args, **kwargs):
        raise AssertionError("layer2_cookie fallback must not execute after source_reddit fails")

    monkeypatch.setattr(engine_mod, "source_scrape", fake_failed_reddit)
    monkeypatch.setattr(engine_mod, "raw_scrape", forbidden_fallback)
    monkeypatch.setattr(engine_mod, "quick_scrape", forbidden_fallback)

    eng = engine_mod.ScraperEngine()
    eng.memory = SiteMemory(str(tmp_path / "mem.json"))

    res = await eng.scrape("https://www.reddit.com/r/python/comments/abc/test/", mode="auto")

    assert res.ok is False
    assert res.usable is False
    assert res.winning_layer == "source_reddit"
    assert [a["layer"] for a in res.tries] == ["source_reddit"]
    assert "false_positive:reddit_nav_shell" in res.diagnostics


def test_diagnostics_flags_raw_reddit_nav_shell_as_false_positive():
    html = (
        "<html><body>Skip to main content Open navigation Go to Reddit Home "
        "Log in to Reddit " + ("menu item " * 80) + "</body></html>"
    )
    diags = engine_mod._diagnostics_for_capture(
        html=html,
        status_code=200,
        reason="OK",
        url="https://www.reddit.com/r/python/comments/abc/test/",
    )
    assert "false_positive:reddit_nav_shell" in diags


@pytest.mark.asyncio
async def test_engine_preserves_400_on_queryless_reddit_search(monkeypatch, tmp_path):
    async def forbidden_get(*args, **kwargs):
        raise AssertionError("network request must not run for empty search query")

    monkeypatch.setattr(source_mod, "safe_get", forbidden_get)

    eng = engine_mod.ScraperEngine()
    eng.memory = SiteMemory(str(tmp_path / "mem.json"))

    res = await eng.scrape("https://www.reddit.com/search/", mode="auto")

    assert res.ok is False
    assert res.usable is False
    assert res.status_code == 400
    assert res.winning_layer == "source_reddit"


def test_reddit_canonical_url_strips_json_on_listings_and_profiles():
    assert (
        source_mod.reddit_canonical_url("https://old.reddit.com/r/python/new.json?t=week")
        == "https://www.reddit.com/r/python/new/?t=week"
    )
    assert (
        source_mod.reddit_canonical_url("https://www.reddit.com/r/python.json")
        == "https://www.reddit.com/r/python/"
    )
    assert (
        source_mod.reddit_canonical_url("https://www.reddit.com/user/spez.json")
        == "https://www.reddit.com/user/spez/"
    )
    assert (
        source_mod.reddit_json_url("https://www.reddit.com/r/python/new.json")
        == "https://www.reddit.com/r/python/new.json"
    )


@pytest.mark.asyncio
async def test_subreddit_json_listing_falls_back_to_html_listing(monkeypatch):
    seen_urls = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    listing_html = (
        '<shreddit-post post-title="FastAPI async best practices in production" subreddit-prefixed-name="r/python" author="dev1" permalink="/r/python/comments/101/fastapi/"></shreddit-post>'
        '<shreddit-post post-title="Typing generics cleanly in Python 3.13 today" subreddit-prefixed-name="r/python" author="dev2" permalink="/r/python/comments/102/typing/"></shreddit-post>'
    )

    async def fake_safe_get(session, url, **kwargs):
        seen_urls.append(url)
        if url.endswith(".json"):
            return SimpleNamespace(status_code=403, text="blocked", headers={"content-type": "text/html"}, url=url)
        return SimpleNamespace(status_code=200, text=listing_html, headers={"content-type": "text/html"}, url=url)

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)

    res = await source_mod.scrape_reddit(
        "https://www.reddit.com/r/python/new.json",
        cookies=[{"name": "token_v2", "value": "tok"}, {"name": "loid", "value": "loid"}],
    )

    assert res.success is True
    assert "https://www.reddit.com/r/python/new.json" in seen_urls
    assert "https://www.reddit.com/r/python/new/" in seen_urls
    assert "FastAPI async best practices" in res.html


@pytest.mark.asyncio
async def test_user_profile_parses_comments_and_bio_and_rejects_nav_shell(monkeypatch):
    seen_urls = []

    class FakeSession:
        def __init__(self, *args, **kwargs):
            self.cookies = _CookieJarStub()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    spez_html = """
    <html><body>
      <shreddit-feed>
        <h1>spez</h1>
        <aside>
          <p>Reddit CEO</p>
          <p>941,466 post karma, 756,633 comment karma</p>
          <p>Karma</p>
          <p>4,083</p>
          <p>Contributions</p>
          <p>21 y Cake day: Jun 6, 2005</p>
          <p>Reddit Age</p>
        </aside>
        <article aria-label="Reddit Q3 AMA">
          <shreddit-profile-comment></shreddit-profile-comment>
          <p>For people coming to Reddit every week, discovery matters.</p>
          <a href="/r/RDDT/comments/abc/ama/">View comment</a>
        </article>
      </shreddit-feed>
    </body></html>
    """
    bio_only_html = """
    <html><body>
      <shreddit-feed>
        <h1>ss</h1>
        <aside>
          <p>u/SS_07070</p>
          <p>lemmi treat your cavities</p>
          <p>145 post karma, 70 comment karma</p>
          <p>Karma</p>
          <p>4 y Cake day: Mar 26, 2022</p>
        </aside>
      </shreddit-feed>
    </body></html>
    """
    nav_shell = "<html><body>Skip to main content Open navigation Log in to Reddit</body></html>"

    async def fake_safe_get(session, url, **kwargs):
        seen_urls.append(url)
        if url.endswith(".json"):
            return SimpleNamespace(status_code=403, text="blocked", headers={"content-type": "text/html"}, url=url)
        if "/user/spez/" in url:
            return SimpleNamespace(status_code=200, text=spez_html, headers={"content-type": "text/html"}, url=url)
        if "/u/SS_07070/" in url:
            return SimpleNamespace(status_code=200, text=bio_only_html, headers={"content-type": "text/html"}, url=url)
        return SimpleNamespace(status_code=200, text=nav_shell, headers={"content-type": "text/html"}, url=url)

    async def no_solve(*args, **kwargs):
        return None

    monkeypatch.setattr(source_mod, "AsyncSession", FakeSession)
    monkeypatch.setattr(source_mod, "safe_get", fake_safe_get)
    monkeypatch.setattr(source_mod, "_solve_reddit_js_challenge", no_solve)

    creds = [{"name": "token_v2", "value": "tok"}, {"name": "loid", "value": "loid"}]
    results = await source_mod.scrape_reddit_bulk(
        [
            "https://www.reddit.com/user/spez/",
            "https://www.reddit.com/u/SS_07070/",
            "https://www.reddit.com/user/blocked_shell/",
        ],
        cookies=creds,
    )

    assert results[0].success is True
    assert "Reddit CEO" in results[0].html
    assert "Contributions: 4,083" in results[0].html
    assert "discovery matters." in results[0].html

    assert results[1].success is True
    assert "lemmi treat your cavities" in results[1].html

    assert results[2].success is False
    assert "bot challenge" in results[2].reason.lower()

    raw_profile_diags = engine_mod._diagnostics_for_capture(
        html="<html><body>Skip to main content Open navigation <shreddit-feed>profile</shreddit-feed></body></html>",
        status_code=200,
        reason="OK",
        url="https://www.reddit.com/user/spez/",
    )
    assert "false_positive:reddit_nav_shell" not in raw_profile_diags


def test_extracted_reddit_doc_discussing_login_not_flagged_as_login_wall():
    extracted = (
        "<!doctype html><html><head><title>u/spez</title></head>"
        "<body><h1>u/spez</h1><h2>Activity</h2>"
        "<p>About that login screen (u/spez score 0)</p></body></html>"
    )
    diags = engine_mod._diagnostics_for_capture(
        html=extracted,
        status_code=200,
        reason="Reddit HTML source path",
        url="https://www.reddit.com/user/spez/submitted/",
    )
    assert "login_wall_possible" not in diags
