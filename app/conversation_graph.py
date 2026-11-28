import re
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, TypedDict

from langgraph.channels import UntrackedValue
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import TypeAdapter

from . import approvals
from .db import teaching_pairs
from .dialogue import deadline_from, scope_matches, scope_of, search_terms
from .intent import choose_action, load_examples
from .model import AgentRequest, ConversationTurn
from .tools.draft import revise_text

REQUEST = TypeAdapter(AgentRequest)


@dataclass(frozen=True)
class TurnContext:
    teacher_id: int
    turn: ConversationTurn
    clock: datetime
    initial_draft_id: str | None = None


class ConversationState(TypedDict, total=False):
    pending_request: dict | None
    last_retrieval: dict | None
    active_scope: dict | None
    active_draft_id: str | None
    trigger: Annotated[bool, UntrackedValue]
    plan: Annotated[dict, UntrackedValue]
    response: Annotated[dict, UntrackedValue]


def draft_plan(text, draft, clock):
    lower = text.casefold()
    if "откуда" in lower and ("срок" in lower or "дедлайн" in lower):
        return {"draft": draft}
    if "срок" in lower or "дедлайн" in lower:
        due_at = deadline_from(text, clock)
        if due_at:
            return {"draft": draft, "revision": {"due_at": due_at}}
        return {"question": "Укажите дату и время сдачи, например 06.12.2026 в 18:00."}
    if re.search(r"опубликуй|открой|покажи", lower) and re.search(r"черновик|задани|опубликуй", lower):
        plan = {"draft": draft}
        if "опубликуй" in lower:
            if draft["preview"]["kind"] == "assignment" and not draft["preview"].get("due_at"):
                plan["question"] = "Какой срок сдачи указать для задания?"
            elif draft["can_confirm"]:
                plan["note"] = "Проверьте материал и подтвердите публикацию кнопкой."
        return plan
    if re.search(r"сократи|короче|переформулируй|перепиши|измени", lower):
        return {"draft": draft, "revision": {"instructions": text}}
    return None


def scoped_plan(state, plan, payload, matched, allowed, *, explicit_reply=False):
    scopes = [scope_of(pair) for pair in matched]
    if not scopes and not explicit_reply:
        remembered = state.get("active_scope")
        if remembered in [scope_of(pair) for pair in allowed]:
            scopes = [remembered]
            plan = {**plan, "used_context": True}
        elif len(allowed) == 1:
            scopes = [scope_of(allowed[0])]
    if len(scopes) == 1:
        return {"plan": {**plan, "request": {**payload, "scope": scopes[0]}}}
    names = " / ".join(f"{pair['course']} · {pair['study_group']}" for pair in allowed)
    question = f"Какой предмет или группа? {names}" if names else "Для преподавателя пока нет доступных групп."
    return {"pending_request": payload, "plan": {**plan, "question": question}}


def create_conversation_graph(db, model, tools, checkpointer):
    def resolve_context(state: ConversationState, runtime: Runtime[TurnContext]):
        ctx = runtime.context
        text = ctx.turn.text
        if ctx.turn.intent_only:
            action = choose_action(model(), text, load_examples()) or "clarify"
            return {"plan": {"action": action, "intent": action}}

        active_draft_id = state.get("active_draft_id", ctx.initial_draft_id)
        if active_draft_id and re.search(
            r"срок|дедлайн|опубликуй|черновик|сократи|короче|переформулируй|перепиши|измени|открой|покажи",
            text.casefold(),
        ):
            draft = approvals.get_preview(db, ctx.teacher_id, active_draft_id)
            plan = draft_plan(text, draft, ctx.clock)
            if plan:
                return {
                    "active_draft_id": active_draft_id, "pending_request": None, "last_retrieval": None,
                    "plan": {**plan, "action": "draft", "used_context": True},
                }

        pairs = teaching_pairs(db, ctx.teacher_id, include_other_pairs=True)
        allowed = [pair for pair in pairs if pair["allowed"]]
        inherited = state.get("pending_request") or state.get("last_retrieval")
        matched_reply = scope_matches(text, pairs, short_reply=True)
        if inherited and matched_reply:
            return scoped_plan(
                state, {"action": inherited["action"], "used_context": True,
                        "note": "Использован запрос из предыдущей реплики."},
                inherited, matched_reply, allowed, explicit_reply=True,
            )

        action = choose_action(model(), text, load_examples()) or "clarify"
        plan = {"action": action, "intent": action}
        hint = ctx.turn.request
        recognizable_search = action == "clarify" and re.search(r"что сдавать|в каком формате", text.casefold())
        if hint and (hint.action == action or (hint.action == "retrieval" and recognizable_search)):
            return {"plan": {**plan, "action": hint.action, "request": hint.model_dump(mode="json")}}
        if action == "retrieval" or recognizable_search:
            payload = {"action": "retrieval", "query": search_terms(text),
                       "kind": "lecture" if "лекци" in text.casefold() else "assignment"}
            return scoped_plan(state, {**plan, "action": "retrieval"}, payload, scope_matches(text, pairs), allowed)
        if not hint and action == "draft" and not re.search(r"слайд|презентаци", text.casefold()):
            lower = text.casefold()
            kind = "lecture"
            if "объявлен" in lower:
                kind = "announcement"
            elif re.search(r"задани|домашн|\bдз\b", lower):
                kind = "assignment"
            payload = {"action": "draft", "kind": kind, "title": text[:200], "instructions": text}
            if kind == "assignment":
                payload["due_at"] = deadline_from(text, ctx.clock)
            return scoped_plan(state, plan, payload, scope_matches(text, pairs), allowed)
        if action == "clarify":
            plan["question"] = "Уточните, что нужно сделать и для какого предмета или группы."
            return {"plan": plan}
        plan["note"] = "Для шага доступен результат распознавания действия."
        return {"pending_request": None, "plan": plan}

    def execute_turn(state: ConversationState, runtime: Runtime[TurnContext]):
        plan = state["plan"]
        teacher_id = runtime.context.teacher_id
        result = plan.get("draft")
        update = {}
        if revision := plan.get("revision"):
            approvals.require_editable(result)
            instructions = revision.get("instructions")
            body = revise_text(result["preview"]["body"], instructions, model) if instructions else None
            result = approvals.revise(
                db, teacher_id, result["approval_id"], body=body, due_at=revision.get("due_at"),
            )
        if payload := plan.get("request"):
            typed = REQUEST.validate_python(payload)
            result = tools.invoke({"request": typed, "teacher_id": teacher_id})["result"]
            update["pending_request"] = None
            if typed.scope:
                update["active_scope"] = typed.scope.model_dump()
            if typed.action == "retrieval":
                update["last_retrieval"] = {key: value for key, value in payload.items() if key != "scope"}
            else:
                update["last_retrieval"] = None
        if result and result.get("action") == "draft":
            update["active_draft_id"] = result["approval_id"]
        response = {
            key: plan[key] for key in ("action", "intent", "used_context", "question", "note", "request") if key in plan
        }
        if result is not None:
            response["result"] = result
        return {**update, "response": response}

    graph = StateGraph(ConversationState, context_schema=TurnContext)
    graph.add_node("resolve_context", resolve_context)
    graph.add_node("execute_turn", execute_turn)
    graph.add_edge(START, "resolve_context")
    graph.add_edge("resolve_context", "execute_turn")
    graph.add_edge("execute_turn", END)
    return graph.compile(checkpointer=checkpointer, name="ConversationGraph")
