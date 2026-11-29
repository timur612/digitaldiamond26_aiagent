import type { Artifact, Lesson, LessonAnswer, Scope, Source, Teacher, ToolCall } from "./types";

const API = "/api/lectra";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export type AgentRequest =
  | { action: "schedule"; start: string; end: string; scope?: Scope }
  | { action: "retrieval"; scope: Scope; query: string; kind?: Source["kind"]; limit?: number }
  | { action: "draft"; scope: Scope; kind: "lecture" | "assignment"; title: string; instructions: string; lesson_id?: string }
  | { action: "review"; scope: Scope; assignment_id: string; submission_ref: string; submission: string };

export interface Approval {
  approval_id: string;
  action: "draft" | "review";
  status: Artifact["status"];
  can_confirm: boolean;
  preview: {
    title?: string;
    kind?: Artifact["kind"];
    body?: string;
    due_at?: string | null;
    assignment_title?: string;
    points?: number;
    max_points?: number;
    criteria?: Artifact["criteria"];
  };
}

export interface RetrievalPayload {
  status: "ok" | "no_evidence" | "unavailable";
  sources: Source[];
}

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

type AgentEvent<T> =
  | { type: "tool"; tool: ToolCall }
  | { type: "result"; result: T }
  | { type: "error"; message: string };

async function readEvents<T>(response: Response, onTool?: (tool: ToolCall) => void): Promise<T> {
  if (!response.body) throw new ApiError(502, "События агента недоступны");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let final: T | undefined;

  function consume(record: string) {
    const data = record.split(/\r?\n/).filter(line => line.startsWith("data:")).map(line => line.slice(5).trimStart()).join("\n");
    if (!data || data === "[DONE]") return;
    const event = JSON.parse(data) as AgentEvent<T>;
    if (event.type === "tool") onTool?.(event.tool);
    if (event.type === "result") final = event.result;
    if (event.type === "error") throw new ApiError(502, event.message);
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
  path: string, body?: object, signal?: AbortSignal, onTool?: (tool: ToolCall) => void,
): Promise<T> {
  const response = await fetch(`${API}${path}`, {
    method: body ? "POST" : "GET",
    headers: { ...(body && { "Content-Type": "application/json" }), Accept: onTool ? "application/json, text/event-stream" : "application/json" },
    body: body && JSON.stringify(body),
    cache: "no-store",
    signal,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => null) as { detail?: string | { msg: string }[] } | null;
    const detail = error?.detail;
    throw new ApiError(response.status, typeof detail === "string" ? detail : detail?.map(item => item.msg).join(". ") || "Не удалось выполнить запрос");
  }
  if (response.status === 204) return undefined as T;
  if (response.headers.get("content-type")?.includes("text/event-stream")) return readEvents<T>(response, onTool);
  return response.json() as Promise<T>;
}

export const api = {
  me: (signal?: AbortSignal) => request<Teacher>("/me", undefined, signal),
  login: (username: string, password: string) => request("/auth/login", { username, password }),
  demo: (signal?: AbortSignal) => request("/auth/demo", {}, signal),
  logout: () => request<void>("/auth/logout", {}),
  schedule: (start: string, end: string, signal?: AbortSignal) =>
    request<{ lessons: Lesson[] }>("/agent", { action: "schedule", start, end }, signal),
  search: (scope: Scope, query: string, signal?: AbortSignal, kind?: Source["kind"]) =>
    request<RetrievalPayload>("/agent", { action: "retrieval", scope, query, kind }, signal),
  source: (id: string, signal?: AbortSignal) => request<Source>(`/sources/${encodeURIComponent(id)}`, undefined, signal),
  run: (payload: AgentRequest, signal: AbortSignal, onTool: (tool: ToolCall) => void) =>
    request<AgentPayload>("/agent", payload, signal, onTool),
  conversation: (approvalId: string | undefined, signal: AbortSignal) =>
    request<{ thread_id: string }>("/conversations", { approval_id: approvalId }, signal),
  turn: (thread: string, text: string, signal: AbortSignal, onTool: (tool: ToolCall) => void) =>
    request<ConversationResponse>(`/conversations/${thread}/turns`, { text }, signal, onTool),
  decide: (id: string, confirm: boolean) =>
    request<Approval>(`/approvals/${id}/${confirm ? "confirm" : "cancel"}`, {}),
};

export function errorText(error: unknown) {
  if (error instanceof ApiError && error.status === 401) return "Сессия истекла. Войдите снова через настройки.";
  return error instanceof Error ? error.message : "Не удалось выполнить запрос";
}
