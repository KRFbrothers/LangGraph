"""Fallback model tabhi lage jab naam alag ho (same model = duplicate retry, quota barbaad)."""

from langchain_core.runnables import RunnableWithFallbacks
from langchain_core.tools import tool

from app.llm.models import build_chat_model, has_real_fallback


@tool
def dummy_search(query: str) -> str:
    """Test ke liye nakli tool."""
    return query


def with_models(settings, primary, fallback):
    return settings.model_copy(update={"gemini_model": primary, "gemini_fallback_model": fallback})


def test_same_model_names_get_no_fallback(settings):
    s = with_models(settings, "gemini-4-hydrogen", " gemini-4-hydrogen ")
    assert has_real_fallback(s) is False
    assert not isinstance(build_chat_model(s), RunnableWithFallbacks)
    assert not isinstance(build_chat_model(s, [dummy_search]), RunnableWithFallbacks)


def test_empty_fallback_name_gets_no_fallback(settings):
    s = with_models(settings, "gemini-4-hydrogen", "   ")
    assert has_real_fallback(s) is False
    assert not isinstance(build_chat_model(s), RunnableWithFallbacks)


def test_different_model_names_get_fallback(settings):
    s = with_models(settings, "gemini-4-hydrogen", "gemini-4-hydrogen-lite")
    assert has_real_fallback(s) is True
    plain = build_chat_model(s)
    assert isinstance(plain, RunnableWithFallbacks) and len(plain.fallbacks) == 1
    assert plain.fallbacks[0].model.endswith("gemini-4-hydrogen-lite")
    with_tools = build_chat_model(s, [dummy_search])
    assert isinstance(with_tools, RunnableWithFallbacks) and len(with_tools.fallbacks) == 1


def test_primary_skips_retry_when_fallback_exists(settings):
    """503 par main model dobara nahi, seedha fallback (jawab jaldi)."""
    s = with_models(settings, "gemini-3.8-flash", "gemini-3.5-flash-lite")
    chain = build_chat_model(s)
    assert chain.runnable.max_retries == 1  # sirf ek koshish
    assert chain.fallbacks[0].max_retries == 2


def test_single_model_keeps_retry(settings):
    s = with_models(settings, "gemini-3.8-flash", "gemini-3.8-flash")
    assert build_chat_model(s).max_retries == 2


def test_default_models_are_different(settings):
    assert has_real_fallback(settings) is True


def test_primary_gets_short_timeout_when_fallback_exists(settings):
    """20 Dec live: main model 59s atka, fallback 0.5s. Main ko 20s ke baad chhodo."""
    s = with_models(settings, "gemini-3.8-flash", "gemini-3.5-flash-lite")
    chain = build_chat_model(s)
    assert chain.runnable.timeout == 20
    assert chain.fallbacks[0].timeout == 60
    s2 = s.model_copy(update={"llm_primary_timeout_seconds": 90})
    assert build_chat_model(s2).runnable.timeout == 60  # kabhi poore timeout se zyada nahi


def test_single_model_keeps_full_timeout(settings):
    s = with_models(settings, "gemini-3.8-flash", "")
    assert build_chat_model(s).timeout == 60
