"""Gemini ka Markdown jawab Telegram ke HTML mein badalna, aur lambe jawab ke tukde.

Telegram ek message mein max 4096 akshar leta hai. Gemini jawab mein **bold**
likhta hai, jo Telegram mein seedha `**` dikhta. Isliye:
- pehle text ko tukdon mein todo (har tukda MAX_CHUNK se chhota, line par toota)
- phir har tukde ko HTML banao: <, >, & escape; **x** -> <b>x</b>;
  `x` -> <code>x</code>; ```...``` -> <pre>...</pre>; "### Heading" -> bold;
  "* item" / "- item" -> "• item".
HTML Telegram ko samajh na aaye to bhejne wala code saada text bhejta hai
(dekho app/telegram/api.py).
"""

from __future__ import annotations

import html
import re

# 4096 se kam rakha, taaki HTML tags ke baad bhi seema paar na ho.
MAX_CHUNK = 3500

_CODE_BLOCK = re.compile(r"```[^\n`]*\n?(.*?)```", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+?)\*\*")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.M)
_BULLET = re.compile(r"^(\s*)[*-]\s+", re.M)


def to_html(text: str) -> str:
    """Markdown (thoda sa) -> Telegram HTML. Baaki sab escape hota hai."""
    blocks: list[str] = []

    def keep_block(m: re.Match) -> str:
        blocks.append(m.group(1).strip("\n"))
        return f"\x00{len(blocks) - 1}\x00"

    text = _CODE_BLOCK.sub(keep_block, text or "")
    out = html.escape(text, quote=False)
    out = _INLINE_CODE.sub(lambda m: f"<code>{m.group(1)}</code>", out)
    out = _HEADING.sub(lambda m: f"<b>{m.group(1).strip()}</b>", out)
    out = _BULLET.sub(lambda m: f"{m.group(1)}• ", out)
    out = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", out)
    for i, block in enumerate(blocks):
        out = out.replace(f"\x00{i}\x00", f"<pre>{html.escape(block, quote=False)}</pre>")
    return out


def split_text(text: str, limit: int = MAX_CHUNK) -> list[str]:
    """Lamba text tukdon mein. Pehle khaali line par todo, phir line par, phir zabardasti."""
    text = (text or "").strip()
    if not text:
        return []
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n\n", 0, limit)
        if cut <= 0:
            cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = text.rfind(" ", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


def sources_text(sources: list[dict]) -> str:
    """Jawab ke neeche 'Sources' ki list (PDF page ya link)."""
    lines = []
    for src in sources or []:
        if src.get("url"):
            title = src.get("title") or src["url"]
            lines.append(f"- {title}: {src['url']}")
        elif src.get("filename"):
            page = src.get("page")
            lines.append(f"- {src['filename']}" + (f", page {page}" if page else ""))
    if not lines:
        return ""
    return "Sources:\n" + "\n".join(lines)
