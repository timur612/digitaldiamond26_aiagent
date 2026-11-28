"use client";

import { AlertCircle, BookOpen, CalendarDays, ChevronDown, Clock3, MapPin, Users, X } from "lucide-react";
import { useEffect, useId, useRef, type ComponentProps, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { lessonDuration, lessonKind, lessonTime } from "@/lib/dates";
import type { Lesson } from "@/lib/types";
import { cn, courseTone } from "@/lib/utils";

export function BrandMark({ className }: { className?: string }) {
  return <span className={cn("brand-mark", className)}><BookOpen aria-hidden size={20} strokeWidth={2.1} /></span>;
}

export function IconBox({ tone = "indigo", children, className }: { tone?: string; children: ReactNode; className?: string }) {
  return <span data-tone={tone} className={cn("icon-box", className)} aria-hidden>{children}</span>;
}

export function CourseTag({ lesson }: { lesson: Lesson }) {
  return <span data-tone={courseTone(lesson.course_id)} className="course-tag"><span />{lesson.course}</span>;
}

export function LessonMeta({ lesson, duration }: { lesson: Lesson; duration?: boolean }) {
  return <div className="lesson-meta">
    <span><Users size={15} />{lesson.study_group}</span>
    <span><MapPin size={15} />{lesson.room}</span>
    {duration && <span><Clock3 size={15} />{lessonDuration(lesson)} мин</span>}
  </div>;
}

export function LessonSummary({ lesson }: { lesson: Lesson }) {
  return <div className="lesson-summary" data-tone={courseTone(lesson.course_id)}>
    <div className="lesson-summary-line"><CourseTag lesson={lesson} /><span className="time-text">{lessonTime(lesson)}</span></div>
    <strong>{lesson.title}</strong>
    {lesson.kind && <span className="muted summary-kind">{lessonKind(lesson.kind)}</span>}
    <LessonMeta lesson={lesson} duration />
  </div>;
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("skeleton", className)} aria-hidden />;
}

export function EmptyState({ title, description }: { title: string; description?: string }) {
  return <div className="empty-state">
    <IconBox><CalendarDays size={21} /></IconBox>
    <strong>{title}</strong>
    {description && <p>{description}</p>}
  </div>;
}

export function ErrorState({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="error-state" role="alert">
    <AlertCircle size={18} />
    <span>{message}</span>
    {retry && <Button variant="outline" size="sm" onClick={retry}>Повторить</Button>}
  </div>;
}

export function Select({ className, children, ...props }: ComponentProps<"select">) {
  return <span className={cn("select-wrap", className)}><select {...props}>{children}</select><ChevronDown size={15} aria-hidden /></span>;
}

export function Dialog({ title, onClose, children, side = false }: { title: string; onClose: () => void; children: ReactNode; side?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const element = ref.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return <dialog
    ref={ref} className={cn("dialog", side && "drawer")} aria-labelledby={titleId}
    onCancel={event => { event.preventDefault(); onClose(); }}
    onClick={event => { if (event.target === event.currentTarget) onClose(); }}
  >
    <div className="dialog-inner">
      <header className="dialog-header">
        <h2 id={titleId}>{title}</h2>
        <Button variant="ghost" size="icon" onClick={onClose} aria-label="Закрыть"><X size={19} /></Button>
      </header>
      {children}
    </div>
  </dialog>;
}
