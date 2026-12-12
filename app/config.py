"""Saari settings yahan. Har value environment variable se aati hai.

Code mein kisi host (Render, Oracle, Cloud Run) ka naam nahi hai,
isliye wahi Docker image kahin bhi chal sakti hai.
"""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- Database (Supabase Postgres, session pooler, port 5432) ---
    database_url: SecretStr
    db_schema: str = "langgraph"  # checkpoints + store isi schema mein
    db_pool_max_size: int = 5

    # --- Gemini (sirf free tier) ---
    gemini_api_key: SecretStr
    # gemini-2.5-* Dec 2026 mein band (404). gemini-4-hydrogen owner ki key par test hua.
    # Fallback abhi wahi model hai; koi doosra verified model mile to env se badlo.
    gemini_model: str = "gemini-4-hydrogen"
    gemini_fallback_model: str = "gemini-4-hydrogen"
    llm_timeout_seconds: float = 60
    daily_llm_call_limit: int = 200  # apna andaza; AI Studio mein asli limit dekho

    # --- Owner-only auth ---
    owner_email: str  # sirf yahi Google account login kar sakta hai
    owner_api_key: SecretStr  # scripts aur Phase 1 web page ke liye
    jwt_secret: SecretStr
    jwt_ttl_minutes: int = 60 * 24
    google_client_id: str = ""  # Google Sign-In ke liye (khaali = band)

    # --- Chat ---
    max_history_messages: int = 20

    # --- Phase 3 (abhi use nahi hota) ---
    # Morning brief mein emails ka kitna hissa Gemini ko jaaye.
    # none = bilkul nahi, subject = sirf subject + sender,
    # snippet = subject + sender + pehli kuch lines.
    morning_brief_email_mode: Literal["none", "subject", "snippet"] = "none"


@lru_cache
def get_settings() -> Settings:
    return Settings()
