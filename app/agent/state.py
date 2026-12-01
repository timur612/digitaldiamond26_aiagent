from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from langchain_core.messages import AIMessage
from langgraph.channels import UntrackedValue
from langgraph.graph import MessagesState

from app.backend.schemas import ConversationTurn
from .intent import Route


@dataclass(frozen=True)
class TurnContext:
    teacher_id: int
    turn: ConversationTurn
    clock: datetime
    initial_draft_id: str | None = None


class ConversationState(MessagesState, total=False):
    pending_request: dict | None
    last_retrieval: dict | None
    active_scope: dict | None
    active_draft_id: str | None
    last_study_context: dict
    accessible_scopes: list[dict]
    trigger: Annotated[bool, UntrackedValue]
    allowed_pairs: Annotated[list[dict], UntrackedValue]
    mentioned_scopes: Annotated[list[dict], UntrackedValue]
    study_context: Annotated[dict, UntrackedValue]
    tool_rounds: Annotated[int, UntrackedValue]
    route: Annotated[Route, UntrackedValue]
    candidate: Annotated[AIMessage, UntrackedValue]
    validation_error: Annotated[str | None, UntrackedValue]
    repair_attempts: Annotated[int, UntrackedValue]
    failed_response: Annotated[bool, UntrackedValue]
    used_context: Annotated[bool, UntrackedValue]
    draft_instructions: Annotated[str, UntrackedValue]
    plan: Annotated[dict, UntrackedValue]
    response: Annotated[dict, UntrackedValue]
