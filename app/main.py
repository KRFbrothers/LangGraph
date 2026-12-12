"""FastAPI app ka entry point.

Server start hote hi (lifespan):
1. Supabase Postgres se connection pool kholo
2. 'langgraph' schema banao (agar nahi hai)
3. Checkpointer (chat history) aur Store (long-term memory) ki tables banao
4. Phase 2: PDF feature taiyaar karo (rag tables + Storage bucket). Kuch bhi
   missing ho (jaise pgvector off ya Supabase key nahi), to sirf PDF feature
   band hota hai; chat pehle jaisa chalta hai.
5. Phase 2: web search (Tavily) taiyaar karo. TAVILY_API_KEY na ho to sirf
   web search band; chat aur PDF chalte rahenge.
6. Graph compile karo (router + research ke saath), aur ek eval graph jo
   chat history save nahi karta (20 sawaalon ke test ke liye).

Tests mein graph (aur docs) bahar se diya jaata hai, tab DB touch nahi hota.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.api import routes_auth, routes_docs, routes_evals, routes_threads
from app.config import Settings, get_settings
from app.llm.rate_limit import DailyCounter

STATIC_DIR = Path(__file__).parent / "static"
logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

DOCS_OFF_NO_CONFIG = (
    "PDF feature band hai: Cloud Run mein SUPABASE_URL aur SUPABASE_SECRET_KEY daalo."
)
WEB_OFF_NO_CONFIG = "Web search band hai: Cloud Run mein TAVILY_API_KEY daalo."


async def _setup_docs(settings: Settings, pool, http_client):
    """DocService banao. Fail ho to (None, wajah) lautao, app crash nahi."""
    from app.rag.embed import GeminiEmbedder
    from app.rag.repo import PostgresDocRepo, VectorExtensionMissing, ensure_rag_schema
    from app.rag.service import DocService
    from app.rag.storage import StorageError, SupabaseStorage

    if not settings.docs_enabled:
        return None, DOCS_OFF_NO_CONFIG
    try:
        await ensure_rag_schema(pool)
        storage = SupabaseStorage(
            settings.supabase_url,
            settings.supabase_secret_key.get_secret_value().strip(),
            settings.docs_bucket,
            http_client,
        )
        await storage.ensure_bucket()
    except VectorExtensionMissing as exc:
        log.warning("PDF feature off: %s", exc)
        return None, f"PDF feature band hai: {exc}"
    except StorageError as exc:
        log.warning("PDF feature off: %s", exc)
        return None, f"PDF feature band hai: {exc}"
    except Exception:  # noqa: BLE001 - chat ko PDF ki wajah se band nahi karna
        log.exception("PDF feature setup failed")
        return None, "PDF feature band hai: setup mein error (Cloud Run logs dekho)."

    embedder = GeminiEmbedder(
        settings.gemini_api_key.get_secret_value(),
        settings.embedding_model,
        DailyCounter(limit=settings.daily_embed_call_limit),
        batch_size=settings.embed_batch_size,
    )
    docs = DocService(
        PostgresDocRepo(pool),
        storage,
        embedder,
        max_upload_bytes=settings.max_upload_mb * 1024 * 1024,
        max_documents=settings.max_documents,
        chunk_chars=settings.chunk_chars,
        chunk_overlap_chars=settings.chunk_overlap_chars,
        top_k=settings.search_top_k,
    )
    log.info("PDF feature ready (bucket=%s)", settings.docs_bucket)
    return docs, None


def create_app(
    settings: Settings | None = None, graph=None, docs=None, eval_graph=None, web_enabled=False
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.counter = DailyCounter(limit=settings.daily_llm_call_limit)
        if graph is not None:
            app.state.graph = graph
            app.state.eval_graph = eval_graph
            app.state.docs = docs
            app.state.docs_disabled_reason = None if docs else DOCS_OFF_NO_CONFIG
            app.state.web_enabled = web_enabled
            yield
            return

        # Asli DB + Gemini wala raasta (imports yahan, taaki tests halke rahein)
        import httpx
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from langgraph.store.postgres.aio import AsyncPostgresStore

        from app.db.pool import ensure_schema, make_pool
        from app.graph.main_graph import build_graph
        from app.graph.research import Researcher
        from app.graph.tools import make_docs_tool, make_web_tool
        from app.llm.models import build_chat_model
        from app.web.search import TavilySearch

        pool = make_pool(settings)
        await pool.open()
        http_client = httpx.AsyncClient(timeout=60)
        try:
            await ensure_schema(pool, settings.db_schema)
            checkpointer = AsyncPostgresSaver(pool)
            store = AsyncPostgresStore(pool)
            await checkpointer.setup()
            await store.setup()

            app.state.docs, app.state.docs_disabled_reason = await _setup_docs(
                settings, pool, http_client
            )
            web = None
            if settings.web_enabled:
                web = TavilySearch(
                    settings.tavily_api_key.get_secret_value().strip(),
                    http_client,
                    DailyCounter(limit=settings.daily_web_search_limit),
                    max_results=settings.web_search_max_results,
                )
                log.info("Web search ready (Tavily)")
            else:
                log.info(WEB_OFF_NO_CONFIG)
            app.state.web_enabled = web is not None
            researcher = Researcher(
                app.state.docs,
                web,
                docs_off_reason=app.state.docs_disabled_reason or DOCS_OFF_NO_CONFIG,
                web_off_reason=WEB_OFF_NO_CONFIG,
            )
            tools = []
            if researcher.docs_on:
                tools.append(make_docs_tool(researcher.search_pdfs))
            if researcher.web_on:
                tools.append(make_web_tool(researcher.search_web))
            chat_model = build_chat_model(settings)
            tools_model = build_chat_model(settings, tools) if tools else None

            def _graph(checkpointer_):
                return build_graph(
                    chat_model,
                    app.state.counter,
                    checkpointer=checkpointer_,
                    store=store,
                    max_history_messages=settings.max_history_messages,
                    tools=tools,
                    tools_model=tools_model,
                    max_tool_rounds=settings.max_tool_rounds,
                    researcher=researcher,
                )

            app.state.graph = _graph(checkpointer)
            # Eval ke liye: same graph, par chat history save nahi hoti.
            app.state.eval_graph = _graph(None)
            yield
        finally:
            await http_client.aclose()
            await pool.close()

    app = FastAPI(title="Fareed ka personal agent", version="0.3.0", lifespan=lifespan)
    app.include_router(routes_threads.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_docs.router)
    app.include_router(routes_evals.router)

    @app.get("/health")
    async def health() -> dict:
        # Cloud Run isi ko check karta hai. DB call nahi, taaki ye fast rahe.
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


# Server aise chalta hai (factory mode, taaki import par env vars na maange):
#   uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000
