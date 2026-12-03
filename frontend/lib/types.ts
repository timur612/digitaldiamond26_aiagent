export interface Scope {
  course_id: string;
  group_id: string;
}

export interface Course extends Scope {
  course: string;
  study_group: string;
}

export interface Teacher {
  username: string;
  now?: string;
  teaching: Course[];
  demo: boolean;
}

export interface Lesson extends Course {
  id: string;
  day: string;
  start_time: string;
  end_time: string;
  title: string;
  kind: string;
  room: string;
}

export interface Source {
  id: string;
  citation_id?: string;
  chunk_id?: number | null;
  title: string;
  kind: "lecture" | "assignment";
  body: string;
  fragment?: string | null;
  document_version?: number | null;
  relative_path?: string | null;
  pages?: number[];
  headings?: string[];
  due_at?: string | null;
  score?: number;
  url?: string;
}

export type SourceLink = Pick<Source, "id" | "citation_id" | "chunk_id" | "title" | "pages" | "headings" | "url">;
export type DraftKind = "lecture" | "assignment" | "announcement" | "presentation";
export interface Slide { title: string; body: string; }
export interface LessonStage extends Slide { minutes: number; }
export interface LessonPlan { goals: string; stages: LessonStage[]; homework?: string | null; }

export interface ToolCall {
  name: string;
  label: string;
  status: "waiting" | "running" | "success" | "error";
}

export interface Artifact {
  id: string;
  title: string;
  kind: DraftKind | "review";
  body?: string;
  slides?: Slide[];
  status: "pending" | "confirmed" | "cancelled" | "expired";
  dueAt?: string | null;
  canConfirm: boolean;
  points?: number;
  maxPoints?: number;
  criteria?: Record<string, { points: number; max_points: number; feedback: string }>;
}

export interface LessonAnswer {
  group: string;
  subject: string;
  topic: string;
  time: string;
  room: string;
  duration: number;
  answer: string;
}

export interface AgentResponse {
  text: string;
  lessons?: Lesson[];
  sources?: Source[];
  tools?: ToolCall[];
  artifact?: Artifact;
  modelUsed?: boolean;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  text: string;
  files?: string[];
  result?: AgentResponse;
  stopped?: boolean;
}

export interface ChatSession {
  id: string;
  title: string;
  updatedAt: number;
  messages: Message[];
  lesson?: Lesson;
  threadId?: string;
  threadIds?: string[];
  approvalId?: string;
}

export interface Attachment {
  name: string;
  content: string;
}

export type Action = "schedule" | "prepare" | "materials" | "presentation" | "assignment" | "announcement" | "review";
