"""FastAPI app ka entry point.

Server start hote hi (lifespan):
1. Supabase Postgres se connection pool kholo
2. 'langgraph' schema banao (agar nahi hai), aur rozana ginti ki table
   (daily_usage). Ginti ab DB mein hai, to restart par 0 nahi hoti. Table na
   ban paaye to memory wale counters chalte hain; chat band nahi hota.
3. Checkpointer (chat history) aur Store (long-term memory) ki tables banao
4. Phase 2: PDF feature taiyaar karo (rag tables + Storage bucket). Kuch bhi
   missing ho (jaise pgvector off ya Supabase key nahi), to sirf PDF feature
   band hota hai; chat pehle jaisa chalta hai.
5. Phase 2: web search (Tavily) taiyaar karo. TAVILY_API_KEY na ho to sirf
   web search band; chat aur PDF chalte rahenge.
6. Google Drive folder sync taiyaar karo (DRIVE_FOLDER_ID ho to). Yahan
   network call nahi hota; folder ki jaanch /v1/docs/drive/status par hoti hai.
7. Phase 3: Google connect (Gmail + Calendar, sirf padhna) taiyaar karo.
   GOOGLE_OAUTH_CLIENT_ID/SECRET na hon to sirf ye band; baaki sab chalta hai.
   Yahan network call nahi hota.
8. Phase 3: morning brief taiyaar karo (Google connect + refresh token ho to).
   morning_briefs table banao; na bane to briefs memory mein (restart par
   gayab), par brief phir bhi banta hai. BRIEF_SCHEDULER_SA ho to Cloud
   Scheduler ka token maana jaata hai.
9. Phase 3 (PR C): tasks aur notes ki tables banao. Na banein to chat mein
   /task wagairah bas wajah batate hain; baaki sab chalta hai.
10. Phase 5B: /mail aur /event (GOOGLE_WRITE_ENABLED=true ho tabhi). write_actions
   table banao, Gmail/Calendar writers aur approvals service do. Kuch bhi missing ho
   (flag off, Google connect nahi, table nahi bani) to sirf write band; /mail par
   bas wajah aati hai, baaki sab chalta hai.
11. Graph compile karo (router + research ke saath), aur ek eval graph jo
   chat history save nahi karta (20 sawaalon ke test ke liye). Eval graph mein write band.
12. Telegram bot (TELEGRAM_BOT_TOKEN ho to). Yahan network call nahi hota;
   webhook test page ke "Telegram jodo" button se judta hai.
13. Phase 6A: threads table (Web/Android sidebar ki list). Na bane to memory wali
   list (restart par gayab); chat phir bhi chalta hai.

Phase 6A: CORS_ALLOWED_ORIGINS mein origins hon tabhi CORSMiddleware lagta hai
(sirf wahi origins, "*" kabhi nahi, cookies nahi). Khaali = aaj jaisa, CORS band.

Tests mein graph (aur docs) bahar se diya jaata hai, tab DB touch nahi hota.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.api import (
    routes_auth,
    routes_brief,
    routes_docs,
    routes_evals,
    routes_google,
    routes_telegram,
    routes_threads,
)
from app.config import Settings, get_settings
from app.llm.rate_limit import DailyCounter, InMemoryDailyCounter
from app.threads.store import InMemoryThreadStore

STATIC_DIR = Path(__file__).parent / "static"
logging.basicConfig(level=logging.INFO)
# httpx har request ka poora URL INFO par log karta hai. Telegram ka bot token
# URL ke andar hota hai, isliye httpx ke sirf warnings/errors log honge.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

DOCS_OFF_NO_CONFIG = (
    "PDF feature band hai: Cloud Run mein SUPABASE_URL aur SUPABASE_SECRET_KEY daalo."
)
WEB_OFF_NO_CONFIG = "Web search band hai: Cloud Run mein TAVILY_API_KEY daalo."
DRIVE_OFF_NO_CONFIG = (
    "Drive sync band hai: Cloud Run mein DRIVE_FOLDER_ID (Drive folder ka link) daalo."
)
GOOGLE_OFF_NO_CONFIG = (
    "Google connect band hai: Cloud Run mein GOOGLE_OAUTH_CLIENT_ID aur "
    "GOOGLE_OAUTH_CLIENT_SECRET daalo."
)

WRITE_OFF_FLAG = "Write band hai (GOOGLE_WRITE_ENABLED=false). Kuch nahi bana."
WRITE_OFF_NO_GOOGLE = (
    "Write band hai: pehle Google connect chalu karo (GOOGLE_OAUTH_CLIENT_ID/SECRET aur "
    "GOOGLE_REFRESH_TOKEN). Kuch nahi bana."
)
WRITE_OFF_NO_TABLE = (
    "Write band hai: database mein write_actions table nahi ban paayi (Cloud Run logs dekho). "
    "Kuch nahi bana."
)
WRITE_OFF_EVAL = "Eval mein /mail aur /event band hain. Kuch nahi bana."

TASKS_OFF_NO_TABLE = (
    "Tasks abhi band hain: database mein tasks table nahi ban paayi (Cloud Run logs dekho)."
)

BRIEF_OFF_NO_GOOGLE = (
    "Morning brief band hai: pehle Google connect chalu karo "
    "(Cloud Run mein GOOGLE_OAUTH_CLIENT_ID aur GOOGLE_OAUTH_CLIENT_SECRET)."
)
BRIEF_OFF_NO_TOKEN = (
    "Morning brief band hai: Cloud Run mein GOOGLE_REFRESH_TOKEN daalo "
    "(test page > Google connect karo)."
)


async def _setup_counters(settings: Settings, pool) -> dict[str, DailyCounter]:
    """llm / embed / web ke rozana counters. DB table na bane to memory wale."""
    from app.db.daily_usage import PostgresDailyCounter, ensure_daily_usage_table

    limits = {
        "llm": settings.daily_llm_call_limit,
        "embed": settings.daily_embed_call_limit,
        "web": settings.daily_web_search_limit,
    }
    try:
        await ensure_daily_usage_table(pool, settings.db_schema)
    except Exception:  # noqa: BLE001 - ginti ki table ki wajah se app band nahi karna
        log.exception("daily_usage table nahi bani; memory counters use honge")
        return {kind: InMemoryDailyCounter(limit=limit) for kind, limit in limits.items()}
    log.info("Daily counters DB mein (daily_usage)")
    return {
        kind: PostgresDailyCounter(pool, kind, limit, schema=settings.db_schema)
        for kind, limit in limits.items()
    }


def _setup_drive(settings: Settings, docs, http_client):
    """DriveSync banao. (sync ya None, band hone ki wajah)."""
    from app.drive.client import GoogleDrive, parse_folder_id
    from app.drive.sync import DriveSync

    if docs is None:
        return None, "Drive sync band hai, kyunki PDF feature band hai."
    if not settings.drive_configured:
        return None, DRIVE_OFF_NO_CONFIG
    try:
        folder_id = parse_folder_id(settings.drive_folder_id)
    except ValueError as exc:
        return None, f"Drive sync band hai: {exc}"
    log.info("Drive sync ready (folder=%s)", folder_id)
    sync = DriveSync(
        GoogleDrive(http_client), docs, folder_id,
        max_files_per_run=settings.drive_sync_max_files,
    )
    return sync, None


def _setup_google(settings: Settings, http_client):
    """GoogleOAuth banao. (google ya None, band hone ki wajah)."""
    from app.google.oauth import GoogleOAuth

    if not settings.google_oauth_configured:
        return None, GOOGLE_OFF_NO_CONFIG
    google = GoogleOAuth(
        http_client,
        settings.google_oauth_client_id,
        settings.google_oauth_client_secret.get_secret_value(),
        settings.google_refresh_token.get_secret_value(),
        write_enabled=settings.google_write_enabled,
    )
    log.info("Google connect ready (refresh token %s)", "hai" if google.connected else "abhi nahi")
    return google, None


async def _setup_tasks(settings: Settings, pool):
    """Tasks/notes store. (store ya None, band hone ki wajah)."""
    from app.tasks.store import PostgresTaskStore, ensure_tasks_tables

    try:
        await ensure_tasks_tables(pool, settings.db_schema)
    except Exception:  # noqa: BLE001 - tasks ki wajah se chat band nahi karna
        log.exception("tasks/notes tables nahi bani; tasks band")
        return None, TASKS_OFF_NO_TABLE
    log.info("Tasks + notes ready")
    return PostgresTaskStore(pool, settings.db_schema), None


async def _setup_brief(settings: Settings, pool, http_client, google, model, counter, tasks=None):
    """MorningBrief banao. (brief ya None, band hone ki wajah)."""
    from app.brief.clock import brief_tz
    from app.brief.service import MorningBrief
    from app.brief.store import InMemoryBriefStore, PostgresBriefStore, ensure_briefs_table
    from app.google.calendar import CalendarReader
    from app.google.gmail import GmailReader

    if google is None:
        return None, BRIEF_OFF_NO_GOOGLE
    if not google.connected:
        return None, BRIEF_OFF_NO_TOKEN
    try:
        await ensure_briefs_table(pool, settings.db_schema)
        store = PostgresBriefStore(pool, settings.db_schema)
    except Exception:  # noqa: BLE001 - table ki wajah se brief band nahi karna
        log.exception("morning_briefs table nahi bani; briefs sirf memory mein rahenge")
        store = InMemoryBriefStore()
    brief = MorningBrief(
        GmailReader(http_client, google),
        CalendarReader(http_client, google),
        model,
        counter,
        store,
        brief_tz(settings.brief_timezone),
        email_mode=settings.morning_brief_email_mode,
        max_mails=settings.morning_brief_max_mails,
        tasks=tasks,
        followup_days=settings.morning_brief_followup_days,
        max_followups=settings.morning_brief_max_followups,
    )
    log.info("Morning brief ready (email mode=%s)", settings.morning_brief_email_mode)
    return brief, None


async def _setup_write(settings: Settings, pool, http_client, google, model, counter):
    """Phase 5B: (approvals service, write_flow, band hone ki wajah). Band = (None, None, wajah)."""
    from app.approvals.service import ApprovalService
    from app.approvals.store import PostgresApprovalStore, ensure_write_actions_table
    from app.google.calendar_write import CalendarWriter
    from app.google.gmail_write import GmailWriter
    from app.graph.write_flow import WriteFlow

    if not settings.google_write_enabled:
        return None, None, WRITE_OFF_FLAG
    if google is None or not google.connected:
        return None, None, WRITE_OFF_NO_GOOGLE
    try:
        await ensure_write_actions_table(pool, settings.db_schema)
    except Exception:  # noqa: BLE001 - write ki wajah se chat band nahi karna
        log.exception("write_actions table nahi bani; write band")
        return None, None, WRITE_OFF_NO_TABLE
    store = PostgresApprovalStore(pool, settings.db_schema)
    flow = WriteFlow(
        store=store,
        gmail=GmailWriter(http_client, google),
        calendar=CalendarWriter(http_client, google),
        google=google,
        model=model,
        counter=counter,
        ttl_minutes=settings.write_approval_ttl_minutes,
        llm_timeout_seconds=settings.write_llm_timeout_seconds,
    )
    log.info("Write ready (/mail draft, /event, approval %d min)", settings.write_approval_ttl_minutes)
    return ApprovalService(store), flow, None


def _setup_telegram(settings: Settings, http_client):
    """TelegramBot banao, ya None (token nahi)."""
    from app.telegram.api import TelegramAPI, webhook_secret
    from app.telegram.bot import TelegramBot, owner_id_of

    if not settings.telegram_enabled:
        log.info("Telegram band (TELEGRAM_BOT_TOKEN nahi)")
        return None
    token = settings.telegram_bot_token.get_secret_value().strip()
    owner = owner_id_of(settings.telegram_owner_id)
    if settings.telegram_owner_id.strip() and owner is None:
        log.warning("TELEGRAM_OWNER_ID number nahi hai; bot setup mode mein (sirf ID batata hai)")
    bot = TelegramBot(
        TelegramAPI(token, http_client),
        owner,
        webhook_secret(token),
        recursion_limit=settings.graph_recursion_limit,
        send_brief=settings.telegram_send_brief,
    )
    log.info("Telegram ready (owner %s)", "set" if owner is not None else "abhi nahi")
    return bot


async def _setup_threads(settings: Settings, pool):
    """Phase 6A: thread list store. Table na bane to memory wali (chat band nahi hota)."""
    from app.threads.store import PostgresThreadStore, ensure_threads_table

    try:
        await ensure_threads_table(pool, settings.db_schema)
    except Exception:  # noqa: BLE001 - list ki wajah se chat band nahi karna
        log.exception("threads table nahi bani; thread list sirf memory mein rahegi")
        return InMemoryThreadStore()
    log.info("Thread list ready (threads table)")
    return PostgresThreadStore(pool, settings.db_schema)


def _setup_scheduler_auth(settings: Settings):
    from app.brief.scheduler_auth import SchedulerAuth

    sa = settings.brief_scheduler_sa.strip()
    return SchedulerAuth(sa) if sa else None


async def _setup_docs(settings: Settings, pool, http_client, embed_counter: DailyCounter):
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
        embed_counter,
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
    settings: Settings | None = None,
    graph=None,
    docs=None,
    eval_graph=None,
    web_enabled=False,
    drive_sync=None,
    google=None,
    brief=None,
    scheduler_auth=None,
    tasks=None,
    telegram=None,
    approvals=None,
    thread_store=None,
) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings
        app.state.counter = InMemoryDailyCounter(limit=settings.daily_llm_call_limit)
        if graph is not None:
            app.state.graph = graph
            app.state.eval_graph = eval_graph
            app.state.docs = docs
            app.state.docs_disabled_reason = None if docs else DOCS_OFF_NO_CONFIG
            app.state.web_enabled = web_enabled
            app.state.drive_sync = drive_sync
            app.state.drive_disabled_reason = None if drive_sync else DRIVE_OFF_NO_CONFIG
            app.state.google = google
            app.state.google_disabled_reason = None if google else GOOGLE_OFF_NO_CONFIG
            app.state.brief = brief
            app.state.brief_disabled_reason = None if brief else BRIEF_OFF_NO_GOOGLE
            app.state.scheduler_auth = scheduler_auth
            app.state.tasks = tasks
            app.state.telegram = telegram
            app.state.approvals = approvals
            app.state.thread_store = thread_store or InMemoryThreadStore()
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
        from app.tasks.commands import TaskCommands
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
            counters = await _setup_counters(settings, pool)
            app.state.counter = counters["llm"]

            app.state.docs, app.state.docs_disabled_reason = await _setup_docs(
                settings, pool, http_client, counters["embed"]
            )
            app.state.drive_sync, app.state.drive_disabled_reason = _setup_drive(
                settings, app.state.docs, http_client
            )
            app.state.google, app.state.google_disabled_reason = _setup_google(
                settings, http_client
            )
            web = None
            if settings.web_enabled:
                web = TavilySearch(
                    settings.tavily_api_key.get_secret_value().strip(),
                    http_client,
                    counters["web"],
                    max_results=settings.web_search_max_results,
                    timeout_seconds=settings.web_search_timeout_seconds,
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
            app.state.tasks, tasks_off = await _setup_tasks(settings, pool)
            task_commands = TaskCommands(app.state.tasks, tasks_off)
            app.state.brief, app.state.brief_disabled_reason = await _setup_brief(
                settings, pool, http_client, app.state.google, chat_model, app.state.counter,
                tasks=app.state.tasks,
            )
            app.state.scheduler_auth = _setup_scheduler_auth(settings)
            app.state.telegram = _setup_telegram(settings, http_client)
            app.state.thread_store = await _setup_threads(settings, pool)
            tools_model = build_chat_model(settings, tools) if tools else None
            app.state.approvals, write_flow, write_off = await _setup_write(
                settings, pool, http_client, app.state.google, chat_model, app.state.counter
            )

            def _graph(checkpointer_, write_flow_=None, write_off_=WRITE_OFF_EVAL):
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
                    task_commands=task_commands,
                    brief_on=app.state.brief is not None,
                    write_flow=write_flow_,
                    write_off_reason=write_off_,
                )

            app.state.graph = _graph(checkpointer, write_flow, write_off or WRITE_OFF_FLAG)
            # Eval ke liye: same graph, par chat history save nahi hoti, aur write band.
            app.state.eval_graph = _graph(None)
            yield
        finally:
            await http_client.aclose()
            await pool.close()

    app = FastAPI(title="Fareed ka personal agent", version="0.8.0", lifespan=lifespan)
    if settings.cors_origins:
        # Phase 6A: alag Web UI (jaise Vercel) browser se call kar sake.
        # Sirf listed origins; auth Bearer JWT / X-API-Key header se hota hai, cookies
        # nahi, isliye allow_credentials=False.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-API-Key"],
            allow_credentials=False,
        )
        log.info("CORS on: %s", ", ".join(settings.cors_origins))
    app.include_router(routes_threads.router)
    app.include_router(routes_auth.router)
    app.include_router(routes_docs.router)
    app.include_router(routes_evals.router)
    app.include_router(routes_google.router)
    app.include_router(routes_brief.router)
    app.include_router(routes_telegram.router)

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
