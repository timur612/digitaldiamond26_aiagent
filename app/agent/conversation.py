import json
import re

from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.prebuilt import ToolNode
from langgraph.runtime import Runtime
from pydantic import TypeAdapter

from app.backend.db.database import Forbidden, NotFound, teaching_pairs
from app.backend.schemas import AgentRequest, ConversationResponse, Draft
from app.backend.services import approvals
from app.backend.services.retrieval import NO_EVIDENCE, SEARCH_UNAVAILABLE, search_result, source_excerpt
from app.observability import record_error, record_retry
from app.rag.indexing.vector_index import enabled as hybrid_enabled

from .dialogue import deadline_from, scope_matches, scope_of
from .draft import revise_content
from .gateway import ModelOutputError, message_text
from .intent import ROUTE_ACTIONS, query_text, route_turn, routing_model, workflow_for
from .progress import has_listener, preview
from .prompts import conversation_prompt
from .query_planner import needs_cutoff
from .state import ConversationState, TurnContext
from .tools.conversation import create_conversation_tools
from .tools.registry import ToolRegistry, valid_arguments
from .workflows import prepare_preview

REQUEST = TypeAdapter(AgentRequest)
MAX_TOOL_ROUNDS = 4
MAX_HISTORY_TURNS = 2
MAX_PARALLEL_CALLS = 5
MAX_REPAIRS = 1
CITATION = re.compile(r"\[\[source:([^\]\r\n]*)\]\]")
TRUSTED_STATUSES = {"ok", "clarify", "no_evidence", "unavailable", "not_found"}
ROUTING_RESPONSES = {
    "direct_response": {"action": "chat", "answer": (
        "Я помогаю с расписанием, материалами курсов, подготовкой занятий и проверкой работ."
    )},
    "clarify": {"action": "clarify", "question": "Что нужно сделать и для какого предмета или группы?"},
    "off_topic": {"action": "clarify", "answer": "Я отвечаю на вопросы, связанные с работой преподавателя."},
    "unsafe": {"action": "clarify", "answer": "Я не могу выполнить этот запрос."},
    None: {"action": "clarify", "answer": "Не удалось определить тип запроса. Попробуйте ещё раз."},
}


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


def completed_history(messages, *, without_tools=False):
    turns = []
    for message in messages:
        if isinstance(message, HumanMessage):
            turns.append([])
        if turns:
            turns[-1].append(message)
    completed = [turn for turn in turns if isinstance(turn[-1], AIMessage) and not turn[-1].tool_calls]
    if without_tools:
        completed = [turn for turn in completed if not any(isinstance(message, ToolMessage) for message in turn)]
    return [message for turn in completed[-MAX_HISTORY_TURNS:] for message in turn]


def tool_data(message):
    if message.status == "error":
        return {}
    return json.loads(message.content)


def trusted_outputs(outputs):
    return any(output.get("status") in TRUSTED_STATUSES for output in outputs)


