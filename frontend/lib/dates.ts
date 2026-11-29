import type { Lesson } from "./types";

export const DEMO_CLOCK = "2026-12-02T08:00:00+09:00";
export const TIME_ZONE = "Asia/Yakutsk";

export function anchorDay(demo: boolean, now?: string) {
  const date = now ? new Date(now) : demo ? new Date(DEMO_CLOCK) : new Date();
  return new Intl.DateTimeFormat("en-CA", { timeZone: TIME_ZONE }).format(date);
}

function asDate(day: string) {
  return new Date(`${day}T00:00:00Z`);
}

export function shiftDay(day: string, offset: number) {
  const date = asDate(day);
  date.setUTCDate(date.getUTCDate() + offset);
  return date.toISOString().slice(0, 10);
}

export function weekStart(day: string) {
  return shiftDay(day, -((asDate(day).getUTCDay() + 6) % 7));
}

export function formatDay(day: string, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat("ru-RU", { ...options, timeZone: "UTC" }).format(asDate(day));
}

export function capitalize(text: string) {
  return text.charAt(0).toLocaleUpperCase("ru-RU") + text.slice(1);
}

export function formatLongDay(day: string) {
  return capitalize(formatDay(day, { weekday: "long", day: "numeric", month: "long", year: "numeric" }).replace(/\s*г\.$/, ""));
}

export function rangeLabel(start: string, end: string) {
  const day = { day: "numeric" } as const;
  const full = { day: "numeric", month: "long" } as const;
  if (start === end) return formatDay(start, { ...full, year: "numeric" });
  const first = formatDay(start, start.slice(0, 7) === end.slice(0, 7) ? day : full);
  return `${first} – ${formatDay(end, { ...full, year: "numeric" })}`;
}

export function minutes(time: string) {
  const [hours, mins] = time.split(":").map(Number);
  return hours * 60 + mins;
}

export function clockTime(value: number) {
  return `${String(Math.floor(value / 60)).padStart(2, "0")}:${String(value % 60).padStart(2, "0")}`;
}

export function lessonDuration(lesson: Lesson) {
  return minutes(lesson.end_time) - minutes(lesson.start_time);
}

export function lessonTime(lesson: Lesson) {
  return `${lesson.start_time.slice(0, 5)}–${lesson.end_time.slice(0, 5)}`;
}

export function lessonKind(kind: string) {
  if (kind === "практика") return "Практическое занятие";
  return capitalize(kind);
}
