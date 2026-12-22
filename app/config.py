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
    # 20 Dec 2026: gemini-4-hydrogen baar baar 503 deta tha (Google ki stable list mein nahi).
    # Ab stable models (ai.google.dev/gemini-api/docs/models). Env se badal sakte ho.
    gemini_model: str = "gemini-3.8-flash"
    gemini_fallback_model: str = "gemini-3.5-flash-lite"
    llm_timeout_seconds: float = 60
    # Fallback model ho to main model ko sirf itne second. 20 Dec: gemini-3.8-flash
    # busy hone par 59s atka, fallback ne 0.5s mein jawab diya. Isliye jaldi chhodo.
    llm_primary_timeout_seconds: float = 20
    daily_llm_call_limit: int = 200  # apna andaza; AI Studio mein asli limit dekho

    # --- Owner-only auth ---
    owner_email: str  # sirf yahi Google account login kar sakta hai
    owner_api_key: SecretStr  # scripts aur Phase 1 web page ke liye
    jwt_secret: SecretStr
    jwt_ttl_minutes: int = 60 * 24
    google_client_id: str = ""  # Google Sign-In ke liye (khaali = band)

    # --- Phase 6A: alag Web / Android UI (CORS) ---
    # Kaunsi websites browser se is backend ko call kar sakti hain. Comma se alag,
    # jaise "http://localhost:3000,https://my-app.vercel.app". Khaali = CORS band
    # (aaj jaisa: sirf isi server ka test page aur Telegram/Android app chalte hain).
    # "*" kabhi nahi chalega (property use hata deti hai). Ye secret nahi hai.
    cors_allowed_origins: str = ""

    @property
    def cors_origins(self) -> list[str]:
        out: list[str] = []
        for raw in self.cors_allowed_origins.split(","):
            origin = raw.strip().rstrip("/")  # browser origin ke aakhir mein "/" nahi bhejta
            if origin and origin != "*" and origin not in out:
                out.append(origin)
        return out

    # --- Chat ---
    max_history_messages: int = 20
    # Ek run mein graph ke max kitne steps. Loop mein phas jaaye to yahin ruk
    # jaata hai (free quota bachta hai). Abhi sabse lamba raasta ~8 steps:
    # load_context, router, chat, tools, chat, tools, chat, save_memory.
    # MAX_TOOL_ROUNDS badhao to ise bhi badhao (har round = 2 steps).
    graph_recursion_limit: int = 12

    # --- Phase 2: PDF upload + search ---
    # Dono khaali = PDF feature band rahega, chat pehle jaisa chalega.
    # Supabase > Project Settings > API Keys: "Secret key" (sb_secret_...).
    supabase_url: str = ""  # jaise https://abcd1234.supabase.co
    supabase_secret_key: SecretStr = SecretStr("")
    docs_bucket: str = "agent-docs"  # private bucket, app khud bana leta hai
    embedding_model: str = "gemini-embedding-001"  # 768-d vectors (DB mein fixed)
    max_upload_mb: int = 20
    max_documents: int = 100
    chunk_chars: int = 3500  # lagbhag 800-1000 tokens
    chunk_overlap_chars: int = 400  # lagbhag 100 tokens
    embed_batch_size: int = 20  # ek API call mein kitne tukde
    daily_embed_call_limit: int = 1000  # apna andaza; AI Studio mein asli limit dekho
    search_top_k: int = 5
    max_tool_rounds: int = 2  # ek sawaal par PDF search max kitni baar

    @property
    def docs_enabled(self) -> bool:
        return bool(self.supabase_url.strip() and self.supabase_secret_key.get_secret_value().strip())

    # --- Google Drive folder se PDFs ---
    # Drive folder ka link ya ID. Khaali = Drive sync band (upload pehle jaisa chalega).
    # Folder ko Cloud Run ke service account email ke saath "Viewer" share karna hota hai.
    # Ye SECRET nahi hai (bina share kiye koi folder nahi padh sakta).
    drive_folder_id: str = ""
    drive_sync_max_files: int = 5  # ek sync request mein max kitni nayi/badli PDFs

    @property
    def drive_configured(self) -> bool:
        return bool(self.drive_folder_id.strip())

    # --- Phase 2: web search (Tavily) + router ---
    # Khaali = web search band, baaki sab (chat, PDF) pehle jaisa.
    # tavily.com par free account > API key (tvly-...). Ye SECRET hai.
    tavily_api_key: SecretStr = SecretStr("")
    web_search_max_results: int = 5
    # Tavily ka jawab itne second mein na aaye to chhod do. Telegram ka poora
    # jawab 90 second mein banna chahiye, aur uske baad Gemini ko bhi time chahiye.
    web_search_timeout_seconds: float = 10
    # Free plan: 1000 credits/mahina, basic search = 1 credit. 30/din x 31 = 930.
    # Ginti DB (daily_usage table) mein hai, restart par bhi bachi rehti hai.
    # Tavily ki apni limit phir bhi asli rok hai. Free plan par card nahi,
    # to limit paar = sirf error, bill nahi.
    daily_web_search_limit: int = 30

    @property
    def web_enabled(self) -> bool:
        return bool(self.tavily_api_key.get_secret_value().strip())

    # --- Phase 3: Google connect (Gmail + Calendar, sirf padhna) ---
    # Ye GOOGLE_CLIENT_ID (Sign-In wala) se alag hai. Ye naye "Personal" OAuth
    # project ke "Web application" client se aate hain.
    # Client id + secret khaali = Google connect band, baaki sab pehle jaisa.
    google_oauth_client_id: str = ""
    google_oauth_client_secret: SecretStr = SecretStr("")  # SECRET hai
    # Test page par "Google connect karo" ke baad ek baar dikhta hai. SECRET hai.
    # Khaali = connect ka button chalega, par Gmail/Calendar abhi padh nahi sakte.
    google_refresh_token: SecretStr = SecretStr("")
    # Khaali = app khud banata hai: https://<cloud-run-url>/v1/google/callback
    google_oauth_redirect_url: str = ""

    # --- Phase 5: Google write (Gmail draft + Calendar event) ---
    # false (default) = aaj jaisa read-only: Google screen sirf 2 read permissions
    # maangti hai, aur writers kuch bhi nahi likh sakte. true tabhi karna jab
    # Phase 5 ke teeno PR (5A, 5B, 5C) merge ho jaayein aur blueprint ka gate poora ho.
    google_write_enabled: bool = False
    # Approve ka button kitne minute tak chalega (Phase 5B/5C mein use hoga).
    write_approval_ttl_minutes: int = 15
    # /mail aur /event ke fields nikalne wali Gemini call ka max time (Phase 5B).
    write_llm_timeout_seconds: float = 25

    @property
    def google_oauth_configured(self) -> bool:
        return bool(
            self.google_oauth_client_id.strip()
            and self.google_oauth_client_secret.get_secret_value().strip()
        )

    # --- Phase 3: morning brief ---
    # Morning brief mein emails ka kitna hissa Gemini ko jaaye.
    # none = bilkul nahi, subject = sirf subject + sender,
    # snippet = subject + sender + pehli kuch lines.
    morning_brief_email_mode: Literal["none", "subject", "snippet"] = "none"
    morning_brief_max_mails: int = 20  # pichhle 24 ghante ke max kitne unread mails
    # "Aaj" kis timezone ke hisaab se (Cloud Run khud UTC mein chalta hai).
    brief_timezone: str = "Asia/Kolkata"
    # Cloud Scheduler wale service account ka email. Sirf isi ke token se
    # /v1/jobs/morning-brief chalega. Khaali = sirf owner key se (test page button).
    # Ye SECRET nahi hai.
    brief_scheduler_sa: str = ""
    # Khaali = app khud banata hai: https://<cloud-run-url>/v1/jobs/morning-brief
    # (Scheduler mein OIDC "audience" khaali chhodo to wo yahi URL bhejta hai.)
    brief_job_audience: str = ""
    # Phase 3 (PR C): tumhara bheja mail itne din se bina jawab = brief mein follow-up.
    # 0 = follow-up band. MORNING_BRIEF_EMAIL_MODE=none ho to bhi band.
    morning_brief_followup_days: int = 3
    morning_brief_max_followups: int = 8

    # --- Telegram bot ---
    # BotFather se mila token. SECRET hai. Khaali = Telegram band, baaki sab pehle jaisa.
    telegram_bot_token: SecretStr = SecretStr("")
    # Tumhara Telegram user ID (sirf number). Sirf isi account ke message agent tak jaate hain.
    # Khaali = bot sirf bhejne wale ko uska ID batata hai (setup ke liye). Ye secret nahi hai.
    telegram_owner_id: str = ""
    # Khaali = app khud banata hai: https://<cloud-run-url>/v1/telegram/webhook
    telegram_webhook_url: str = ""
    # Cloud Scheduler wala subah ka brief Telegram par bhi bhejo.
    telegram_send_brief: bool = True

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token.get_secret_value().strip())


@lru_cache
def get_settings() -> Settings:
    return Settings()
