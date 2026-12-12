"""API ke request aur response ka shape (Pydantic models)."""

from typing import Literal

from pydantic import BaseModel, Field


class ThreadCreated(BaseModel):
    thread_id: str


class RunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    client: Literal["web", "android", "telegram", "api", "job"] = "web"


class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: str


class ThreadMessages(BaseModel):
    thread_id: str
    messages: list[ChatMessage]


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
