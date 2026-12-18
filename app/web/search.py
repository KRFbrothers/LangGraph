"""Web search, Tavily API se (Phase 2).

Tavily ek search engine hai jo AI agents ke liye bana hai: sawaal bhejo, wo
top web pages ka chhota text (snippet) aur link lautata hai.

Free quota bachane ke liye:
- hamesha "basic" search (1 credit). "advanced" 2 credit leta hai.
- har search DailyCounter se ginti hoti hai (DAILY_WEB_SEARCH_LIMIT).
- free plan par card nahi hai, to limit paar hone par Tavily bas error deta
  hai (status 432), koi bill nahi.

API: POST https://api.tavily.com/search, header "Authorization: Bearer tvly-...".
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Protocol

import httpx

from app.llm.rate_limit import DailyCounter, DailyLimitReached

log = logging.getLogger(__name__)

TAVILY_URL = "https://api.tavily.com/search"
MAX_SNIPPET_CHARS = 800


class WebSearchError(Exception):
    """Web search nahi hua. Message user/model ko dikhane layak hai."""


@dataclass
class WebHit:
    title: str
    url: str
    text: str
    score: float


class WebSearcher(Protocol):
    async def search(self, query: str) -> list[WebHit]: ...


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

    async def search(self, query: str) -> list[WebHit]:
        query = query.strip()
        if not query:
            return []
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
                    "query": query[:400],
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
        log.info("tavily status %s (%.1fs)", resp.status_code, time.monotonic() - started)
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
                )
            )
        return hits


def web_hits_as_text(hits: list[WebHit]) -> str:
    if not hits:
        return "Web par is sawaal se juda kuch nahi mila."
    return "\n\n".join(
        f"[Web {i}: {h.title}, {h.url}]\n{h.text}" for i, h in enumerate(hits, start=1)
    )
