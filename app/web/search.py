"""Web search, Tavily API se (Phase 2).

Tavily ek search engine hai jo AI agents ke liye bana hai: sawaal bhejo, wo
top web pages ka chhota text (snippet) aur link lautata hai.

Free quota bachane ke liye:
- hamesha "basic" search (1 credit). "advanced" 2 credit leta hai.
- har search DailyCounter se ginti hoti hai (DAILY_WEB_SEARCH_LIMIT).
- free plan par card nahi hai, to limit paar hone par Tavily bas error deta
  hai (status 432), koi bill nahi.

API: POST https://api.tavily.com/search, header "Authorization: Bearer tvly-...".

Khabar wale sawaal (news, khabar, samachar, headlines...) par Tavily ka "news"
topic aur haal ka time (time_range "day") lagta hai, taaki purane pages ya
"Aaj Ki Khabar" naam ke TV show ke pages na aayein. Kuch na mile to ek baar
"week" se dobara (1 aur credit). Baaki sawaal pehle jaise "general" search.
Docs: docs.tavily.com, Search API (topic, time_range), 19 Dec 2026 ko dekha.
"""

from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.llm.rate_limit import DailyCounter, DailyLimitReached

log = logging.getLogger(__name__)

TAVILY_URL = "https://api.tavily.com/search"
MAX_SNIPPET_CHARS = 800

# Ye shabd hon to sawaal "khabar" wala hai (poora shabd match).
NEWS_WORDS = (
    "news", "khabar", "khabre", "khabren", "khabrein", "khabaren", "samachar",
    "headlines", "headline", "breaking", "surkhiyan",
)
# Khabar search ke query se ye bhare hue shabd hatate hain. "aaj ki khabar"
# jaise shabd TV show ke naam se milte hain, aur date to time_range sambhalta hai.
NEWS_FILLER = set(NEWS_WORDS) | {
    "aaj", "aj", "today", "todays", "today's", "kal", "abhi", "taaza", "taza", "latest",
    "ki", "ka", "ke", "kya", "hai", "hain", "mein", "me", "main", "batao", "bata", "do",
    "kuch", "koi", "sabse", "nayi", "naya", "nai", "the", "of", "in", "what", "is",
}
DEFAULT_NEWS_QUERY = "India top news"


def is_news_query(query: str) -> bool:
    """Kya sawaal khabar/news ka hai? Sirf poore shabd dekhte hain."""
    lower = (query or "").lower()
    return any(re.search(rf"(?<!\w){w}(?!\w)", lower) for w in NEWS_WORDS)


def news_search_query(query: str) -> str:
    """'aaj india ki khabar' -> 'india'. Kuch na bache to DEFAULT_NEWS_QUERY."""
    words = re.findall(r"[\w']+", (query or "").lower())
    kept = [w for w in words if w not in NEWS_FILLER]
    return " ".join(kept) or DEFAULT_NEWS_QUERY


class WebSearchError(Exception):
    """Web search nahi hua. Message user/model ko dikhane layak hai."""


@dataclass
class WebHit:
    title: str
    url: str
    text: str
    score: float
    published: str = ""  # news topic par Tavily ki published_date (jaise "Fri, 19 Dec 2026 ...")


class WebSearcher(Protocol):
    async def search(self, query: str, *, news: bool = False) -> list[WebHit]: ...


_ERRORS = {
    401: "Tavily key galat hai ya nahi mili (Cloud Run mein TAVILY_API_KEY check karo).",
    429: "Tavily ne kaha thoda ruko (bahut jaldi-jaldi search). Thodi der baad try karo.",
    432: "Tavily ki is mahine ki free limit poori ho gayi. Agle mahine ki 1 tarikh ko phir milegi.",
    433: "Tavily ki pay-as-you-go limit poori ho gayi.",
}


class TavilySearch:
    def __init__(
        self,
        api_key: str,
        http_client: httpx.AsyncClient,
        counter: DailyCounter,
        *,
        max_results: int = 5,
        timeout_seconds: float = 10,
    ) -> None:
        self._key = api_key
        self._http = http_client
        self._counter = counter
        self._max_results = max(1, min(max_results, 20))
        self._timeout = timeout_seconds

    async def search(self, query: str, *, news: bool = False) -> list[WebHit]:
        """news=True: Tavily news topic, pehle sirf aaj (day), kuch na mile to week."""
        query = query.strip()
        if not query:
            return []
        if not news:
            return await self._search({"query": query[:400], "topic": "general"})
        q = news_search_query(query)[:400]
        hits = await self._search({"query": q, "topic": "news", "time_range": "day"})
        if not hits:
            hits = await self._search({"query": q, "topic": "news", "time_range": "week"})
        return hits

    async def _search(self, params: dict) -> list[WebHit]:
        try:
            await self._counter.take()
        except DailyLimitReached as exc:
            raise WebSearchError("Aaj ki web search limit poori ho gayi. Kal try karo.") from exc
        started = time.monotonic()
        try:
            resp = await self._http.post(
                TAVILY_URL,
                headers={"Authorization": f"Bearer {self._key}"},
                json={
                    **params,
                    "search_depth": "basic",
                    "max_results": self._max_results,
                    "include_answer": False,
                    "include_raw_content": False,
                },
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            log.warning(
                "tavily request failed: %s (%.1fs)", type(exc).__name__, time.monotonic() - started
            )
            raise WebSearchError("Web search se connect nahi ho paya. Thodi der baad try karo.") from exc
        log.info(
            "tavily status %s (%.1fs, topic %s, time %s)", resp.status_code,
            time.monotonic() - started, params.get("topic"), params.get("time_range", "-"),
        )
        if resp.status_code != 200:
            log.warning("tavily status %s", resp.status_code)
            raise WebSearchError(
                _ERRORS.get(resp.status_code, f"Web search fail hua (status {resp.status_code}).")
            )
        try:
            results = resp.json().get("results") or []
        except ValueError as exc:
            raise WebSearchError("Web search ka jawab samajh nahi aaya.") from exc
        hits = []
        for r in results:
            url = str(r.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            hits.append(
                WebHit(
                    title=str(r.get("title") or url).strip()[:200],
                    url=url,
                    text=" ".join(str(r.get("content") or "").split())[:MAX_SNIPPET_CHARS],
                    score=float(r.get("score") or 0.0),
                    published=" ".join(str(r.get("published_date") or "").split())[:60],
                )
            )
        return hits


def web_hits_as_text(hits: list[WebHit]) -> str:
    if not hits:
        return "Web par is sawaal se juda kuch nahi mila."
    return "\n\n".join(
        f"[Web {i}: {h.title}, {h.url}" + (f", chhapa: {h.published}" if h.published else "")
        + f"]\n{h.text}"
        for i, h in enumerate(hits, start=1)
    )
