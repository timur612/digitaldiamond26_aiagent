import json
import re

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.runtime import Runtime
from pydantic import TypeAdapter

from .. import approvals
from ..db import Forbidden, require_scope, teaching_pairs
from ..model import AgentRequest, Draft, Retrieval
from ..tools.draft import prepare_draft, revise_text
from ..tools.retrieval import NO_EVIDENCE, SEARCH_UNAVAILABLE, retrieval, search_result
from .conversation_tools import create_conversation_tools
from .dialogue import deadline_from, scope_matches, scope_of
from .gateway import ModelOutputError, message_text
from .intent import choose_action, load_examples
from .prompts import conversation_prompt
from .state import ConversationState, TurnContext

REQUEST = TypeAdapter(AgentRequest)
MAX_TOOL_ROUNDS = 4
MAX_HISTORY_TURNS = 2
MAX_PARALLEL_CALLS = 5
CITATION = re.compile(r"\[\[source:([^\]\r\n]*)\]\]")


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


def scoped_plan(plan, payload, matched, allowed):
    scopes = [scope_of(pair) for pair in matched]
    if len(scopes) == 1:
        return {"plan": {**plan, "request": {**payload, "scope": scopes[0]}}}
    names = " / ".join(f"{pair['course']} · {pair['study_group']}" for pair in allowed)
    question = f"Какой предмет или группа? {names}" if names else "Для преподавателя пока нет доступных групп."
    return {"pending_request": payload, "plan": {**plan, "question": question}}


def turn_messages(messages):
    start = next(index for index in reversed(range(len(messages))) if isinstance(messages[index], HumanMessage))
    return messages[start:]


def completed_history(messages):
    turns = []
    for message in messages:
        if isinstance(message, HumanMessage):
            turns.append([])
        if turns:
            turns[-1].append(message)
    completed = [turn for turn in turns if isinstance(turn[-1], AIMessage) and not turn[-1].tool_calls]
    return [message for turn in completed[-MAX_HISTORY_TURNS:] for message in turn]


def tool_data(message):
    if message.status == "error":
        return {}
    return json.loads(message.content)


def prompt_source(source, limit):
    data = dict(source)
    body = data.pop("fragment", None) or data["body"]
    return {**data, "body": body[:limit], "truncated": len(body) > limit}


