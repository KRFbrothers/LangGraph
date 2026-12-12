"""Text ke tukde (chunks) banana.

Har tukda ek hi page se aata hai, taaki jawab mein page number sahi rahe.
Tukde thode overlap karte hain, taaki koi line do tukdon ke beech na kat jaaye.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.rag.extract import Page


@dataclass(frozen=True)
class Chunk:
    page: int
    index: int  # poori file mein kaunsa tukda (0, 1, 2...)
    text: str


def _clean(text: str) -> str:
    text = text.replace("\x00", " ")  # Postgres text mein NUL nahi chalta
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split(text: str, size: int, overlap: int) -> list[str]:
    if len(text) <= size:
        return [text]
    parts = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            # Shabd ke beech mat kaato: peeche ki taraf space/newline dhoondo.
            cut = max(text.rfind("\n", start, end), text.rfind(" ", start, end))
            if cut > start + size // 2:
                end = cut
        parts.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [p for p in parts if p]


def chunk_pages(pages: list[Page], size: int = 3500, overlap: int = 400) -> list[Chunk]:
    if overlap >= size:
        raise ValueError("overlap size se chhota hona chahiye")
    chunks: list[Chunk] = []
    for page in pages:
        text = _clean(page.text)
        if not text:
            continue
        for part in _split(text, size, overlap):
            chunks.append(Chunk(page=page.number, index=len(chunks), text=part))
    return chunks
