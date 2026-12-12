"""Graph ke tools. Phase 2: owner ki PDFs mein search."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from langchain_core.tools import BaseTool, StructuredTool

DOCS_TOOL_NAME = "search_my_pdfs"


def make_docs_tool(search_as_text: Callable[[str], Awaitable[str]]) -> BaseTool:
    async def search_my_pdfs(query: str) -> str:
        """Owner ki upload ki hui PDFs mein search karo.

        Jab bhi sawaal owner ki apni files, reports, PDFs ya documents ke baare
        mein ho, ye tool chalao. query: chhota search sawaal, jaise
        "report mein total budget".
        """
        return await search_as_text(query)

    return StructuredTool.from_function(
        coroutine=search_my_pdfs, name=DOCS_TOOL_NAME, description=search_my_pdfs.__doc__
    )
