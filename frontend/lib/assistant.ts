import { api, type AgentPayload, type AgentProgressEvent, type AgentRequest, type Approval } from "./api";
import { clockTime, formatDay, lessonTime, minutes, shiftDay, weekStart } from "./dates";
import type { Action, AgentResponse, Artifact, Attachment, ChatSession, Course, Lesson, LessonAnswer, Source, ToolCall } from "./types";
import { scopeOf } from "./utils";

export const actions: Record<Action, string> = {
  schedule: "Что у меня сегодня?",
  prepare: "Подготовить занятие",
  materials: "Найти материалы",
  presentation: "Создать презентацию",
  assignment: "Составить домашнее задание",
  announcement: "Подготовить объявление",
  review: "Проверить работу студента",
};

export interface AgentProgress {
  searches: string[];
  text: string;
}

export const initialProgress: AgentProgress = { searches: [], text: "" };

export function updateProgress(progress: AgentProgress, event: AgentProgressEvent): AgentProgress {
  if (event.type === "preview") return { ...progress, text: event.text };
  const searches = event.active ? [...progress.searches, event.id] : progress.searches.filter(id => id !== event.id);
  return { ...progress, searches };
}

export function makePrompt(action: Action, lesson?: Lesson) {
  if (action === "schedule") return actions.schedule;
  if (!lesson) return `${actions[action]}.`;
  const context = `по теме «${lesson.title}» для группы ${lesson.study_group} по дисциплине «${lesson.course}»`;
  if (action === "review") return `Проверь работу студента ${context}.`;
  return `${actions[action]} ${context}.`;
}

const toolLabels = {
  get_schedule: "Поиск расписания",
  search_course: "Поиск материалов",
  prepare_draft: "Подготовка черновика",
  prepare_review: "Проверка работы",
  conversation: "Запрос к ассистенту",
  format_answer: "Формирование ответа",
} as const;

export function tool(name: keyof typeof toolLabels, status: ToolCall["status"]): ToolCall {
  return { name, label: toolLabels[name], status };
}

export function toArtifact(result: Approval, previousKind?: Artifact["kind"]): Artifact {
  const { preview } = result;
  return {
    id: result.approval_id, status: result.status, canConfirm: result.can_confirm,
    kind: previousKind === "presentation" ? previousKind : preview.kind ?? "review",
    title: preview.title ?? preview.assignment_title ?? "Отзыв о работе",
    body: preview.body, slides: preview.slides, dueAt: preview.due_at, points: preview.points,
    maxPoints: preview.max_points, criteria: preview.criteria,
  };
}

function isLessonAnswer(payload: AgentPayload): payload is LessonAnswer {
  return "answer" in payload && typeof payload.answer === "string"
    && typeof payload.group === "string" && typeof payload.subject === "string"
    && typeof payload.topic === "string" && typeof payload.room === "string"
    && /^\d{2}:\d{2}/.test(payload.time) && Number.isFinite(payload.duration);
}

