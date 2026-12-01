from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from app.backend.db.database import Database, require_scope
from app.backend.schemas import AgentRequest, Draft, Retrieval, Review, Schedule
from app.backend.services.approvals import create_preview
from app.backend.services.schedule import schedule

from .gateway import LLM
from .retrieval import retrieval
from .review import prepare_review
from .workflows import prepare_preview


class AgentState(TypedDict):
    teacher_id: int
    request: AgentRequest
    result: dict


def create_action_graph(db: Database, model: Callable[[], LLM] = LLM):
    def authorize(state: AgentState):
        scope = state["request"].scope
        if scope:
            with db.connect() as connection:
                require_scope(connection, state["teacher_id"], scope)
        return {}

    def run_schedule(state: AgentState):
        request = Schedule.model_validate(state["request"])
        return {"result": schedule(db, state["teacher_id"], request)}

    def run_retrieval(state: AgentState):
        request = Retrieval.model_validate(state["request"])
        return {"result": retrieval(db, state["teacher_id"], request, model=model)}

    def run_review(state: AgentState):
        request = Review.model_validate(state["request"])
        teacher_id = state["teacher_id"]
        payload = prepare_review(db, teacher_id, request, model)
        return {"result": create_preview(db, teacher_id, request.scope, request.action, payload,
                                         submission=request.submission, lesson_id=request.lesson_id)}

    def run_draft(state: AgentState):
        request = Draft.model_validate(state["request"])
        return {"result": prepare_preview(db, state["teacher_id"], request, model)}

    graph = StateGraph(AgentState)
    graph.add_node("authorize", authorize)
    graph.add_edge(START, "authorize")
    routes = {
        "schedule": run_schedule, "retrieval": run_retrieval, "review": run_review, "draft": run_draft,
    }
    for name, node in routes.items():
        graph.add_node(name, node)
        graph.add_edge(name, END)
    graph.add_conditional_edges("authorize", lambda state: state["request"].action, {name: name for name in routes})
    return graph.compile()
