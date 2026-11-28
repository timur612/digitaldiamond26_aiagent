import secrets
from collections import Counter
from datetime import datetime
from time import perf_counter
from zoneinfo import ZoneInfo

import streamlit as st

from frontend_streamlitlab.runner import LOCAL_MODEL, ScenarioRun, load_suite, sample_cases

MATCHED = "Совпало"
MISMATCH = "Расхождение"
UNAVAILABLE = "Нет данных"
STEP_KIND = {"user": "Запрос", "event": "Событие", "ui": "Действие"}


def checks_for(case, observations):
    by_step = {item["number"]: item["observed"] for item in observations}
    rows = []
    for check in case["code_checks"]:
        step, name, expected = check["after_step"], check["grader"], check["expected"]
        observed = by_step.get(step, {})
        actual = observed.get(name)
        result = (
            "Ожидает шага" if step not in by_step else
            UNAVAILABLE if name not in observed else MATCHED if actual == expected else MISMATCH
        )
        rows.append({"step": step, "name": name, "expected": expected, "actual": actual, "result": result})
    return rows


def run_cases(cases, clock, *, replay):
    with st.status("Выполняю сценарии…", expanded=True) as status:
        for case in cases:
            st.write(f"{case['id']} · {case['title']}")
            started = perf_counter()
            entry = {"time": datetime.now(ZoneInfo("Europe/Moscow")), "run": None, "error": None}
            try:
                run = entry["run"] = ScenarioRun(case, clock)
                if replay:
                    run.replay()
                else:
                    run.consume_events()
            except (OSError, RuntimeError) as exc:
                entry["error"] = str(exc)
            entry["ms"] = round((perf_counter() - started) * 1000, 1)
            st.session_state.history.setdefault(case["id"], []).insert(0, entry)
        status.update(label="Сценарии готовы", state="complete", expanded=False)


def set_seed(seed):
    for entries in st.session_state.get("history", {}).values():
        for entry in entries:
            if entry.get("run"):
                entry["run"].close()
    st.session_state.seed = seed
    st.session_state.seed_input = seed
    st.session_state.history = {}


def random_sample():
    set_seed(secrets.randbits(32))


def apply_sample():
    seed = int(st.session_state.seed_input)
    if seed != st.session_state.seed:
        set_seed(seed)


def endpoint_span(response, payload):
    return {
        "name": f"{response['method']} {response['path']}", "kind": "HTTP", "ms": response["ms"],
        "input": payload, "output": response["body"], "http": response["http"],
        "error": response["body"].get("detail") if response["http"] >= 400 else None,
        "children": response["runs"],
    }


def step_spans(case, observations):
    completed = {item["number"] for item in observations}
    pending = [
        {"number": number, "kind": step["kind"], "input": step["value"]}
        for number, step in enumerate(case["steps"], start=1) if number not in completed
    ]
    spans = []
    for item in [*observations, *pending]:
        kind = STEP_KIND.get(item["kind"], item["kind"])
        children = []
        if "api" in item:
            children.append(endpoint_span(item["api"], item.get("request")))
        spans.append({
            "name": f"{item['number']}. {kind}" if item["number"] is not None else f"{kind} · диалог",
            "kind": "шаг", "ms": round(item["seconds"] * 1000, 1) if "seconds" in item else None,
            "input": item["input"], "output": item.get("observed"), "note": item.get("question") or item.get("note"),
            "children": children,
        })
    return spans


def flatten(spans, depth=0):
    for span in spans:
        yield depth, span
        yield from flatten(span["children"], depth + 1)


def span_label(depth, span):
    indent = ("\u00a0" * (3 * depth) + "↳ ") if depth else ""
    status = f" · {span['http']}" if "http" in span else " · ошибка" if span.get("error") else ""
    elapsed = f" · {span['ms']:g} мс" if span["ms"] is not None else ""
    return f"{indent}{span['name']}{status}{elapsed}"


def show_checks(case, observations):
    for check in checks_for(case, observations):
        result = check["result"]
        with st.container(border=True):
            st.markdown(f"**{result}** · шаг {check['step']} · `{check['name']}`")
            expected, actual = st.columns(2)
            expected.caption("Ожидалось")
            expected.write(check["expected"])
            actual.caption("Получено")
            if result in {MATCHED, MISMATCH}:
                actual.write(check["actual"])
    if case["judge_required"]:
        with st.expander("Критерии для ручной оценки"):
            for criterion in case["judge_required"]:
                st.write(f"• {criterion}")


