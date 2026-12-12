"""Text ko vector (numbers ki list) mein badalna, Gemini embeddings se.

Vector ka matlab: milte-julte matlab wale text ke numbers bhi paas-paas hote
hain. Isi se "budget kitna hai?" jaisa sawaal sahi tukda dhoondh leta hai.

Free quota bachane ke liye:
- tukde chhote batches mein jaate hain (EMBED_BATCH_SIZE)
- har API call DailyCounter se ginti hoti hai
- 429 jaisi error par thoda ruk ke 2 baar aur try
"""

from __future__ import annotations

import asyncio
import logging
from typing import Protocol

from app.llm.rate_limit import DailyCounter, DailyLimitReached

log = logging.getLogger(__name__)

EMBEDDING_DIM = 768  # rag.chunks.embedding vector(768) se match hona chahiye


class EmbedError(Exception):
    """Embedding nahi bani (quota khatam ya API error)."""


class Embedder(Protocol):
    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...


class GeminiEmbedder:
    def __init__(
        self,
        api_key: str,
        model: str,
        counter: DailyCounter,
        *,
        batch_size: int = 20,
        retries: int = 2,
        retry_wait_seconds: float = 5.0,
    ) -> None:
        from langchain_google_genai import GoogleGenerativeAIEmbeddings

        self._client = GoogleGenerativeAIEmbeddings(
            model=model, google_api_key=api_key, output_dimensionality=EMBEDDING_DIM
        )
        self._counter = counter
        self._batch_size = max(1, batch_size)
        self._retries = retries
        self._wait = retry_wait_seconds

    async def _call(self, fn, *args, **kwargs):
        for attempt in range(self._retries + 1):
            try:
                await self._counter.take()
            except DailyLimitReached as exc:
                raise EmbedError("Aaj ki embedding limit poori ho gayi. Kal try karo.") from exc
            try:
                return await fn(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - Google SDK ki errors alag-alag hain
                if attempt >= self._retries:
                    raise EmbedError(f"Gemini embedding fail: {type(exc).__name__}") from exc
                log.warning("embedding fail (try %s), %ss baad phir", attempt + 1, self._wait)
                await asyncio.sleep(self._wait * (attempt + 1))
        raise EmbedError("unreachable")

    async def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self._batch_size):
            batch = texts[i : i + self._batch_size]
            vectors = await self._call(
                self._client.aembed_documents,
                batch,
                batch_size=len(batch),
                task_type="RETRIEVAL_DOCUMENT",
            )
            out.extend(_check(v) for v in vectors)
        return out

    async def embed_query(self, text: str) -> list[float]:
        vector = await self._call(self._client.aembed_query, text, task_type="RETRIEVAL_QUERY")
        return _check(vector)


def _check(vector: list[float]) -> list[float]:
    if len(vector) != EMBEDDING_DIM:
        raise EmbedError(
            f"Embedding ka size {len(vector)} aaya, {EMBEDDING_DIM} chahiye. "
            "EMBEDDING_MODEL check karo."
        )
    return [float(x) for x in vector]
