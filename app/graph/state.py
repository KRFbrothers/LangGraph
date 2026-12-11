"""Graph ki State: har step par jo data saath chalta hai.

`messages` ka reducer `add_messages` hai: naya message purani list mein
JUDTA hai, purani list ko mitata nahi.
"""

from dataclasses import dataclass
from typing import Annotated, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages


class AgentState(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    user_context: dict  # Store se aayi preferences/facts (har turn overwrite)
    client: str  # web / android / telegram / api / job


@dataclass
class Context:
    """Har run ke saath bheja jaata hai, state mein save nahi hota."""

    owner_id: str = "owner"
