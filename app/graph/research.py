"""Research: router ke chune route par PDF aur/ya web search chalana.

Har search do cheezein lautata hai:
- text: model ko padhne layak results (source ke saath)
- sources: chhoti list (kaunsi PDF ka kaunsa page, kaunsa link), jo state
  mein jaati hai. Eval isi se check karta hai ki sahi page mila ya nahi.

Dono searches (both route) ek saath chalte hain, taaki jawab jaldi aaye.
Koi search fail ho to graph nahi tootta: model ko saaf wajah milti hai.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.rag.embed import EmbedError
from app.web.search import WebSearcher, WebSearchError, is_news_query, web_hits_as_text

log = logging.getLogger(__name__)

Result = tuple[str, list[dict[str, Any]]]


class Researcher:
    def __init__(
        self,
        docs=None,  # DocService ya None (PDF feature band)
        web: WebSearcher | None = None,
        *,
        docs_off_reason: str = "PDF feature band hai.",
        web_off_reason: str = "Web search band hai: Cloud Run mein TAVILY_API_KEY nahi hai.",
    ) -> None:
        self.docs = docs
        self.web = web
        self.docs_off_reason = docs_off_reason
        self.web_off_reason = web_off_reason

    @property
    def docs_on(self) -> bool:
        return self.docs is not None

    @property
    def web_on(self) -> bool:
        return self.web is not None

    async def search_pdfs(self, query: str) -> Result:
        if self.docs is None:
            return f"PDF search nahi hua: {self.docs_off_reason}", []
        try:
            hits = await self.docs.search(query)
        except EmbedError as exc:
            return f"PDF search abhi nahi ho paya: {exc}", []
        except Exception:  # noqa: BLE001 - DB ki dikkat se chat band nahi karni
            log.exception("pdf search failed")
            return "PDF search mein error aaya (logs dekho).", []
        if not hits:
            return "Tumhari PDFs mein is sawaal se juda kuch nahi mila.", []
        text = "\n\n".join(
            f"[PDF {i}: {h.filename}, page {h.page}, match {h.score:.2f}]\n{h.text}"
            for i, h in enumerate(hits, start=1)
        )
        sources = [
            {"kind": "pdf", "filename": h.filename, "page": h.page, "score": round(h.score, 3)}
            for h in hits
        ]
        return text, sources

    async def search_web(self, query: str) -> Result:
        if self.web is None:
            return f"Web search nahi hua: {self.web_off_reason}", []
        try:
            hits = await self.web.search(query, news=is_news_query(query))
        except WebSearchError as exc:
            return f"Web search nahi hua: {exc}", []
        except Exception:  # noqa: BLE001
            log.exception("web search failed")
            return "Web search mein error aaya (logs dekho).", []
        sources = [{"kind": "web", "title": h.title, "url": h.url} for h in hits]
        return web_hits_as_text(hits), sources

    async def run(self, route: str, query: str) -> Result:
        jobs = []
        labels = []
        if route in ("pdf", "both"):
            jobs.append(self.search_pdfs(query))
            labels.append("PDF search ke results")
        if route in ("web", "both"):
            jobs.append(self.search_web(query))
            labels.append("Web search ke results")
        if not jobs:
            return "", []
        results = await asyncio.gather(*jobs)
        text = "\n\n".join(f"=== {label} ===\n{t}" for label, (t, _) in zip(labels, results))
        sources = [s for _, srcs in results for s in srcs]
        return text, sources
