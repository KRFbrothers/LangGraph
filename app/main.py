"""FastAPI app ka entry point.

Server start hote hi (lifespan):
1. Supabase Postgres se connection pool kholo
2. 'langgraph' schema banao (agar nahi hai)
3. Checkpointer (chat history) aur Store (long-term memory) ki tables banao
4. Graph compile karo

Tests mein graph bahar se diya jaata hai, tab DB touch nahi hota.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse

from app.api import routes_auth, routes_threads
from app.config import Settings, get_settings
from app.llm.rate_limit import DailyCounter

STATIC_DIR = Path(__file__).parent / "static"
logging.basicConfig(level=logging.INFO)


def create_app(settings: Settings | None = None, graph=None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.counter = DailyCounter(limit=settings.daily_llm_call_limit)
        if graph is not None:
            app.state.graph = graph
            yield
            return

        # Asli DB + Gemini wala raasta (imports yahan, taaki tests halke rahein)
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from langgraph.store.postgres.aio import AsyncPostgresStore

        from app.db.pool import ensure_schema, make_pool
        from app.graph.main_graph import build_graph
        from app.llm.models import build_chat_model

        pool = make_pool(settings)
        await pool.open()
        try:
            await ensure_schema(pool, settings.db_schema)
            checkpointer = AsyncPostgresSaver(pool)
            store = AsyncPostgresStore(pool)
            await checkpointer.setup()
            await store.setup()
            app.state.graph = build_graph(
                build_chat_model(settings),
                app.state.counter,
                checkpointer=checkpointer,
                store=store,
                max_history_messages=settings.max_history_messages,
            )
            yield
        finally:
            await pool.close()

    app = FastAPI(title="Fareed ka personal agent", version="0.1.0", lifespan=lifespan)
    app.include_router(routes_threads.router)
    app.include_router(routes_auth.router)

    @app.get("/health")
    async def health() -> dict:
        # Render isi ko check karta hai. DB call nahi, taaki ye fast rahe.
        return {"status": "ok"}

    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


# Server aise chalta hai (factory mode, taaki import par env vars na maange):
#   uvicorn app.main:create_app --factory --host 0.0.0.0 --port 8000