def prompt_message(message):
    if not isinstance(message, ToolMessage) or message.name not in {"search_course", "get_source", "get_assignment"}:
        return message
    data = tool_data(message)
    if sources := data.get("sources"):
        excerpt_limit = min(2_400, 5_000 // len(sources))
        data["sources"] = [source_excerpt(source, excerpt_limit) for source in sources]
    elif source := data.get("source"):
        data["source"] = source_excerpt(source, 2_400)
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


def create_conversation_graph(db, model, tools, checkpointer, *, router=routing_model):
    conversation_tools = create_conversation_tools(db, model)
    registry = ToolRegistry(conversation_tools)

    def route_intent(state: ConversationState, runtime: Runtime[TurnContext]):
        ctx = runtime.context
        text = ctx.turn.text
        query = query_text(text)
        if ctx.turn.intent_only:
            intent = route_turn(router, query)
            action = ROUTE_ACTIONS.get(intent, "clarify")
            return {"route": "direct_response" if intent in ROUTING_RESPONSES else intent,
                    "plan": {"action": action, "intent": action}}

        pairs = teaching_pairs(db, ctx.teacher_id, include_other_pairs=True)
        allowed = [pair for pair in pairs if pair["allowed"]]
        scopes = [scope_of(pair) for pair in allowed]
        same_access = scopes == state.get("accessible_scopes")
        history = completed_history(state.get("messages", [])) if same_access else []
        previous = message_text_or_empty(turn_messages(history)[0]) if history else ""
        active_draft_id = state.get("active_draft_id", ctx.initial_draft_id)
        inherited = state.get("pending_request") or state.get("last_retrieval")
        route = route_turn(
            router, query, courses=list(dict.fromkeys(pair["course"] for pair in allowed)),
            previous_query=query_text(previous) or None,
            previous_action=inherited["action"] if inherited else None,
            active_draft=bool(active_draft_id),
        )
        if route in ROUTING_RESPONSES:
            return {"route": "direct_response", "plan": ROUTING_RESPONSES[route]}

        matched = scope_matches(text.partition("\n\nФайл «")[0], pairs)
        if matched and not any(pair["allowed"] for pair in matched):
            raise Forbidden("Нет доступа к этой паре предмета и группы")

        if active_draft_id and route in {"draft_management", "publication"}:
            try:
                draft = approvals.get_preview(db, ctx.teacher_id, active_draft_id)
            except NotFound:
                draft = None
            same_scope = draft and (not matched or draft["scope"] in [scope_of(pair) for pair in matched])
            plan = draft_plan(query, draft, ctx.clock) if same_scope else None
            if plan:
                return {
                    "route": route,
                    "active_draft_id": active_draft_id, "pending_request": None, "last_retrieval": None,
                    "plan": {**plan, "action": "draft", "used_context": True},
                }

        action = ROUTE_ACTIONS.get(route)
        matched_reply = scope_matches(query, pairs, short_reply=True)
        if inherited and matched_reply and inherited["action"] == action:
            if inherited.get("lesson_id") and any(scope_of(pair) != state.get("active_scope") for pair in matched_reply):
                inherited = {**inherited, "lesson_id": None}
            resolved = scoped_plan(
                {"action": inherited["action"], "used_context": True,
                        "note": "Использован запрос из предыдущей реплики."},
                inherited, matched_reply, allowed,
            )
            return {"route": route, **resolved}

        hint = ctx.turn.request
        if hint and hint.action == action:
            request = hint.model_dump(mode="json")
            if hint.action == "retrieval" and not hint.instructions:
                request["instructions"] = text
            return {"route": route, "plan": {"action": hint.action, "intent": action, "request": request}}

        instructions = text
        if history and matched_reply and message_text_or_empty(history[-1]).endswith("?"):
            if not any(pair["allowed"] for pair in matched_reply):
                raise Forbidden("Нет доступа к этой паре предмета и группы")
            matched = matched_reply
            instructions = f"{query_text(previous)}\n\nУточнение преподавателя: {text}"
        context = state.get("last_study_context", {}) if same_access else {}
        remembered = context.get("scope", state.get("active_scope"))
        selected = matched[0] if len(matched) == 1 else next(
            (pair for pair in allowed if not matched and scope_of(pair) == remembered), None,
        )
        context = context_for(context, selected) if selected else {}
        used_context = bool(history and (matched_reply or (context and not matched)))
        return {
            "route": route, "plan": {}, "allowed_pairs": allowed, "study_context": context, "accessible_scopes": scopes,
            "mentioned_scopes": [scope_of(pair) for pair in matched if pair["allowed"]],
            "used_context": used_context, "draft_instructions": instructions, "tool_rounds": 0,
            "repair_attempts": 0, "validation_error": None, "failed_response": False,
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
            edits = {}
            if instructions:
                current = approvals.get_preview(db, teacher_id, result["approval_id"], include_slide_plan=True)
                approvals.require_editable(current)
                edits = revise_content(current["preview"], instructions, model)
            if "due_at" in revision:
                edits["due_at"] = revision["due_at"]
            result = approvals.revise(db, teacher_id, result["approval_id"], edits=edits)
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

    def available_tools(state: ConversationState):
        return registry.for_route(state["route"]) if state["tool_rounds"] < MAX_TOOL_ROUNDS else []

    def call_model(state: ConversationState, runtime: Runtime[TurnContext], config: RunnableConfig):
        route = state["route"]
        tools_for_turn = available_tools(state)
        prompt = conversation_prompt(runtime.context.clock, state["study_context"], route)
        if state["tool_rounds"] >= MAX_TOOL_ROUNDS:
            prompt += "\nОтветь по имеющимся результатам. Новые вызовы инструментов недоступны."
        if error := state.get("validation_error"):
            prompt += f"\nИсправь предыдущий ответ. {error}"
        history = state["messages"]
        if route not in {"information", "lesson_preparation", "presentation"}:
            history = turn_messages(history)
        elif db.dsn and hybrid_enabled() and needs_cutoff(state["draft_instructions"]):
            latest = turn_messages(history)
            history = [*completed_history(history[:-len(latest)], without_tools=True), *latest]
        messages = [SystemMessage(content=prompt), *(prompt_message(message) for message in history)]
        if has_listener() and (not tools_for_turn or trusted_outputs(
            tool_data(message) for message in turn_messages(state["messages"]) if isinstance(message, ToolMessage)
        )):
            config = {**config, "metadata": {**config.get("metadata", {}), "preview_answer": True}}
        return {"candidate": model().converse(messages, tools_for_turn, config)}

    def validate_model(state: ConversationState):
        response = state["candidate"]
        calls = response.tool_calls
        available = {tool.name: tool for tool in available_tools(state)}
        if response.invalid_tool_calls or len(calls) > MAX_PARALLEL_CALLS:
            return {"validation_error": "Соблюдай схему аргументов и ограничение на число вызовов."}
        if calls:
            ids = {call.get("id") for call in calls}
            if None in ids or "" in ids or len(ids) != len(calls):
                return {"validation_error": "У каждого вызова должен быть собственный идентификатор."}
            for call in calls:
                tool = available.get(call["name"])
                if not tool or not valid_arguments(tool, call["args"]):
                    return {"validation_error": "Используй только доступные на этом шаге инструменты и их схему аргументов."}
        else:
            answer = message_text_or_empty(response)
            if not answer:
                return {"validation_error": "Верни содержательный ответ или короткое уточнение."}
            outputs = [tool_data(message) for message in turn_messages(state["messages"])
                       if isinstance(message, ToolMessage)]
            if not trusted_outputs(outputs) and not answer.endswith("?") and registry.for_route(state["route"]):
                return {"validation_error": "Запроси сведения через нужный инструмент или задай уточняющий вопрос."}
            if references := CITATION.findall(answer):
                sources = turn_sources(outputs, state["study_context"].get("scope"))["sources"]
                ids = {source["citation_id"] for source in sources}
                if any(reference.strip() not in ids for reference in references):
                    return {"validation_error": "Используй только citation_id из инструментов текущей реплики."}
        return {"messages": [response], "validation_error": None}

    def after_validation(state: ConversationState):
        if state["validation_error"]:
            preview("")
            record_error("conversation_output")
            return "repair" if state["repair_attempts"] < MAX_REPAIRS else "fallback"
        return "tools" if state["candidate"].tool_calls else "finalize"

    def repair(state: ConversationState):
        record_retry("conversation_output")
        return {"repair_attempts": state["repair_attempts"] + 1}

    def fallback(state: ConversationState):
        return {"failed_response": True, "messages": [AIMessage(content="Уточните запрос или выберите действие в интерфейсе?")]}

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

    def after_tools(state: ConversationState):
        if state["route"] in {"lesson_preparation", "presentation"}:
            for message in reversed(state["messages"]):
                if not isinstance(message, ToolMessage):
                    break
                if message.name in {"save_draft", "prepare_draft"}:
                    output = tool_data(message)
                    if output.get("status") == "ok" and output.get("request"):
                        return "finalize"
        return workflow_entry(state)

    def finalize(state: ConversationState, runtime: Runtime[TurnContext]):
        messages = turn_messages(state["messages"])
        outputs = [tool_data(message) for message in messages if isinstance(message, ToolMessage)]
        successful = [output for output in outputs if output.get("status") == "ok"]
        response = {"action": "clarify"}
        latest = messages[-1]
        answer = message_text_or_empty(latest) if isinstance(latest, AIMessage) else ""
        context = state["study_context"]
        update = {"pending_request": None, "last_retrieval": None, "active_scope": context.get("scope"),
                  "last_study_context": context}
        if state["used_context"]:
            response["used_context"] = True

        if state["route"] == "information":
            searches = [output for output in outputs if "query" in output and output.get("status") in {"ok", "no_evidence"}]
            if searches:
                latest = next((output for output in reversed(searches) if output["status"] == "ok"), searches[-1])
                update["last_retrieval"] = {"action": "retrieval", **{key: latest[key] for key in ("query", "kind", "limit")}}

        drafts = [] if state["failed_response"] else [output for output in successful if "request" in output]
        if len(drafts) > 1:
            response["question"] = "Какой черновик подготовить первым?"
        elif drafts:
            request = Draft.model_validate(drafts[0]["request"])
            if state["route"] == "presentation" and request.kind == "lecture":
                request = request.model_copy(update={"kind": "presentation", "plan_minutes": None})
            if state["route"] == "lesson_preparation" and request.kind == "lecture" and not request.lesson_id and not request.plan_minutes:
                request = request.model_copy(update={"plan_minutes": 90})
            scope = request.scope.model_dump()
            prepared_outputs = outputs
            if db.dsn and hybrid_enabled() and (request.lesson_id or needs_cutoff(request.instructions)):
                prepared_outputs = [output for output in outputs
                                    if "sources" in output and output.get("lesson_id") == request.lesson_id]
            sources = turn_sources(prepared_outputs, scope)["sources"]
            searched = any(output.get("scope") == scope and output.get("status") == "no_evidence"
                           for output in prepared_outputs)
            try:
                result = prepare_preview(
                    db, runtime.context.teacher_id, request, model,
                    sources=sources if sources or searched else None,
                    repair_output=state["repair_attempts"] < MAX_REPAIRS,
                )
            except NotFound:
                response["question"] = "Для какого занятия подготовить план? Укажите группу, дату или тему."
            except ModelOutputError:
                response["answer"] = "Не удалось подготовить черновик. Попробуйте уточнить тему или формат."
            else:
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
                if output.get("status") == "ok" and "courses" in output:
                    response.update(action="courses", result={"courses": output["courses"]})
            if response["action"] != "retrieval" and CITATION.search(answer):
                answer = ""
            if answer.endswith("?"):
                response["question"] = answer
            elif question := next((output["question"] for output in reversed(outputs) if "question" in output), None):
                response["question"] = question
            elif "result" not in response and (missing := next((output["error"] for output in reversed(outputs)
                                                                 if output.get("status") == "not_found"), None)):
                response["answer"] = missing
            elif answer:
                response["answer"] = answer
            elif "result" not in response:
                response["question"] = "Уточните, что нужно сделать и для какого предмета или группы?"
        display_text = response.get("question") or response.get("answer")
        if display_text:
            message = (latest.model_copy(update={"content": display_text}) if isinstance(latest, AIMessage)
                       else AIMessage(content=display_text))
            update["messages"] = [message]
        return {**update, "response": response}

    def workflow_entry(state: ConversationState):
        if state["route"] in {"schedule", "information"}:
            return "information_workflow"
        if state["route"] in {"lesson_preparation", "presentation"}:
            return "preparation_workflow"
        return "text_workflow"

    def respond(state: ConversationState):
        response = ConversationResponse.model_validate({**state["response"], "workflow": workflow_for(state["route"])})
        if response.action not in {"draft", "review"} and (text := response.answer or response.question):
            preview(text)
        return {"response": response.model_dump(mode="json", exclude_unset=True)}

    graph = StateGraph(ConversationState, context_schema=TurnContext)
    graph.add_node("route_intent", route_intent)
    graph.add_node("execute_turn", execute_turn)
    graph.add_node("validate_model", validate_model)
    graph.add_node("repair", repair)
    graph.add_node("fallback", fallback)
    graph.add_node("tools", ToolNode(conversation_tools))
    graph.add_node("update_context", update_context)
    graph.add_node("finalize", finalize)
    graph.add_node("respond", respond)
    workflow_nodes = ["information_workflow", "preparation_workflow", "text_workflow"]
    for node in workflow_nodes:
        graph.add_node(node, call_model)
        graph.add_edge(node, "validate_model")
    graph.add_edge(START, "route_intent")
    graph.add_conditional_edges(
        "route_intent", lambda state: "execute_turn" if state["plan"] else workflow_entry(state),
        ["execute_turn", *workflow_nodes],
    )
    graph.add_conditional_edges("validate_model", after_validation, ["tools", "repair", "fallback", "finalize"])
    graph.add_edge("tools", "update_context")
    graph.add_conditional_edges("update_context", after_tools, [*workflow_nodes, "finalize"])
    graph.add_conditional_edges("repair", workflow_entry, workflow_nodes)
    graph.add_edge("fallback", "finalize")
    graph.add_edge("execute_turn", "respond")
    graph.add_edge("finalize", "respond")
    graph.add_edge("respond", END)
    return graph.compile(checkpointer=checkpointer, name="ConversationGraph")


def message_text_or_empty(message):
    try:
        return message_text(message.content)
    except ModelOutputError:
        return ""
