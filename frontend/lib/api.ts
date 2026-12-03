import type { Artifact, DraftKind, Lesson, LessonAnswer, LessonPlan, Scope, Slide, Source, SourceLink, Teacher, ToolCall } from "./types";

const API = "/api/lectra";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export type AgentRequest =
  | { action: "schedule"; start: string; end: string; scope?: Scope }
  | { action: "retrieval"; scope: Scope; query: string; instructions?: string; lesson_id?: string; kind?: Source["kind"]; limit?: number }
  | { action: "draft"; scope: Scope; kind: DraftKind; title: string; instructions: string; lesson_id?: string; event_date?: string; plan_minutes?: number }
  | { action: "review"; scope: Scope; assignment_id: string; submission_ref: string; submission: string; lesson_id?: string; submission_name?: string };

export interface Approval {
  approval_id: string;
  action: "draft" | "review";
  status: Artifact["status"];
  scope: Scope;
  lesson_id?: string;
  can_confirm: boolean;
  preview: {
    title?: string;
    kind?: Artifact["kind"];
    body?: string;
    draft_id?: string;
    draft_version?: number;
    due_at?: string | null;
    event_date?: string | null;
    rubric?: Record<string, number> | null;
    lesson_plan?: LessonPlan;
    slides?: Slide[];
    sources?: SourceLink[];
    evidence_chunk_ids?: number[];
    assignment_title?: string;
    submission_name?: string;
    submission_ref?: string;
    points?: number;
    max_points?: number;
    criteria?: Artifact["criteria"];
  };
}

export interface LessonAssignment { id: string; title: string; due_at?: string | null; lesson_id?: string | null; }

export type DraftEdits = Pick<Approval["preview"], "title" | "body" | "due_at" | "event_date" | "rubric" | "lesson_plan" | "slides">;
export type ExportStatus = "idle" | "pending" | "running" | "succeeded" | "failed";

export interface RetrievalPayload {
  status: "ok" | "no_evidence" | "unavailable";
  sources: Source[];
}

export interface MaterialMetadata extends Scope {
  shared?: boolean;
  id: string;
  title: string;
  type: string;
  education_level: "spo" | "bachelor" | "master";
  language: string;
  topic_tags: string[];
  access: "teacher_only_pending_review" | "draft_teacher_review";
  lecture?: number;
  seminar?: number;
  taught_on?: string;
  program_code?: string;
  program_profile?: string;
  semester?: number;
  notes?: string;
  source_family_id?: string;
  derived_from?: string;
  authority?: string;
  url?: string;
}

export interface Material {
  id: string;
  group_id: string | null;
  citation_id: string | null;
  title: string;
  filename: string | null;
  format: string;
  version: number;
  taught_on: string | null;
  index_status: "indexed" | "pending" | "searchable" | "no_text";
  manifest: Partial<Omit<MaterialMetadata, "group_id" | "shared">> & { path?: string; group?: string | null };
}

export type LessonFields = Pick<Lesson, "day" | "start_time" | "end_time" | "title" | "kind" | "room">;

export type AgentPayload = { lessons: Lesson[] }
  | { courses: { id: string; name: string; groups: { id: string; name: string }[] }[] }
  | RetrievalPayload | Approval | LessonAnswer;

export interface ConversationResponse {
  action?: string;
  workflow?: string;
  answer?: string;
  question?: string;
  note?: string;
  result?: AgentPayload;
}

export type AgentProgressEvent =
  | { type: "search"; id: string; active: boolean }
  | { type: "preview"; text: string };

interface StreamHandlers {
  onTool?: (tool: ToolCall) => void;
  onProgress?: (event: AgentProgressEvent) => void;
}

type AgentEvent<T> = AgentProgressEvent
  | { type: "tool"; tool: ToolCall }
  | { type: "result"; result: T }
  | { type: "error"; status?: number; message: string };

