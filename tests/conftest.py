"""Tests ke liye fake model + in-memory checkpointer/store.

Asli Gemini ya Supabase ki zaroorat nahi, internet bhi nahi.
"""

import pytest
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

from app.config import Settings
from app.graph.main_graph import build_graph
from app.llm.rate_limit import InMemoryDailyCounter


def fake_model(*replies: str) -> GenericFakeChatModel:
    return GenericFakeChatModel(messages=iter([AIMessage(content=r) for r in replies]))


@pytest.fixture
def settings() -> Settings:
    return Settings(
        database_url="postgresql://unused",
        gemini_api_key="unused",
        owner_email="owner@example.com",
        owner_api_key="test-key",
        jwt_secret="test-secret-test-secret-test-secret",
        _env_file=None,
    )


@pytest.fixture
def make_graph():
    def _make(*replies: str, limit: int = 100):
        store = InMemoryStore()
        graph = build_graph(
            fake_model(*replies),
            InMemoryDailyCounter(limit=limit),
            checkpointer=InMemorySaver(),
            store=store,
        )
        return graph, store

    return _make
