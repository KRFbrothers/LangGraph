"""Gemini models aur fallback chain.

Pehle main model (Flash) try hota hai. Agar woh fail ho (jaise 429 =
"aaj ki ya is minute ki limit khatam"), to sasta model (Flash-Lite) try hota hai.
Model ke naam config se aate hain, taaki Google naam badle to sirf .env badle.

Agar fallback ka naam khaali ho ya main model jaisa hi ho, to fallback nahi
lagta. Same model dobara try karne se 429 par sirf quota aur time barbaad
hota hai (wahi limit, wahi error).
"""

from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI

from app.config import Settings


# langchain-google-genai: max_retries=1 = sirf ek koshish (0 ka matlab Google SDK ka default).
NO_RETRY = 1
WITH_RETRY = 2  # pehli koshish + 1 dobara


def _gemini(
    settings: Settings,
    model: str,
    *,
    max_retries: int = WITH_RETRY,
    timeout: float | None = None,
) -> BaseChatModel:
    return ChatGoogleGenerativeAI(
        model=model,
        api_key=settings.gemini_api_key.get_secret_value(),
        max_retries=max_retries,
        timeout=timeout if timeout is not None else settings.llm_timeout_seconds,
    )


def has_real_fallback(settings: Settings) -> bool:
    """Fallback tabhi jab uska naam diya ho aur main model se alag ho."""
    fallback = settings.gemini_fallback_model.strip()
    return bool(fallback) and fallback != settings.gemini_model.strip()


def build_chat_model(settings: Settings, tools: list[BaseTool] | None = None) -> Runnable:
    """tools diye to dono models (main + fallback) ko tools ki list milti hai."""
    if not has_real_fallback(settings):
        # Duplicate fallback nahi: 429 par same model ka dobara call bekaar hai.
        primary = _gemini(settings, settings.gemini_model)
        return primary.bind_tools(tools) if tools else primary
    # Fallback ho to main model ko dobara mat try karo: 503 ("model busy") par
    # seedha doosre model par jao. Dobara try karne se jawab 1-2 minute late hota tha.
    # Aur zyada der atke to bhi chhodo (busy model kabhi 60s tak jawab nahi deta).
    primary = _gemini(
        settings,
        settings.gemini_model,
        max_retries=NO_RETRY,
        timeout=min(settings.llm_primary_timeout_seconds, settings.llm_timeout_seconds),
    )
    fallback = _gemini(settings, settings.gemini_fallback_model.strip())
    if tools:
        return primary.bind_tools(tools).with_fallbacks([fallback.bind_tools(tools)])
    return primary.with_fallbacks([fallback])