async function readEvents<T>(response: Response, handlers?: StreamHandlers): Promise<T> {
  if (!response.body) throw new ApiError(502, "События агента недоступны");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let final: T | undefined;

  function consume(record: string) {
    const data = record.split(/\r?\n/).filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
    if (!data || data === "[DONE]") return;
    const event = JSON.parse(data) as AgentEvent<T>;
    if (event.type === "tool") handlers?.onTool?.(event.tool);
    if (event.type === "search" || event.type === "preview") handlers?.onProgress?.(event);
    if (event.type === "result") final = event.result;
    if (event.type === "error") throw new ApiError(event.status ?? 502, event.message);
  }

  try {
    while (true) {
      const chunk = await reader.read();
      if (chunk.done) break;
      buffer += chunk.value;
      const records = buffer.split(/\r?\n\r?\n/);
      buffer = records.pop() ?? "";
      records.forEach(consume);
    }
    if (buffer.trim()) consume(buffer);
  } finally {
    await reader.cancel().catch(() => undefined);
  }
  if (final === undefined) throw new ApiError(502, "Агент завершил поток без ответа");
  return final;
}

async function request<T>(
  path: string, body?: object, signal?: AbortSignal, handlers?: StreamHandlers, method = body ? "POST" : "GET",
): Promise<T> {
  const multipart = body instanceof FormData;
  const response = await fetch(`${API}${path}`, {
    method,
    headers: { ...(body && !multipart && { "Content-Type": "application/json" }), Accept: handlers ? "text/event-stream, application/json" : "application/json" },
    body: multipart ? body : body && JSON.stringify(body),
    cache: "no-store",
    signal,
  });
  if (!response.ok) throw await responseError(response);
  if (response.status === 204) return undefined as T;
  if (response.headers.get("content-type")?.includes("text/event-stream")) return readEvents<T>(response, handlers);
  return response.json() as Promise<T>;
}

async function responseError(response: Response) {
  const error = await response.json().catch(() => null) as { detail?: string | { msg: string }[] } | null;
  const detail = error?.detail;
  return new ApiError(response.status, typeof detail === "string" ? detail : detail?.map(item => item.msg).join(". ") || "Не удалось выполнить запрос");
}

function scopeQuery(scope: Scope) {
  return new URLSearchParams({ course_id: scope.course_id, group_id: scope.group_id });
}

async function materialDownload(scope: Scope, id: string, action: "calendar" | "download") {
  const response = await fetch(`${API}/materials/${encodeURIComponent(id)}/${action}?${scopeQuery(scope)}`, { cache: "no-store" });
  if (!response.ok) throw await responseError(response);
  return response.blob();
}

async function docxDownload(path: string) {
  const response = await fetch(`${API}${path}`, { cache: "no-store" });
  if (!response.ok) throw await responseError(response);
  const name = response.headers.get("content-disposition")?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  return { file: await response.blob(), filename: name ? decodeURIComponent(name) : "lectra.docx" };
}

