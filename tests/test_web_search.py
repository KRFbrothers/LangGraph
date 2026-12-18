import json

import httpx
import pytest

from app.llm.rate_limit import InMemoryDailyCounter
from app.web.search import TAVILY_URL, TavilySearch, WebSearchError, web_hits_as_text


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_basic_search_parses_results_and_sends_key():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"results": [
            {"title": "LangGraph release", "url": "https://example.com/a", "content": "v1.3  out", "score": 0.9},
            {"title": "bad", "url": "javascript:alert(1)", "content": "x"},
            {"url": "https://example.com/b", "content": "y" * 2000},
        ]})

    async with client(handler) as http:
        ts = TavilySearch("tvly-test", http, InMemoryDailyCounter(limit=5), max_results=3)
        hits = await ts.search("  langgraph latest  ")
    assert seen["url"] == TAVILY_URL
    assert seen["auth"] == "Bearer tvly-test"
    assert seen["body"]["search_depth"] == "basic" and seen["body"]["max_results"] == 3
    assert seen["body"]["query"] == "langgraph latest"
    assert [h.url for h in hits] == ["https://example.com/a", "https://example.com/b"]
    assert hits[0].text == "v1.3 out" and len(hits[1].text) == 800
    assert hits[1].title == "https://example.com/b"  # title na ho to link
    text = web_hits_as_text(hits)
    assert "[Web 1: LangGraph release, https://example.com/a]" in text


@pytest.mark.parametrize("code,word", [(401, "key"), (432, "free limit"), (500, "status 500")])
async def test_errors_become_clear_messages(code, word):
    async with client(lambda r: httpx.Response(code, json={})) as http:
        ts = TavilySearch("k", http, InMemoryDailyCounter(limit=5))
        with pytest.raises(WebSearchError, match=word):
            await ts.search("x")


async def test_network_error_and_daily_limit():
    def boom(request):
        raise httpx.ConnectError("no net")

    async with client(boom) as http:
        ts = TavilySearch("k", http, InMemoryDailyCounter(limit=1))
        with pytest.raises(WebSearchError, match="connect"):
            await ts.search("x")
        with pytest.raises(WebSearchError, match="limit"):
            await ts.search("y")  # counter ki 1 search ho chuki


async def test_empty_query_costs_nothing():
    calls = []
    async with client(lambda r: calls.append(r) or httpx.Response(200, json={})) as http:
        ts = TavilySearch("k", http, InMemoryDailyCounter(limit=1))
        assert await ts.search("   ") == []
    assert calls == []
    assert "kuch nahi mila" in web_hits_as_text([])


async def test_default_timeout_is_short_and_configurable(settings):
    seen = {}

    def handler(request: httpx.Request):
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, json={"results": []})

    async with client(handler) as http:
        await TavilySearch("k", http, InMemoryDailyCounter(limit=5)).search("x")
        assert seen["timeout"]["read"] == 10
        await TavilySearch("k", http, InMemoryDailyCounter(limit=5), timeout_seconds=7).search("y")
        assert seen["timeout"]["read"] == 7
    assert settings.web_search_timeout_seconds == 10
