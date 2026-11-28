from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from ..approvals import create_preview
from ..db import Database, require_scope
from ..model import AgentRequest, Draft, Retrieval, Review, Schedule
from ..tools.draft import prepare_draft
from ..tools.retrieval import retrieval
from ..tools.review import prepare_review
from ..tools.schedule import schedule
from .gateway import LLM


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
        return {"result": retrieval(db, state["teacher_id"], request)}

    def run_review(state: AgentState):
        request = Review.model_validate(state["request"])
        teacher_id = state["teacher_id"]
        payload = prepare_review(db, teacher_id, request, model)
        return {"result": create_preview(db, teacher_id, request.scope, request.action, payload,
                                         submission=request.submission)}

    def run_draft(state: AgentState):
        request = Draft.model_validate(state["request"])
        evidence = None
        if db.dsn and request.kind != "announcement":
            query = f"{request.title} {request.instructions}"[:200]
            search_request = Retrieval(action="retrieval", scope=request.scope, query=query, limit=5)
            evidence = retrieval(db, state["teacher_id"], search_request)
        payload = prepare_draft(request, model, evidence=evidence)
        return {"result": create_preview(db, state["teacher_id"], request.scope, request.action, payload)}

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
