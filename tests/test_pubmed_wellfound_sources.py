import json

import pytest
from bs4 import BeautifulSoup

import scraper.source_fast_paths as source_mod
from scraper.engine import ScraperEngine
from scraper.site_memory import SiteMemory


def _wellfound_html():
    payload = {
        "props": {
            "pageProps": {
                "JobListing:5243367": {
                    "id": 5243367,
                    "slug": "founding-ai-researcher",
                    "title": "Founding AI Researcher",
                    "compensation": "$150k - $200k",
                    "locationNames": ["San Francisco"],
                    "acceptedRemoteLocationNames": ["United States"],
                    "remote": True,
                    "primaryRole": {"name": "AI Researcher"},
                    "startup": {"__ref": "Startup:255932"},
                },
                "JobListing:5243359": {
                    "id": 5243359,
                    "slug": "founding-engineer",
                    "title": "Founding Engineer",
                    "compensation": "$50k - $120k",
                    "locationNames": [],
                    "remote": False,
                    "startup": {"__ref": "Startup:11576797"},
                },
                "Startup:255932": {"name": "TalkDoc", "slug": "talkdoc"},
                "Startup:11576797": {"name": "TherAssist", "slug": "therassist-1"},
            }
        }
    }
    return (
        '<html><head><script id="__NEXT_DATA__" type="application/json">'
        + json.dumps(payload)
        + "</script></head><body></body></html>"
    )


def _source_result(url, title):
    html = (
        f"<html><head><title>{title}</title></head><body>"
        f"<h1>{title}</h1><p>{title} useful captured source content for verification.</p>"
        "</body></html>"
    )
    return source_mod.SourceResult(
        True,
        html=html,
        status_code=200,
        reason="test source path",
        response_time=0.01,
        final_url=url,
    )


def test_wellfound_source_name_is_domain_scoped():
    assert source_mod.source_name("https://wellfound.com/jobs") == "wellfound"
    assert source_mod.source_name("https://www.wellfound.com/jobs/5243367-test") == "wellfound"
    assert source_mod.source_name("https://example.com/jobs") is None


def test_wellfound_next_data_extracts_jobs_and_companies():
    html, ok = source_mod.wellfound_next_data_to_html(_wellfound_html(), "https://wellfound.com/jobs")
    text = BeautifulSoup(html, "lxml").get_text(" ", strip=True)
    assert ok is True
    assert "Founding AI Researcher" in text
    assert "TalkDoc" in text
    assert "$150k - $200k" in text
    assert "Remote locations: United States" in text
    assert "https://wellfound.com/jobs/5243367-founding-ai-researcher" in text
    assert "Founding Engineer" in text
    assert "TherAssist" in text


def test_wellfound_next_data_rejects_missing_or_invalid_data():
    assert source_mod.wellfound_next_data_to_html("<html></html>", "https://wellfound.com/jobs") == ("", False)
    invalid = '<script id="__NEXT_DATA__">not-json</script>'
    assert source_mod.wellfound_next_data_to_html(invalid, "https://wellfound.com/jobs") == ("", False)
    empty = '<script id="__NEXT_DATA__">{"props": {}}</script>'
    assert source_mod.wellfound_next_data_to_html(empty, "https://wellfound.com/jobs") == ("", False)


@pytest.mark.asyncio
async def test_pubmed_auto_uses_existing_source_without_browser(monkeypatch, tmp_path):
    async def fake_pubmed(url, timeout=15.0):
        return _source_result(url, "Molegro Virtual Docker for Docking")

    monkeypatch.setattr(source_mod, "scrape_pubmed", fake_pubmed)
    engine = ScraperEngine()
    engine.memory = SiteMemory(str(tmp_path / "memory.json"))
    result = await engine.scrape(
        "https://pubmed.ncbi.nlm.nih.gov/31452104/",
        mode="auto",
        allow_browser=False,
    )
    assert result.ok is True
    assert result.winning_layer == "source_pubmed"


@pytest.mark.asyncio
async def test_wellfound_auto_uses_new_source_without_browser(monkeypatch, tmp_path):
    async def fake_wellfound(url, timeout=20.0):
        return _source_result(url, "Founding AI Researcher")

    monkeypatch.setattr(source_mod, "scrape_wellfound", fake_wellfound)
    engine = ScraperEngine()
    engine.memory = SiteMemory(str(tmp_path / "memory.json"))
    result = await engine.scrape("https://wellfound.com/jobs", mode="auto", allow_browser=False)
    assert result.ok is True
    assert result.winning_layer == "source_wellfound"


@pytest.mark.asyncio
async def test_pubmed_and_wellfound_bulk_preserve_order_without_browser(monkeypatch, tmp_path):
    async def fake_pubmed(url, timeout=15.0):
        return _source_result(url, f"PubMed {url}")

    async def fake_wellfound(url, timeout=20.0):
        return _source_result(url, f"Wellfound {url}")

    monkeypatch.setattr(source_mod, "scrape_pubmed", fake_pubmed)
    monkeypatch.setattr(source_mod, "scrape_wellfound", fake_wellfound)
    engine = ScraperEngine()
    engine.memory = SiteMemory(str(tmp_path / "memory.json"))
    pubmed_urls = [
        "https://pubmed.ncbi.nlm.nih.gov/31452104/",
        "https://pubmed.ncbi.nlm.nih.gov/12345678/",
    ]
    wellfound_urls = [
        "https://wellfound.com/jobs",
        "https://wellfound.com/company/talkdoc/jobs",
    ]
    pubmed_results = await engine.scrape_source_bulk(pubmed_urls, allow_browser=False)
    wellfound_results = await engine.scrape_source_bulk(wellfound_urls, allow_browser=False)
    assert [result.url for result in pubmed_results] == pubmed_urls
    assert [result.url for result in wellfound_results] == wellfound_urls
    assert [result.winning_layer for result in pubmed_results] == ["source_pubmed", "source_pubmed"]
    assert [result.winning_layer for result in wellfound_results] == ["source_wellfound", "source_wellfound"]
    assert all(result.ok for result in pubmed_results + wellfound_results)
