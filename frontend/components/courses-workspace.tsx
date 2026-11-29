"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, errorText, type Approval } from "@/lib/api";
import { formatDay, lessonTime } from "@/lib/dates";
import { draftTab, lessonTabs, lessonUrl } from "@/lib/lesson-navigation";
import type { Lesson, Teacher } from "@/lib/types";
import { cn } from "@/lib/utils";
import { LessonReviews } from "./lesson-reviews";
import { DraftEditor, LessonWorkspace } from "./lesson-workspace";
import { ErrorState, LessonSummary, Select, Skeleton } from "./shared";

export function CoursesWorkspace({ teacher }: { teacher: Teacher }) {
  const router = useRouter();
  const params = useSearchParams();
  const courseParam = params.get("course");
  const requested = params.get("draft");
  const focusedId = courseParam ? null : requested;
  const [focus, setFocus] = useState<{ id: string; draft?: Approval; versions?: Approval[]; error?: string }>();
  const [loaded, setLoaded] = useState<{ course: string; lessons?: Lesson[]; error?: string }>();
  const [revision, retry] = useState(0);
  const focused = focus?.id === focusedId ? focus.draft : undefined;
  const courseOptions = new Map(teacher.teaching.map(pair => [pair.course_id, pair.course]));
  const selectedCourse = courseParam ?? focused?.scope.course_id ?? "";
  const courseId = courseOptions.has(selectedCourse) ? selectedCourse : "";
  const result = loaded?.course === courseId ? loaded : undefined;
  const lessons = result?.lessons ?? [];
  const lessonId = params.get("lesson") ?? focused?.lesson_id ?? "";
  const lesson = lessons.find(item => item.id === lessonId);
  const tab = lessonTabs.find(item => item.id === params.get("tab"))?.id ?? draftTab(focused?.preview.kind);
  const openLegacy = (id: string) => router.replace(`/courses?draft=${encodeURIComponent(id)}`, { scroll: false });

  useEffect(() => {
    if (!focusedId) return;
    const id = focusedId;
    const controller = new AbortController();
    async function load() {
      try {
        const draft = await api.draft(id, controller.signal);
        const versions = draft.preview.kind === "announcement" && draft.preview.draft_id
          ? (await api.versions(draft.preview.draft_id, controller.signal)).drafts : undefined;
        if (!controller.signal.aborted) setFocus({ id, draft, versions });
      } catch (reason) {
        if (!controller.signal.aborted) setFocus({ id, error: errorText(reason) });
      }
    }
    void load();
    return () => controller.abort();
  }, [focusedId, revision]);

  useEffect(() => {
    if (!courseId) return;
    const controller = new AbortController();
    api.courseLessons(courseId, controller.signal).then(
      result => { if (!controller.signal.aborted) setLoaded({ course: courseId, lessons: result.lessons }); },
      reason => { if (!controller.signal.aborted) setLoaded({ course: courseId, error: errorText(reason) }); },
    );
    return () => controller.abort();
  }, [courseId, revision]);

  function selectCourse(id: string) {
    const query = new URLSearchParams({ tab });
    if (id) query.set("course", id);
    router.push(`/courses?${query}`, { scroll: false });
  }

  function selectLesson(id: string) {
    const choice = lessons.find(item => item.id === id);
    if (!choice) { selectCourse(courseId); return; }
    const canAttach = focused && !focused.lesson_id && focused.scope.group_id === choice.group_id
      && focused.preview.kind !== "announcement";
    router.push(lessonUrl(choice, tab, canAttach ? requested ?? undefined : undefined), { scroll: false });
  }

  return <div className="page-content courses-workspace">
    <header className="page-heading"><h1>Дисциплины</h1></header>
    <section className="course-chooser" aria-label="Выбор дисциплины и пары">
      <label>Дисциплина<Select value={courseId} onChange={event => selectCourse(event.target.value)}>
        <option value="">Выберите дисциплину</option>
        {[...courseOptions].map(([id, title]) => <option key={id} value={id}>{title}</option>)}
      </Select></label>
      <label>Пара<Select value={lesson?.id ?? ""} onChange={event => selectLesson(event.target.value)} disabled={!lessons.length}>
        <option value="">{courseId && !result ? "Загружаем пары…" : "Выберите пару"}</option>
        {lessons.map(item => <option key={item.id} value={item.id}>{formatDay(item.day, { day: "numeric", month: "short", year: "numeric" })} · {lessonTime(item)} · {item.study_group} · {item.title}</option>)}
      </Select></label>
    </section>
    {courseOptions.size === 0 && <p className="muted">У вас пока нет доступных дисциплин.</p>}
    {focusedId && focus?.id !== focusedId && <Skeleton className="context-skeleton" />}
    {focusedId && focus?.id === focusedId && focus.error && <ErrorState message={focus.error} retry={() => retry(value => value + 1)} />}
    {result?.error && <ErrorState message={result.error} retry={() => retry(value => value + 1)} />}
    {result?.lessons?.length === 0 && <p className="muted">В расписании этой дисциплины пока нет пар.</p>}
    {focused?.preview.kind === "announcement" && !lesson && <DraftEditor key={`${focused.approval_id}/${focused.status}`}
      draft={focused} versions={focus?.versions ?? []} teacher={teacher} open={openLegacy} onChange={updated => openLegacy(updated.approval_id)} />}
    {focused && focused.preview.kind !== "announcement" && !focused.lesson_id && !lesson &&
      <p className="muted">Выберите пару той же группы, чтобы открыть черновик «{focused.preview.title}».</p>}
    {lesson && <>
      <LessonSummary lesson={lesson} />
      <nav className="lesson-tabs" aria-label="Вкладки пары">
        {lessonTabs.map(item => <Link key={item.id} className={cn("lesson-tab", item.id === tab && "active")}
          aria-current={item.id === tab ? "page" : undefined} href={lessonUrl(lesson, item.id)} scroll={false}>{item.label}</Link>)}
      </nav>
      {tab === "review" ? <LessonReviews key={lesson.id} lesson={lesson} requested={requested} />
        : <LessonWorkspace key={`${lesson.id}/${tab}`} teacher={teacher} lesson={lesson} kind={tab === "plan" ? "lecture" : tab}
          requested={focused?.preview.kind === "announcement" ? null : requested} open={id => router.replace(lessonUrl(lesson, tab, id), { scroll: false })} />}
    </>}
  </div>;
}
