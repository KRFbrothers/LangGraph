"""20 sawaalon ka eval: router aur jawab dono check karta hai.

Har sawaal par 3 check:
1. route: router ne sahi jagah bheja? (pdf / web / both / chat / auto)
2. search: sahi PDF page ya koi web link mila? (state ke "sources" se)
3. jawab: zaroori shabd hain? (jaise "12 lakh", "page 1", "docs mein nahi mila")

Jawab wala check Gemini ke asli jawab par hai, isliye ye sirf live server
par matlab rakhta hai (tests mein fake model hai). Har sawaal 1-2 Gemini
calls aur web wale sawaal 1 Tavily credit lete hain.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage

from app.evals.sample import SAMPLE_FILENAME, sample_pdf_bytes
from app.graph.state import Context

log = logging.getLogger(__name__)
QUESTIONS_FILE = Path(__file__).parent / "questions.json"
TOP_PDF_HITS = 2  # sahi page pehle 2 results mein aana chahiye


@lru_cache
def load_questions() -> list[dict[str, Any]]:
    data = json.loads(QUESTIONS_FILE.read_text(encoding="utf-8"))
    return list(data["questions"])


def _norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(
        p if isinstance(p, str) else str(p.get("text", ""))
        for p in content or []
        if isinstance(p, str) or (isinstance(p, dict) and p.get("type") == "text")
    )


@dataclass
class EvalResult:
    id: int
    kind: str
    question: str
    route: str = ""
    expected_route: str = ""
    passed: bool = False
    problems: list[str] = field(default_factory=list)
    answer: str = ""
    sources: list[dict] = field(default_factory=list)


def check(q: dict[str, Any], route: str, sources: list[dict], answer: str) -> list[str]:
    """Problems ki list. Khaali = pass."""
    problems: list[str] = []
    if route != q["route"]:
        problems.append(f"route '{route}' gaya, '{q['route']}' chahiye tha")
    page = q.get("pdf_page")
    top_pdf = [s for s in sources if s.get("kind") == "pdf"][:TOP_PDF_HITS]
    if page is not None and not any(
        s.get("filename") == SAMPLE_FILENAME and s.get("page") == page for s in top_pdf
    ):
        problems.append(
            f"PDF search ke top {TOP_PDF_HITS} results mein {SAMPLE_FILENAME} ka page {page} nahi aaya"
        )
    if q.get("web_source") and not any(s.get("kind") == "web" for s in sources):
        problems.append("web search se koi link nahi mila")
    a = _norm(answer)
    if not a:
        problems.append("jawab khaali hai")
    for want in q.get("expect_all", []):
        if _norm(want) not in a:
            problems.append(f"jawab mein '{want}' nahi hai")
    anys = q.get("expect_any", [])
    if anys and not any(_norm(w) in a for w in anys):
        problems.append("jawab mein inmein se kuch nahi: " + ", ".join(f"'{w}'" for w in anys))
    for bad in q.get("expect_none", []):
        if _norm(bad) in a:
            problems.append(f"jawab mein '{bad}' nahi hona chahiye tha")
    return problems


async def ensure_sample_pdf(docs) -> str:
    """eval-sample.pdf ek baar upload karo (same file dobara process nahi hoti)."""
    result = await docs.upload(SAMPLE_FILENAME, sample_pdf_bytes())
    return result.document.status


async def run_one(graph, q: dict[str, Any], *, recursion_limit: int | None = None) -> EvalResult:
    res = EvalResult(id=q["id"], kind=q["kind"], question=q["question"], expected_route=q["route"])
    config: dict[str, Any] = {"configurable": {"thread_id": f"eval-{q['id']}"}}
    if recursion_limit is not None:
        # Chat jaisi hi rok: graph loop mein phase to yahin ruk jaaye.
        config["recursion_limit"] = recursion_limit
    try:
        out = await graph.ainvoke(
            {"messages": [HumanMessage(content=q["question"])], "client": "api"},
            config,
            context=Context(),
        )
    except Exception as exc:  # noqa: BLE001 - ek sawaal fail ho to baaki chalein
        log.exception("eval question %s failed", q["id"])
        res.problems = [f"run fail hua: {type(exc).__name__}"]
        return res
    msgs = out.get("messages", [])
    last = msgs[-1] if msgs else None
    res.answer = _text(last.content) if isinstance(last, AIMessage) else ""
    res.route = str(out.get("route", ""))
    res.sources = list(out.get("sources") or [])
    res.problems = check(q, res.route, res.sources, res.answer)
    res.passed = not res.problems
    return res


async def run_batch(
    graph, questions: list[dict[str, Any]], *, recursion_limit: int | None = None
) -> list[dict[str, Any]]:
    """Ek-ek karke chalao (ek saath nahi), taaki Gemini ki per-minute limit na tute."""
    return [asdict(await run_one(graph, q, recursion_limit=recursion_limit)) for q in questions]