export function formatPayload(
  payload: AgentPayload, day: string, scope?: Course, action?: Action,
): AgentResponse {
  if (isLessonAnswer(payload)) {
    return {
      text: payload.answer,
      lessons: [{
        id: `${payload.group}-${payload.time}`, course_id: scope?.course_id ?? payload.subject, course: payload.subject,
        group_id: scope?.group_id ?? payload.group, study_group: payload.group, day, start_time: payload.time,
        end_time: clockTime(minutes(payload.time) + payload.duration), title: payload.topic, room: payload.room, kind: "",
      }],
    };
  }
  if ("lessons" in payload) {
    const lessons = payload.lessons;
    let text = "На выбранный период занятий нет.";
    if (lessons.length === 1) {
      const [lesson] = lessons;
      text = `**${lesson.study_group}** · ${lesson.course}, «${lesson.title}». Занятие пройдёт ${formatDay(lesson.day, { day: "numeric", month: "long" })} в **${lessonTime(lesson)}**, аудитория **${lesson.room}**.`;
    } else if (lessons.length > 1) {
      text = `В расписании **${lessons.length}** ${new Intl.PluralRules("ru").select(lessons.length) === "few" ? "занятия" : "занятий"}.`;
    }
    return { text, lessons };
  }
  if ("sources" in payload) {
    if (payload.status === "unavailable") return { text: "Поиск по материалам курса временно недоступен." };
    return {
      text: payload.sources.length
        ? payload.sources.map(source => `**${source.title}**\n\n${source.body}`).join("\n\n")
        : "В материалах курса не нашлось совпадений. Попробуйте уточнить тему или название.",
      sources: payload.sources,
    };
  }
  if ("courses" in payload) {
    return { text: payload.courses.map(course => `${course.name} · ${course.groups.map(group => group.name).join(", ")}`).join("\n\n")
      || "У вас пока нет доступных дисциплин." };
  }
  if (!("preview" in payload)) throw new Error("Ответ агента содержит неполные данные занятия.");
  const artifact = toArtifact(payload, action === "presentation" ? "presentation" : undefined);
  const text = artifact.kind === "presentation"
    ? "Слайды готовы. Их можно редактировать и скачать в PPTX из черновиков."
    : artifact.kind === "review" ? "Подготовила оценку по критериям задания." : "Черновик готов к просмотру.";
  return { text, artifact };
}