def prompt_message(message):
    if not isinstance(message, ToolMessage) or message.name not in {"search_course", "get_source"}:
        return message
    data = tool_data(message)
    if sources := data.get("sources"):
        excerpt_limit = min(2_400, 5_000 // len(sources))
        data["sources"] = [prompt_source(source, excerpt_limit) for source in sources]
    elif source := data.get("source"):
        data["source"] = prompt_source(source, 2_400)
    else:
        return message
    return message.model_copy(update={"content": json.dumps(data, ensure_ascii=False)})


def turn_sources(outputs, scope):
    sources = {}
    unavailable = False
    for output in outputs:
        if scope and output.get("scope", scope) != scope:
            continue
        unavailable |= output.get("status") == "unavailable"
        items = [output["source"]] if "source" in output else output.get("sources", [])
        for source in items:
            if not scope or (source["course_id"] == scope["course_id"]
                             and source["group_id"] in (None, scope["group_id"])):
                sources[source["citation_id"]] = source
    return search_result(list(sources.values()), unavailable=unavailable)


def cited_answer(answer, result):
    if result["status"] == "unavailable":
        return SEARCH_UNAVAILABLE, result
    if result["status"] == "no_evidence":
        return NO_EVIDENCE, result
    sources = {source["citation_id"]: source for source in result["sources"]}
    references = list(dict.fromkeys(value.strip() for value in CITATION.findall(answer)))
    text = CITATION.sub("", answer).strip()
    if text and references and all(reference in sources for reference in references):
        return text, {**result, "sources": [sources[reference] for reference in references]}
    return "Нашлись материалы по запросу. Откройте источник, чтобы посмотреть фрагмент.", result


def context_for(context, pair):
    scope = scope_of(pair)
    same_scope = context.get("scope") == scope
    return {**(context if same_scope else {}), "scope": scope, "course_name": pair["course"],
            "group": pair["study_group"]}


def create_conversation_graph(db, model, tools, checkpointer):
    conversation_tools = create_conversation_tools(db)

    def resolve_context(state: ConversationState, runtime: Runtime[TurnContext]):
        ctx = runtime.context
        text = ctx.turn.text
        if ctx.turn.intent_only:
            action = choose_action(model(), text, load_examples()) or "clarify"
            return {"plan": {"action": action, "intent": action}}

        pairs = teaching_pairs(db, ctx.teacher_id, include_other_pairs=True)
        allowed = [pair for pair in pairs if pair["allowed"]]
        matched = scope_matches(text, pairs)
        if matched and not any(pair["allowed"] for pair in matched):
            raise Forbidden("Нет доступа к этой паре предмета и группы")

        active_draft_id = state.get("active_draft_id", ctx.initial_draft_id)
        if active_draft_id and re.search(
            r"срок|дедлайн|опубликуй|черновик|сократи|короче|переформулируй|перепиши|измени|открой|покажи",
            text.casefold(),
        ):
            draft = approvals.get_preview(db, ctx.teacher_id, active_draft_id)
            same_scope = not matched or draft["scope"] in [scope_of(pair) for pair in matched]
            plan = draft_plan(text, draft, ctx.clock) if same_scope else None
            if plan:
                return {
                    "active_draft_id": active_draft_id, "pending_request": None, "last_retrieval": None,
                    "plan": {**plan, "action": "draft", "used_context": True},
                }

        inherited = state.get("pending_request") or state.get("last_retrieval")
        matched_reply = scope_matches(text, pairs, short_reply=True)
        if inherited and matched_reply:
            return scoped_plan(
                {"action": inherited["action"], "used_context": True,
                        "note": "Использован запрос из предыдущей реплики."},
                inherited, matched_reply, allowed,
            )

        hint = ctx.turn.request
        if hint:
            action = choose_action(model(), text, load_examples()) or "clarify"
            recognizable_search = action == "clarify" and re.search(r"что сдавать|в каком формате", text.casefold())
            if hint.action == action or (hint.action == "retrieval" and recognizable_search):
                return {"plan": {"action": hint.action, "intent": action, "request": hint.model_dump(mode="json")}}

        scopes = [scope_of(pair) for pair in allowed]
        same_access = scopes == state.get("accessible_scopes")
        history = completed_history(state.get("messages", [])) if same_access else []
        context = state.get("last_study_context", {}) if same_access else {}
        remembered = context.get("scope", state.get("active_scope"))
        selected = matched[0] if len(matched) == 1 else next(
            (pair for pair in allowed if not matched and scope_of(pair) == remembered), None,
        )
        context = context_for(context, selected) if selected else {}
        used_context = bool(history and (matched_reply or (context and not matched)))
        instructions = text
        if history and matched_reply and message_text_or_empty(history[-1]).endswith("?"):
            previous = turn_messages(history)[0].content
            instructions = f"{previous}\n\nУточнение преподавателя: {text}"
        return {
            "plan": {}, "allowed_pairs": allowed, "study_context": context, "accessible_scopes": scopes,
            "mentioned_scopes": [scope_of(pair) for pair in matched if pair["allowed"]],
            "used_context": used_context, "draft_instructions": instructions, "tool_rounds": 0,
            "messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), *history, HumanMessage(content=text)],
        }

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
            update["messages"] = [RemoveMessage(id=REMOVE_ALL_MESSAGES)]
            update["last_study_context"] = {}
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

    def call_model(state: ConversationState, runtime: Runtime[TurnContext], config: RunnableConfig):
        prompt = conversation_prompt(runtime.context.clock, state["study_context"])
        messages = [SystemMessage(content=prompt), *(prompt_message(message) for message in state["messages"])]
        tools_available = state["tool_rounds"] < MAX_TOOL_ROUNDS
        response = model().converse(messages, conversation_tools if tools_available else [], config)
        if response.invalid_tool_calls or len(response.tool_calls) > MAX_PARALLEL_CALLS:
            raise ModelOutputError("Модель вернула некорректные вызовы инструментов")
        if not tools_available and response.tool_calls:
            raise ModelOutputError("Модель исчерпала число вызовов инструментов")
        return {"messages": [response]}

    def update_context(state: ConversationState):
        context = state["study_context"]
        latest = []
        for message in reversed(state["messages"]):
            if not isinstance(message, ToolMessage):
                break
            latest.append(message)
        for message in reversed(latest):
            data = tool_data(message)
            if data.get("status") != "ok":
                continue
            scope = data.get("scope")
            lesson = None
            if len(data.get("lessons", [])) == 1:
                lesson = data["lessons"][0]
                scope = scope_of(lesson)
            if len(data.get("courses", [])) == 1:
                course = data["courses"][0]
                if len(course["groups"]) == 1 and len(state["allowed_pairs"]) == 1:
                    scope = {"course_id": course["id"], "group_id": course["groups"][0]["id"]}
            pair = next((pair for pair in state["allowed_pairs"] if scope_of(pair) == scope), None)
            if pair:
                context = context_for(context, pair)
                if lesson:
                    context.update(topic=lesson["title"], lesson_id=lesson["id"])
                elif (query := data.get("query")) and not context.get("lesson_id"):
                    context["topic"] = query
        return {"study_context": context, "tool_rounds": state["tool_rounds"] + 1}

    def finalize(state: ConversationState, runtime: Runtime[TurnContext]):
        messages = turn_messages(state["messages"])
        outputs = [tool_data(message) for message in messages if isinstance(message, ToolMessage)]
        successful = [output for output in outputs if output.get("status") == "ok"]
        response = {"action": "clarify"}
        answer = message_text_or_empty(messages[-1])
        context = state["study_context"]
        update = {"pending_request": None, "last_retrieval": None, "active_scope": context.get("scope"),
                  "last_study_context": context}
        if state["used_context"]:
            response["used_context"] = True

        drafts = [output for output in successful if "request" in output]
        if len(drafts) > 1:
            response["question"] = "Какой черновик подготовить первым?"
        elif drafts:
            request = Draft.model_validate(drafts[0]["request"])
            teacher_id = runtime.context.teacher_id
            lesson_id = drafts[0].get("lesson_id")
            schedule_outputs = [
                tool_data(message) for message in state["messages"]
                if isinstance(message, ToolMessage) and message.name == "get_schedule"
            ] if lesson_id else []
            searches = [output for output in outputs if output.get("status") in {"ok", "no_evidence"}]
            evidence, question = draft_evidence(db, teacher_id, request, lesson_id, searches, schedule_outputs)
            if question:
                response["question"] = question
            else:
                with db.connect() as connection:
                    require_scope(connection, teacher_id, request.scope)
                payload = prepare_draft(request, model, evidence=evidence)
                result = approvals.create_preview(db, teacher_id, request.scope, "draft", payload)
                response.update(action="draft", result=result, answer="Черновик готов к просмотру.")
                update["active_draft_id"] = result["approval_id"]
                update["active_scope"] = scope_of(result["scope"])
        else:
            retrieval_outputs = [output for output in outputs if "sources" in output or "source" in output]
            display_outputs = retrieval_outputs if retrieval_outputs and CITATION.search(answer) else outputs
            for output in reversed(display_outputs):
                if "sources" in output or "source" in output:
                    answer, result = cited_answer(answer, turn_sources(retrieval_outputs, context.get("scope")))
                    response.update(action="retrieval", result=result)
                    break
                if output.get("status") == "ok" and "lessons" in output:
                    response.update(action="schedule", result={"lessons": output["lessons"]})
                    break
            if response["action"] != "retrieval" and CITATION.search(answer):
                answer = ""
            if answer.endswith("?"):
                response["question"] = answer
            elif question := next((output["question"] for output in reversed(outputs) if "question" in output), None):
                response["question"] = question
            elif "result" not in response and any(output.get("status") == "not_found" for output in outputs):
                response["answer"] = "Источник не найден"
            elif answer:
                response["answer"] = answer
                if response["action"] == "clarify" and any("courses" in output for output in successful):
                    response["action"] = "courses"
            elif "result" not in response:
                response["question"] = "Уточните, что нужно сделать и для какого предмета или группы?"
        display_text = response.get("question") or response.get("answer")
        if display_text:
            update["messages"] = [messages[-1].model_copy(update={"content": display_text})]
        return {**update, "response": response}

    graph = StateGraph(ConversationState, context_schema=TurnContext)
    graph.add_node("resolve_context", resolve_context)
    graph.add_node("execute_turn", execute_turn)
    graph.add_node("call_model", call_model)
    graph.add_node("tools", ToolNode(conversation_tools))
    graph.add_node("update_context", update_context)
    graph.add_node("finalize", finalize)
    graph.add_edge(START, "resolve_context")
    graph.add_conditional_edges(
        "resolve_context", lambda state: "execute_turn" if state["plan"] else "call_model",
        ["execute_turn", "call_model"],
    )
    graph.add_conditional_edges("call_model", tools_condition, {"tools": "tools", END: "finalize"})
    graph.add_edge("tools", "update_context")
    graph.add_edge("update_context", "call_model")
    graph.add_edge("execute_turn", END)
    graph.add_edge("finalize", END)
    return graph.compile(checkpointer=checkpointer, name="ConversationGraph")


def message_text_or_empty(message):
    try:
        return message_text(message.content)
    except ModelOutputError:
        return ""


def draft_evidence(db, teacher_id, request, lesson_id, outputs, schedule_outputs):
    sources = {}
    searched = False
    target = request.scope.model_dump()
    for output in outputs:
        if output.get("scope") == target:
            if "sources" in output:
                searched = True
                sources.update((source["id"], source) for source in output["sources"])
            if source := output.get("source"):
                sources[source["id"]] = source
    lesson = next((
        candidate for output in reversed(schedule_outputs) for candidate in output.get("lessons", [])
        if candidate["id"] == lesson_id and scope_of(candidate) == target
    ), None)
    if lesson_id and not lesson:
        return {}, "Для какого занятия подготовить план? Укажите группу, дату или тему."
    if lesson and not searched:
        search = Retrieval(action="retrieval", scope=request.scope, query=lesson["title"][:200])
        found = retrieval(db, teacher_id, search, include_rubric=True)["sources"]
        sources.update((source["id"], source) for source in found)
    return {"lesson": lesson, "sources": list(sources.values())}, None
