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
    # --- Phase 2 router + research (har turn overwrite) ---
    route: str  # pdf / web / both / chat / auto
    route_reason: str  # router ne kyun chuna (eval aur logs ke liye)
    research_query: str  # search ke liye sawaal (command hata kar)
    research_text: str  # search results ka text, jo model padhta hai
    sources: list[dict]  # kaunsi PDF ka page / kaunsa link mila
    # --- Phase 5B: /mail, /event approval ---
    # action_id, kind, payload_hash, preview, expires_at, status (ledger se). Khaali = koi nahi.
    pending_action: dict


@dataclass
class Context:
    """Har run ke saath bheja jaata hai, state mein save nahi hota."""

    owner_id: str = "owner"