export const api = {
  me: (signal?: AbortSignal) => request<Teacher>("/me", undefined, signal),
  login: (username: string, password: string) => request("/auth/login", { username, password }),
  demo: (signal?: AbortSignal) => request("/auth/demo", {}, signal),
  logout: () => request<void>("/auth/logout", {}),
  schedule: (start: string, end: string, signal?: AbortSignal) =>
    request<{ lessons: Lesson[] }>("/agent", { action: "schedule", start, end }, signal),
  addLesson: (fields: LessonFields, scope: Scope) =>
    request<Lesson>("/lessons", { ...fields, scope: { course_id: scope.course_id, group_id: scope.group_id } }),
  editLesson: (id: string, fields: LessonFields) =>
    request<Lesson>(`/lessons/${encodeURIComponent(id)}`, fields, undefined, undefined, "PATCH"),
  cancelLesson: (id: string) => request<void>(`/lessons/${encodeURIComponent(id)}`, undefined, undefined, undefined, "DELETE"),
  search: (scope: Scope, query: string, signal?: AbortSignal, kind?: Source["kind"]) =>
    request<RetrievalPayload>("/agent", { action: "retrieval", scope, query, kind }, signal),
  source: (id: string, signal?: AbortSignal) => request<Source>(`/sources/${encodeURIComponent(id)}`, undefined, signal),
  materials: (scope: Scope, signal?: AbortSignal) =>
    request<{ materials: Material[]; max_file_mb: number }>(`/materials?${scopeQuery(scope)}`, undefined, signal),
  uploadMaterial: (file: File, metadata: MaterialMetadata) => {
    const body = new FormData();
    body.set("file", file);
    body.set("metadata", JSON.stringify(metadata));
    return request<Material>("/materials", body);
  },
  calendarPlan: (scope: Scope, id: string) => materialDownload(scope, id, "calendar"),
  materialFile: (scope: Scope, id: string) => materialDownload(scope, id, "download"),
  removeMaterial: (scope: Scope, id: string) =>
    request<void>(`/materials/${encodeURIComponent(id)}?${scopeQuery(scope)}`, undefined, undefined, undefined, "DELETE"),
  run: (payload: AgentRequest, signal: AbortSignal, handlers: StreamHandlers) =>
    request<AgentPayload>("/agent", payload, signal, handlers),
  conversation: (approvalId: string | undefined, signal: AbortSignal) =>
    request<{ thread_id: string }>("/conversations", { approval_id: approvalId }, signal),
  removeConversation: (thread: string) =>
    request<void>(`/conversations/${thread}`, undefined, undefined, undefined, "DELETE"),
  turn: (thread: string, text: string, signal: AbortSignal, handlers: StreamHandlers) =>
    request<ConversationResponse>(`/conversations/${thread}/turns`, { text }, signal, handlers),
  decide: (id: string, confirm: boolean) =>
    request<Approval>(`/approvals/${id}/${confirm ? "confirm" : "cancel"}`, {}),
  draft: (id: string, signal?: AbortSignal) => request<Approval>(`/approvals/${id}`, undefined, signal),
  courseLessons: (id: string, signal?: AbortSignal) => request<{ lessons: Lesson[] }>(`/courses/${encodeURIComponent(id)}/lessons`, undefined, signal),
  lessonDrafts: (id: string, signal?: AbortSignal) => request<{ drafts: Approval[] }>(`/lessons/${encodeURIComponent(id)}/drafts`, undefined, signal),
  lessonReviews: (id: string, signal?: AbortSignal) => request<{ assignments: LessonAssignment[]; reviews: Approval[] }>(`/lessons/${encodeURIComponent(id)}/reviews`, undefined, signal),
  attachDraft: (lessonId: string, id: string) => request<Approval>(`/lessons/${encodeURIComponent(lessonId)}/drafts/${id}`, {}),
  removeLessonMaterial: (lessonId: string, id: string) =>
    request<void>(`/lessons/${encodeURIComponent(lessonId)}/drafts/${id}`, undefined, undefined, undefined, "DELETE"),
  generateDraft: (payload: Extract<AgentRequest, { action: "draft" }>, signal: AbortSignal, onProgress: (event: AgentProgressEvent) => void) =>
    request<Approval>("/agent", payload, signal, { onProgress }),
  reviewWork: (payload: Extract<AgentRequest, { action: "review" }>, signal: AbortSignal, onProgress: (event: AgentProgressEvent) => void) =>
    request<Approval>("/agent", payload, signal, { onProgress }),
  versions: (id: string, signal?: AbortSignal) => request<{ drafts: Approval[] }>(`/drafts/${id}/versions`, undefined, signal),
  revise: (id: string, edits: DraftEdits) => request<Approval>(`/approvals/${id}`, edits, undefined, undefined, "PATCH"),
  startExport: (id: string) => request<{ status: ExportStatus }>(`/approvals/${id}/export`, {}),
  exportStatus: (id: string, signal?: AbortSignal) => request<{ status: ExportStatus }>(`/approvals/${id}/export`, undefined, signal),
  exportUrl: (id: string) => `${API}/approvals/${id}/export/download`,
  approvalDocx: (id: string) => docxDownload(`/approvals/${id}/export/docx`),
};

export function errorText(error: unknown) {
  if (error instanceof ApiError && error.status === 401) return "Сессия истекла. Войдите снова через настройки.";
  return error instanceof Error ? error.message : "Не удалось выполнить запрос";
}
