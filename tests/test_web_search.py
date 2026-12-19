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


# ---------- khabar wale sawaal: news topic + haal ka time ----------
from app.web.search import DEFAULT_NEWS_QUERY, is_news_query, news_search_query  # noqa: E402


@pytest.mark.parametrize("q,news", [
    ("aaj india ki khabar", True),
    ("aaj India mein kya khabar hai", True),
    ("latest tech news", True),
    ("cricket headlines", True),
    ("latest langgraph version", False),
    ("aaj mausam kaisa hai", False),
    ("newspaper ka naam", False),  # poora shabd hi
])
def test_is_news_query(q, news):
    assert is_news_query(q) is news


def test_news_query_drops_filler_words():
    assert news_search_query("aaj india ki khabar") == "india"
    assert news_search_query("Cricket ki latest news batao") == "cricket"
    assert news_search_query("aaj ki khabar") == DEFAULT_NEWS_QUERY


async def test_news_search_uses_news_topic_and_today():
    bodies = []

    def handler(request: httpx.Request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": [
            {"title": "Aaj ki badi khabar", "url": "https://news.example/a", "content": "x",
             "score": 0.9, "published_date": "Fri, 19 Dec 2026 08:00:00 GMT"},
        ]})

    async with client(handler) as http:
        counter = InMemoryDailyCounter(limit=5)
        hits = await TavilySearch("k", http, counter).search("aaj india ki khabar", news=True)
    assert len(bodies) == 1 and counter.used == 1
    assert bodies[0]["topic"] == "news" and bodies[0]["time_range"] == "day"
    assert bodies[0]["query"] == "india" and bodies[0]["search_depth"] == "basic"
    assert hits[0].published.startswith("Fri, 19 Dec 2026")
    assert "chhapa: Fri, 19 Dec 2026" in web_hits_as_text(hits)


async def test_news_search_falls_back_to_week_once():
    bodies = []

    def handler(request: httpx.Request):
        body = json.loads(request.content)
        bodies.append(body)
        if body["time_range"] == "day":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"results": [{"url": "https://news.example/w", "content": "y"}]})

    async with client(handler) as http:
        counter = InMemoryDailyCounter(limit=5)
        hits = await TavilySearch("k", http, counter).search("cricket news", news=True)
    assert [b["time_range"] for b in bodies] == ["day", "week"] and counter.used == 2
    assert [h.url for h in hits] == ["https://news.example/w"]


async def test_normal_search_stays_general():
    bodies = []

    def handler(request: httpx.Request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"results": []})

    async with client(handler) as http:
        await TavilySearch("k", http, InMemoryDailyCounter(limit=5)).search("langgraph version")
    assert bodies[0]["topic"] == "general" and "time_range" not in bodies[0]
    assert len(bodies) == 1  # khaali par dobara search nahi
