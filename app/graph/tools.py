"""Graph ke tools: PDF search (Phase 2) aur web search (Phase 2, Tavily).

Tools "auto" route mein kaam aate hain: jab router ke rules se saaf nahi hota,
to jawab dene wala model khud chunta hai ki search karna hai ya nahi.

Har tool (text, sources) lautata hai. text model padhta hai, sources state
mein jaate hain (response_format="content_and_artifact").
Search function sirf text bhi lautaye to chalega (sources khaali).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool

DOCS_TOOL_NAME = "search_my_pdfs"
WEB_TOOL_NAME = "search_web"

SearchFn = Callable[[str], Awaitable[Any]]


def _split(result: Any) -> tuple[str, list]:
    if isinstance(result, tuple) and len(result) == 2:
        return str(result[0]), list(result[1] or [])
    return str(result), []


def make_docs_tool(search: SearchFn) -> BaseTool:
    async def search_my_pdfs(query: str) -> tuple[str, list]:
        """Owner ki upload ki hui PDFs mein search karo.

        Jab bhi sawaal owner ki apni files, reports, PDFs ya documents ke baare
        mein ho, ye tool chalao. query: chhota search sawaal, jaise
        "report mein total budget".
        """
        return _split(await search(query))

    return StructuredTool.from_function(
        coroutine=search_my_pdfs,
        name=DOCS_TOOL_NAME,
        description=search_my_pdfs.__doc__,
        response_format="content_and_artifact",
    )


def make_web_tool(search: SearchFn) -> BaseTool:
    async def search_web(query: str) -> tuple[str, list]:
        """Internet par search karo (Tavily).

        Jab sawaal aaj ki, nayi ya badalti jaankari ka ho (news, version,
        price, mausam, koi public fact jo tumhe pakka pata nahi), ye tool
        chalao. query: chhota search sawaal, English mein ho to behtar.
        """
        return _split(await search(query))

    return StructuredTool.from_function(
        coroutine=search_web,
        name=WEB_TOOL_NAME,
        description=search_web.__doc__,
        response_format="content_and_artifact",
    )