def show_payload(label, value):
    st.markdown(f"**{label}**")
    if value is None:
        st.caption("Нет данных")
    elif isinstance(value, str):
        st.code(value, language=None)
    else:
        st.json(value, expanded=2)


def show_trace(case, entry, attempt):
    observations = entry["run"].observations if entry and entry["run"] else []
    if entry and entry["error"]:
        st.error(entry["error"])
    hierarchy, inspector = st.columns([1, 1.6], gap="medium")
    spans = list(flatten(step_spans(case, observations)))
    with hierarchy:
        st.markdown("#### Трасса")
        selected = st.radio(
            "Шаг или вызов", range(len(spans)), format_func=lambda i: span_label(*spans[i]),
            label_visibility="collapsed", key=f"span-{case['id']}-{attempt}-{len(observations)}",
        )
    with inspector:
        span = spans[selected][1]
        details, checks = st.tabs(["Инспектор", "Проверки"])
        with details:
            st.markdown(f"#### {span['name']}")
            metadata = [span["kind"]]
            if span["ms"] is not None:
                metadata.append(f"{span['ms']:g} мс")
            if "http" in span:
                metadata.append(f"HTTP {span['http']}")
            st.caption(" · ".join(metadata))
            if span.get("id"):
                st.caption(f"Run ID · {span['id']}")
            if span.get("error"):
                with st.expander("Ошибка"):
                    st.code(str(span["error"]), language=None)
            if span.get("note"):
                st.info(span["note"])
            show_payload("Вход", span["input"])
            show_payload("Выход", span["output"])
        with checks:
            show_checks(case, observations)


def show_turn(item):
    if item["kind"] == "user":
        with st.chat_message("user"):
            st.text(item["input"])
    else:
        st.caption(f"{STEP_KIND[item['kind']]} · {item['input']}")
    with st.chat_message("assistant"):
        if item.get("answer"):
            st.write(item["answer"])
        if item.get("question"):
            st.write(item["question"])
        elif item.get("note"):
            st.caption(item["note"])
        if "api" in item:
            result = item["api"]
            response = result["body"]
            body = item.get("result", response)
            if result["http"] >= 400:
                st.error(f"HTTP {result['http']} · {body.get('detail', '')}")
            elif "sources" in body:
                if not body["sources"]:
                    st.write("Подходящих материалов не найдено.")
                for source in body["sources"]:
                    with st.expander(f"{source['title']} · {source['id']}"):
                        st.text(source["body"])
            elif "lessons" in body:
                st.json(body["lessons"], expanded=1)
            elif "preview" in body:
                st.write({"pending": "Предпросмотр открыт.", "confirmed": "Подтверждено.",
                          "cancelled": "Подтверждение отменено.", "expired": "Срок предпросмотра истёк."}[body["status"]])
                preview = body["preview"]
                if preview.get("deadline_origin") == "teacher":
                    st.caption(f"Срок указан преподавателем · {preview['due_at']}")
                if item["kind"] == "user" and body["status"] != "pending" and "body" in preview:
                    with st.expander("Сохранённый черновик"):
                        st.text(preview["body"])
            elif response.get("action") and not item.get("question"):
                st.caption(f"Распознано · {response['action']}")


def show_dialogue(run, key):
    st.caption(f"Thread ID · {run.thread_id}")
    for item in run.observations:
        show_turn(item)
    step = run.next_step
    pending = [approval for approval in run.previews.values() if approval["status"] == "pending"]
    if pending:
        st.markdown("#### Требуется решение преподавателя")
        for approval in pending:
            approval_id = approval["approval_id"]
            preview = approval["preview"]
            with st.container(border=True):
                if approval["action"] == "draft":
                    st.markdown(f"**Черновик · версия {preview.get('draft_version', 1)}**")
                    st.text(preview["title"])
                    st.text(preview["body"])
                    if preview.get("event_date"):
                        st.caption(f"Дата события · {preview['event_date']}")
                    if preview.get("due_at"):
                        st.caption(f"Срок сдачи · {preview['due_at']}")
                    elif preview["kind"] == "assignment":
                        st.info("Укажите срок сдачи в следующей реплике, чтобы подтвердить задание.")
                    label = "Опубликовать в тестовую БД"
                else:
                    st.markdown(f"**Предварительная оценка · {preview['points']}/{preview['max_points']}**")
                    st.json(preview, expanded=2)
                    label = "Сохранить оценку"
                approve, cancel = st.columns(2)
                if approve.button(label, type="primary", disabled=not approval["can_confirm"], key=f"yes-{approval_id}"):
                    run.decide(approval_id, approve=True)
                    run.consume_events()
                    st.rerun()
                if cancel.button("Отменить предпросмотр", key=f"no-{approval_id}"):
                    run.decide(approval_id, approve=False)
                    run.consume_events()
                    st.rerun()

    if step and step["kind"] == "ui":
        st.info("Сценарий ждёт решения в предпросмотре." if pending else "Для этого шага предпросмотр недоступен.")
        if pending:
            return
    scripted = step is not None and step["kind"] == "user"
    with st.form(f"turn-{key}-{len(run.observations)}"):
        text = st.text_area("Следующая реплика" if scripted else "Сообщение", value=step["value"] if scripted else "",
                            max_chars=2000, height=90)
        submitted = st.form_submit_button("Отправить реплику")
    if submitted and text.strip():
        if scripted:
            run.advance(text.strip())
            run.consume_events()
        else:
            run.chat(text.strip())
        st.rerun()


