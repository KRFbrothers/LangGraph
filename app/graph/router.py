"""Router: har sawaal dekh kar decide karta hai ki jawab kahan dhoondhna hai.

Routes:
- pdf  : sirf tumhari PDFs mein search
- web  : sirf internet (Tavily) par search
- both : dono jagah search, phir dono mila kar jawab
- chat : koi search nahi (jaise "namaste", "yaad rakho: ...")
- auto : rule se saaf nahi hua, to Gemini khud tools ke zariye chunta hai

Pehle bina LLM ke rules chalte hain (0 extra Gemini call):
1. Command: /pdf, /web, /dono (ya /both, /research)
2. Keywords: "pdf", "document", "meri report" -> pdf; "latest", "news",
   "internet", "web par" -> web; dono mile -> both
3. Chhote greetings -> chat
Kuch match na ho to "auto". Wahan jawab dene wala model hi search tools
chunta hai, isliye alag router LLM call ka kharcha nahi lagta.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Route = Literal["pdf", "web", "both", "chat", "auto"]
SEARCH_ROUTES: tuple[str, ...] = ("pdf", "web", "both")

COMMANDS: dict[str, Route] = {
    "/pdf": "pdf",
    "/docs": "pdf",
    "/web": "web",
    "/dono": "both",
    "/both": "both",
    "/research": "both",
    "/chat": "chat",
}

# Shabd poore match hone chahiye (word boundary), "pdfs" bhi chalega.
PDF_PATTERNS = [
    r"pdfs?",
    r"documents?",
    r"docs?",
    r"meri files?",
    r"files? mein",
    r"meri reports?",
    r"reports? mein",
    r"upload ki",
]
WEB_PATTERNS = [
    r"internet",
    r"online",
    r"google",
    r"web (?:par|pe|se|mein)",
    r"websites?",
    r"latest",
    r"news",
    r"khabar",
    r"taaza",
    r"current",
    r"abhi ki",
    r"price",
    r"keemat",
    r"weather",
    r"mausam",
]
BOTH_PATTERNS = [r"dono jagah", r"pdf aur web", r"web aur pdf"]
GREETINGS = {
    "hi", "hii", "hello", "hey", "namaste", "salaam", "salam", "assalamualaikum",
    "thanks", "thank you", "shukriya", "ok", "okay", "theek hai", "good morning",
    "good night", "bye",
}
MEMORY_PREFIXES = ("yaad rakho:", "remember:")
EMPTY_COMMAND_REASON = "command ke baad sawaal nahi"


def _any(patterns: list[str], text: str) -> bool:
    return any(re.search(rf"(?<!\w){p}(?!\w)", text) for p in patterns)


@dataclass
class RouteDecision:
    route: Route
    query: str  # search ke liye sawaal (command hata kar)
    reason: str  # kyun ye route chuna (logs aur eval ke liye)


def decide_route(text: str, *, docs_on: bool = True, web_on: bool = True) -> RouteDecision:
    """Sirf rules. docs_on/web_on = kaunse search abhi chal sakte hain."""
    raw = (text or "").strip()
    lower = " ".join(raw.lower().split())
    query = raw

    if lower.startswith(MEMORY_PREFIXES):
        return RouteDecision("chat", "", "memory save")

    route: Route | None = None
    reason = ""
    first, _, rest = lower.partition(" ")
    if first in COMMANDS:
        route, reason = COMMANDS[first], f"command {first}"
        query = raw.split(None, 1)[1].strip() if " " in raw else ""
        if not query and route in SEARCH_ROUTES:
            return RouteDecision("chat", "", EMPTY_COMMAND_REASON)
    else:
        pdf_hit = _any(PDF_PATTERNS, lower)
        web_hit = _any(WEB_PATTERNS, lower)
        if _any(BOTH_PATTERNS, lower) or (pdf_hit and web_hit):
            route, reason = "both", "pdf aur web dono ke shabd"
        elif pdf_hit:
            route, reason = "pdf", "pdf wale shabd"
        elif web_hit:
            route, reason = "web", "web wale shabd"
        elif lower.strip(" !.?") in GREETINGS:
            route, reason = "chat", "greeting"
        else:
            route, reason = "auto", "koi rule match nahi"

    # Jo search band hai, use route se hatao.
    if route == "both" and not (docs_on and web_on):
        route = "pdf" if docs_on else ("web" if web_on else "chat")
        reason += " (ek search band hai)"
    elif route == "pdf" and not docs_on:
        reason += " (PDF feature band hai)"  # research node user ko wajah batayega
    elif route == "web" and not web_on:
        reason += " (web search band hai)"
    if route == "auto" and not (docs_on or web_on):
        route, reason = "chat", "koi search tool on nahi"
    return RouteDecision(route, query, reason)
