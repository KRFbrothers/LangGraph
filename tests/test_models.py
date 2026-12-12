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