def case_label(case, history):
    runs = history.get(case["id"], [])
    status = "ожидает"
    if runs:
        entry = runs[0]
        run = entry["run"]
        if entry["error"]:
            status = "ошибка"
        elif any(approval["can_confirm"] for approval in run.previews.values()):
            status = "ждёт подтверждения"
        elif run.next_step:
            status = "в диалоге"
        else:
            status = f"прогонов {len(runs)}"
    return f"{case['id']} · {case['title']} · {status}"


st.set_page_config(page_title="Lectra AI · Трассировка", layout="wide")
suite = load_suite()
clock = datetime.fromisoformat(suite["clock"])
if "seed" not in st.session_state or "history" not in st.session_state:
    random_sample()
elif any("run" not in entry for entries in st.session_state.history.values() for entry in entries):
    set_seed(st.session_state.seed)

st.title("Трассировка Lectra AI")
st.caption(f"{suite['model']} · Локальный шлюз {LOCAL_MODEL} · {clock:%d.%m.%Y %H:%M} ({suite['timezone']})")
cases = sample_cases(suite, st.session_state.seed)
history = st.session_state.history
with st.sidebar:
    st.header("Сценарии")
    case_id = st.radio(
        "Три easy и три medium",
        [case["id"] for case in cases],
        format_func=lambda cid: case_label(next(case for case in cases if case["id"] == cid), history),
        key=f"case-{st.session_state.seed}",
    )
    with st.expander("Выборка"):
        with st.form("sampling"):
            st.number_input("Seed", min_value=0, max_value=2**32 - 1, step=1, key="seed_input")
            st.form_submit_button("Выбрать по seed", on_click=apply_sample)
        st.button("Новая случайная выборка", on_click=random_sample)

case = next(item for item in cases if item["id"] == case_id)
actions = st.columns([1, 1, 3])
if actions[0].button("Начать диалог", type="primary", key=f"run-{case_id}"):
    run_cases([case], clock, replay=False)
    st.rerun()
if actions[1].button("Прогнать 6 сценариев"):
    run_cases(cases, clock, replay=True)
    st.rerun()

totals = Counter(
    check["result"] for item in cases if history.get(item["id"])
    if history[item["id"]][0]["run"]
    for check in checks_for(item, history[item["id"]][0]["run"].observations)
)
summary = st.columns(4)
summary[0].metric("Начато", f"{len(history)}/6")
summary[1].metric(MATCHED, totals[MATCHED])
summary[2].metric(MISMATCH, totals[MISMATCH])
summary[3].metric(UNAVAILABLE, totals[UNAVAILABLE])

st.subheader(case["title"], anchor=False)
st.caption(f"{case_id} · {case['difficulty']} · Фикстура {case['fixture']}")
entries = history.get(case_id, [])
entry = None
attempt = 0
if entries:
    attempt = st.selectbox(
        "Прогон", range(len(entries)),
        format_func=lambda i: (
            f"#{len(entries) - i} · {entries[i]['time']:%H:%M:%S} · "
            f"{(entries[i]['run'].elapsed_ms if entries[i]['run'] else entries[i]['ms']):.0f} мс"
        ),
        key=f"attempt-{case_id}-{len(entries)}",
    )
    entry = entries[attempt]
dialogue, traces = st.tabs(["Диалог", "Трасса и проверки"])
with dialogue:
    if entry and entry["run"]:
        show_dialogue(entry["run"], f"{case_id}-{len(entries) - attempt}")
    else:
        st.caption("Начните диалог, чтобы отправлять реплики и проверять предпросмотр.")
with traces:
    show_trace(case, entry, len(entries) - attempt)