function scheduleRequest(text: string, day: string, teaching: Course[]): AgentRequest | undefined {
  if (/подготов|созда|состав|найди|проверь/i.test(text)) return;
  const match = /расписани|аудитори|во сколько|какие (?:у меня )?(?:пары|занятия)|что у меня|что (?:за занятие|завтра|сегодня)|ближайш/i.test(text);
  if (!match) return;
  const matched = teaching.filter(pair => text.toLowerCase().includes(pair.study_group.toLowerCase())
    || text.toLowerCase().includes(pair.course.toLowerCase()));
  if (/\p{L}{2,5}-\d{1,4}/u.test(text) && !matched.length) return;
  const selected = matched.length === 1 ? matched[0] : undefined;
  let start = /завтра/i.test(text) ? shiftDay(day, 1) : day;
  let end = /ближайш/i.test(text) ? shiftDay(start, 13) : start;
  if (/недел/i.test(text)) {
    start = weekStart(/следующ/i.test(text) ? shiftDay(day, 7) : day);
    end = shiftDay(start, 6);
  }
  const date = text.match(/\b(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?\b/);
  if (date) {
    const explicit = `${date[3] ?? day.slice(0, 4)}-${date[2].padStart(2, "0")}-${date[1].padStart(2, "0")}`;
    if (!Number.isFinite(Date.parse(explicit)) || shiftDay(explicit, 0) !== explicit) return;
    start = end = explicit;
  }
  return { action: "schedule", start, end, scope: selected && scopeOf(selected) };
}

export interface AgentInput {
  text: string;
  action?: Action;
  day: string;
  teaching: Course[];
  scope?: Course;
  session: ChatSession;
  files: Attachment[];
  assignment?: Source;
}

export async function sendToAgent(
  input: AgentInput, signal: AbortSignal, onTool: (call: ToolCall) => void, onThread: (id: string) => void,
  onProgress: (event: AgentProgressEvent) => void,
): Promise<{ response: AgentResponse; approvalId?: string }> {
  const { text, action, day, teaching, session, files, assignment } = input;
  const lesson = session.lesson;
  const scope = lesson ?? input.scope;
  const attachments = files.map(file => `Файл «${file.name}»:\n${file.content}`).join("\n\n");
  const context = lesson
    ? `${lesson.course}, ${lesson.study_group}, тема «${lesson.title}», ${lesson.day} ${lessonTime(lesson)}, аудитория ${lesson.room}`
    : scope ? `${scope.course}, ${scope.study_group}` : "";
  const fullText = [text, context && `Контекст: ${context}.`, attachments].filter(Boolean).join("\n\n");
  let request = action === "schedule" ? scheduleRequest(text, day, teaching) : undefined;

  if (scope && action === "materials") {
    const requirements = /требовани|домашн|что сдавать/i.test(text);
    request = { action: "retrieval", scope: scopeOf(scope), query: (lesson?.title ?? text).slice(0, 200),
      instructions: fullText.slice(0, 16000), lesson_id: lesson?.id, kind: requirements ? "assignment" : undefined };
  }
  if (scope && (action === "prepare" || action === "presentation" || action === "assignment" || action === "announcement")) {
    const guidance = action === "presentation" ? "Для каждого слайда укажи заголовок и содержание."
      : action === "prepare" ? "Составь план занятия. Включи цели, разбивку по времени и практические примеры."
        : action === "announcement" ? "Напиши краткое объявление для группы."
        : "Составь формулировку задания и ожидаемый формат сдачи.";
    request = {
      action: "draft", scope: scopeOf(scope), kind: action === "prepare" ? "lecture" : action,
      lesson_id: action !== "announcement" ? lesson?.id : undefined,
      plan_minutes: action === "prepare" && !lesson ? 90 : undefined,
      event_date: action === "announcement" ? lesson?.day : undefined,
      title: (lesson ? `${actions[action]} · ${lesson.title}` : text).slice(0, 200),
      instructions: [fullText, guidance].join("\n\n"),
    };
  }
  if (scope && action === "review" && assignment && files.length) {
    request = {
      action: "review", scope: scopeOf(scope), assignment_id: assignment.id,
      lesson_id: lesson?.id, submission_name: files[0].name.slice(0, 200),
      submission_ref: files[0].name.slice(0, 100), submission: attachments,
    };
  }
  const toolNames = { schedule: "get_schedule", retrieval: "search_course", draft: "prepare_draft", review: "prepare_review" } as const;
  const name = request ? toolNames[request.action] : "conversation";
  const calls = new Map<string, ToolCall>();
  function update(call: ToolCall) {
    calls.set(call.name, call);
    onTool(call);
  }
  const handlers = { onTool: update, onProgress };
  update(tool(name, "running"));

  try {
    let response: AgentResponse;
    let approvalId: string | undefined;
    if (request) {
      if (files.length && (request.action === "schedule" || request.action === "retrieval")) {
        throw new Error("Для поиска по расписанию и материалам удалите вложения.");
      }
      if ((request.action === "draft" && request.instructions.length > 16000) || (request.action === "review" && request.submission.length > 16000)) {
        throw new Error("Сократите текст запроса и вложений до 16 000 символов.");
      }
      const payload = await api.run(request, signal, handlers);
      response = formatPayload(payload, day, scope, action);
      response.modelUsed = request.action === "draft" || request.action === "review";
      approvalId = response.artifact?.kind !== "review" ? response.artifact?.id : undefined;
    } else {
      if (fullText.length > 2000) throw new Error("Для свободного диалога доступно до 2 000 символов вместе с вложениями.");
      const thread = session.threadId ?? (await api.conversation(session.approvalId, signal)).thread_id;
      onThread(thread);
      const turn = await api.turn(thread, fullText, signal, handlers);
      response = turn.result ? formatPayload(turn.result, day, scope) : { text: "" };
      response.text = [turn.answer || response.text, turn.question || (!turn.result && turn.note)].filter(Boolean).join("\n\n")
        || "Уточните запрос или выберите действие.";
      if (turn.result && turn.action && turn.action in toolNames) {
        const status = "sources" in turn.result && turn.result.status === "unavailable" ? "error" : "success";
        update(tool(toolNames[turn.action as keyof typeof toolNames], status));
      }
      response.modelUsed = true;
    }
    update(tool(name, "success"));
    update(tool("format_answer", "success"));
    return { response: { ...response, tools: [...calls.values()] }, approvalId };
  } catch (error) {
    if (!signal.aborted) update(tool(name, "error"));
    throw error;
  }
}
