"""API ke request aur response ka shape (Pydantic models)."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class ThreadCreated(BaseModel):
    thread_id: str


class RunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    client: Literal["web", "android", "telegram", "api", "job"] = "web"


class ResumeRequest(BaseModel):
    """Phase 5B: /mail ya /event ka Approve ya Reject."""

    action_id: str = Field(pattern=r"^[a-v0-9]{20}$")
    decision: Literal["approve", "reject"]
    client: Literal["web", "android", "api"] = "web"


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str


class ThreadMessages(BaseModel):
    thread_id: str
    messages: list[ChatMessage]


class ThreadSummary(BaseModel):
    """Phase 6A: sidebar ki ek line. Title pehle message se banta hai."""

    thread_id: str
    title: str
    client: str  # pehla message kahan se aaya: web, android, telegram, api, job
    created_at: datetime
    updated_at: datetime


class ThreadList(BaseModel):
    threads: list[ThreadSummary]  # naya (updated_at) pehle


class GoogleLoginRequest(BaseModel):
    id_token: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in_minutes: int


# --- Phase 2: PDFs ---


class DocumentOut(BaseModel):
    id: str
    filename: str
    status: Literal["processing", "ready", "failed", "no_text"]
    error: str | None = None
    page_count: int | None = None
    chunk_count: int = 0
    size_bytes: int
    source: Literal["upload", "drive"] = "upload"
    drive_link: str | None = None  # Drive wali PDF kholne ka link


class UploadResponse(BaseModel):
    document: DocumentOut
    duplicate: bool = False  # True = ye file pehle se thi, dobara process nahi hui


class DocumentList(BaseModel):
    documents: list[DocumentOut]


class SearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    k: int = Field(default=5, ge=1, le=20)


class SearchHitOut(BaseModel):
    document_id: str
    filename: str
    page: int
    text: str
    score: float


class SearchResponse(BaseModel):
    hits: list[SearchHitOut]


class DocsStatus(BaseModel):
    enabled: bool
    reason: str | None = None


class DriveStatus(BaseModel):
    enabled: bool  # DRIVE_FOLDER_ID set hai aur PDF feature on hai
    ok: bool = False  # folder sach mein padha ja raha hai
    reason: str | None = None
    service_account: str | None = None  # folder isi email ke saath share karo
    folder_name: str | None = None
    pdfs_in_folder: int | None = None


class DriveSyncItemOut(BaseModel):
    name: str
    action: str
    note: str | None = None


class DriveSyncResponse(BaseModel):
    folder_name: str
    total_in_folder: int
    added: int
    updated: int
    renamed: int
    unchanged: int
    removed: int
    failed: int
    skipped: int
    remaining: int
    items: list[DriveSyncItemOut]


# --- Phase 2: eval (20 sawaal) ---


class EvalQuestionOut(BaseModel):
    id: int
    kind: str
    question: str


class EvalList(BaseModel):
    total: int
    docs_enabled: bool
    web_enabled: bool
    questions: list[EvalQuestionOut]


class EvalRunRequest(BaseModel):
    start: int = Field(default=0, ge=0)
    count: int = Field(default=4, ge=1, le=5)


class EvalResultOut(BaseModel):
    id: int
    kind: str
    question: str
    route: str
    expected_route: str
    passed: bool
    problems: list[str]
    answer: str
    sources: list[dict]


class EvalRunResponse(BaseModel):
    total: int
    start: int
    sample_pdf_status: str | None = None  # ready = eval-sample.pdf taiyaar
    docs_enabled: bool
    web_enabled: bool
    results: list[EvalResultOut]


# --- Phase 3: Google connect (Gmail + Calendar, read-only) ---


class GoogleStatus(BaseModel):
    enabled: bool  # client id + secret Cloud Run mein hain?
    connected: bool  # GOOGLE_REFRESH_TOKEN bhi hai?
    reason: str | None = None
    redirect_uri: str  # Google Cloud ke OAuth client mein yahi daalna hai


class GoogleConnectStart(BaseModel):
    auth_url: str


class GoogleCheck(BaseModel):
    ok: bool
    email: str | None = None
    reason: str | None = None
    # Phase 5: None = GOOGLE_WRITE_ENABLED off. True/False = token mein dono
    # write permissions (gmail.compose, calendar.events) hain ya nahi.
    write_ok: bool | None = None


# --- Phase 3: morning brief ---


class BriefOut(BaseModel):
    day: str  # YYYY-MM-DD (India ke time se)
    text: str
    created_at: str
    mail_count: int
    event_count: int
    email_mode: str
    used_llm: bool  # False = Gemini ke bina seedhi list


class BriefRunOut(BaseModel):
    brief: BriefOut
    cached: bool  # True = aaj ka purana brief, Gemini call nahi hua
    # Scheduler wali call par: brief Telegram par gaya? None = bhejna tha hi nahi.
    telegram_sent: bool | None = None


class BriefToday(BaseModel):
    enabled: bool
    reason: str | None = None
    email_mode: str | None = None
    scheduler_ready: bool = False  # BRIEF_SCHEDULER_SA set hai?
    brief: BriefOut | None = None


# --- Telegram bot ---


class TelegramStatus(BaseModel):
    enabled: bool  # TELEGRAM_BOT_TOKEN hai?
    owner_set: bool = False  # TELEGRAM_OWNER_ID hai?
    reason: str | None = None
    webhook_url: str  # Telegram ko yahi URL diya jaata hai
    webhook_ok: bool = False  # Telegram ke paas yahi URL juda hai?
    bot_username: str | None = None
    pending_updates: int | None = None
    last_error: str | None = None  # Telegram ka pichhla webhook error, agar koi
    send_brief: bool = False  # subah ka brief Telegram par jaayega?


class TelegramConnectOut(BaseModel):
    ok: bool
    bot_username: str | None = None
    webhook_url: str
    test_message_sent: bool
    note: str | None = None
