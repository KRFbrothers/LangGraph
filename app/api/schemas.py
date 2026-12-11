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
