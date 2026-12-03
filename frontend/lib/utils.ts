import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";
import type { Course, SourceLink } from "./types";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

export function downloadBlob(file: Blob, filename: string) {
  const url = URL.createObjectURL(file);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function courseTone(id: string) {
  if (id === "mock-db" || id === "demo-db") return "indigo";
  if (id === "mock-da" || id === "demo-da") return "teal";
  const tones = ["indigo", "teal", "amber", "rose"];
  const sum = Array.from(id).reduce((total, char) => total * 31 + char.charCodeAt(0) >>> 0, 0);
  return tones[sum % tones.length];
}

export function scopeOf(course: Course) {
  return { course_id: course.course_id, group_id: course.group_id };
}

export function citationId(source: SourceLink) {
  return source.citation_id ?? (source.chunk_id ? `chunk-${source.chunk_id}` : source.id);
}

export function teacherName(username: string) {
  return { "mock-alina": "Алина", "mock-boris": "Борис" }[username] ?? username;
}
