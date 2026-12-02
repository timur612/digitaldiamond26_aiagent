import type { Action, DraftKind, Lesson } from "./types";

export const lessonTabs = [
  { id: "plan", label: "План" },
  { id: "assignment", label: "Задание" },
  { id: "presentation", label: "Презентация" },
  { id: "review", label: "Проверка работ" },
] as const;

export type LessonTab = typeof lessonTabs[number]["id"];

export const lessonActions: Partial<Record<Action, LessonTab>> = {
  prepare: "plan", assignment: "assignment", presentation: "presentation", review: "review",
};

export function draftTab(kind?: DraftKind | "review"): LessonTab {
  return kind === "assignment" || kind === "presentation" || kind === "review" ? kind : "plan";
}

export function lessonUrl(lesson: Pick<Lesson, "id" | "course_id" | "group_id">, tab: LessonTab = "plan", draft?: string) {
  const query = new URLSearchParams({ course: lesson.course_id, group: lesson.group_id, lesson: lesson.id, tab });
  if (draft) query.set("draft", draft);
  return `/courses?${query}`;
}
