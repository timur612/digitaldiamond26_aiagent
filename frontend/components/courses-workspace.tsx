"use client";

import { BookOpen, CalendarDays, ChevronRight, UsersRound } from "lucide-react";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";
import { api, errorText, type Approval } from "@/lib/api";
import { formatDay, lessonKind, lessonTime } from "@/lib/dates";
import { draftTab, lessonTabs, lessonUrl } from "@/lib/lesson-navigation";
import type { Lesson, Teacher } from "@/lib/types";
import { cn, courseTone } from "@/lib/utils";
import { LessonReviews } from "./lesson-reviews";
import { DraftEditor, LessonWorkspace } from "./lesson-workspace";
import { EmptyState, ErrorState, IconBox, LessonSummary, Skeleton } from "./shared";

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
  const groups = teacher.teaching.filter(pair => pair.course_id === courseId);
  const lessonId = params.get("lesson") ?? focused?.lesson_id ?? "";
  const requestedLesson = lessons.find(item => item.id === lessonId);
  const groupId = params.get("group") ?? requestedLesson?.group_id ?? focused?.scope.group_id;
  const group = groups.find(item => item.group_id === groupId);
  const groupLessons = lessons.filter(item => item.group_id === group?.group_id);
  const lesson = requestedLesson?.group_id === group?.group_id ? requestedLesson : undefined;
  const announcement = focused?.preview.kind === "announcement" ? focused : undefined;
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

  function chooserUrl(course: string, group?: string) {
    const query = new URLSearchParams({ course });
    if (group) query.set("group", group);
    if (tab !== "plan") query.set("tab", tab);
    return `/courses?${query}`;
  }

  function lessonLink(choice: Lesson) {
    const canAttach = focused && !focused.lesson_id && focused.scope.group_id === choice.group_id
      && focused.preview.kind !== "announcement";
    return lessonUrl(choice, tab, canAttach ? requested ?? undefined : undefined);
  }

  return <div className="page-content courses-workspace">
    <header className="page-heading"><h1>Дисциплины</h1></header>
    {courseId && <nav className="course-breadcrumbs" aria-label="Уровни дисциплины">
      <Link href="/courses" scroll={false}>Все дисциплины</Link><ChevronRight size={14} aria-hidden />
      {group && !announcement ? <Link href={chooserUrl(courseId)} scroll={false}>{courseOptions.get(courseId)}</Link>
        : <span aria-current="page">{courseOptions.get(courseId)}</span>}
      {group && !announcement && <><ChevronRight size={14} aria-hidden />
        {lesson ? <Link href={chooserUrl(courseId, group.group_id)} scroll={false}>{group.study_group}</Link>
          : <span aria-current="page">{group.study_group}</span>}</>}
    </nav>}
    {focusedId && focus?.id !== focusedId && <Skeleton className="context-skeleton" />}
    {focusedId && focus?.id === focusedId && focus.error && <ErrorState message={focus.error} retry={() => retry(value => value + 1)} />}
    {!courseId && (!focusedId || focus?.error) && <section className="course-step">
      <h2>Выберите дисциплину</h2>
      {courseOptions.size ? <div className="course-tiles">
        {[...courseOptions].map(([id, title]) => <Link className="course-tile" key={id} data-tone={courseTone(id)}
          href={chooserUrl(id)} scroll={false}>
          <IconBox tone={courseTone(id)}><BookOpen size={23} /></IconBox>
          <strong>{title}</strong><ChevronRight className="course-tile-arrow" size={19} aria-hidden />
        </Link>)}
      </div> : <EmptyState title="У вас пока нет доступных дисциплин" />}
    </section>}
    {courseId && !group && !lessonId && !announcement && <section className="course-step">
      <h2>Выберите группу</h2>
      <div className="course-tiles group-tiles">{groups.map(item => <Link key={item.group_id} className="course-tile"
        data-tone={courseTone(item.group_id)} href={chooserUrl(courseId, item.group_id)} scroll={false}>
        <IconBox tone={courseTone(item.group_id)}><UsersRound size={20} /></IconBox>
        <strong>{item.study_group}</strong><ChevronRight className="course-tile-arrow" size={18} aria-hidden />
      </Link>)}</div>
    </section>}
    {courseId && !announcement && (group || lessonId) && !result && <Skeleton className="context-skeleton" />}
    {!announcement && (group || lessonId) && result?.error &&
      <ErrorState message={result.error} retry={() => retry(value => value + 1)} />}
    {lessonId && !lesson && result?.lessons && !group &&
      <EmptyState title="Пара недоступна" description="Вернитесь к списку групп и выберите другую пару." />}
    {group && result?.lessons && !lesson && !announcement && <section className="course-step">
      <h2>Выберите пару</h2>
      {focused && !focused.lesson_id && <p className="muted">Выберите пару для черновика «{focused.preview.title}».</p>}
      {groupLessons.length ? <div className="course-tiles lesson-tiles">
        {groupLessons.map(item => <Link key={item.id} className="course-tile lesson-tile" data-tone={courseTone(courseId)}
          href={lessonLink(item)} scroll={false}>
          <span className="lesson-tile-date"><CalendarDays size={15} aria-hidden />
            {formatDay(item.day, { day: "numeric", month: "short", year: "numeric" })} · {lessonTime(item)}
          </span>
          <strong>{item.title}</strong>
          <small>{[lessonKind(item.kind), item.room].filter(Boolean).join(" · ")}</small>
          <ChevronRight className="course-tile-arrow" size={17} aria-hidden />
        </Link>)}
      </div> : <EmptyState title="У этой группы пока нет пар" />}
    </section>}
    {announcement && <DraftEditor key={`${announcement.approval_id}/${announcement.status}`}
      draft={announcement} versions={focus?.versions ?? []} teacher={teacher} open={openLegacy} onChange={updated => openLegacy(updated.approval_id)} />}
    {lesson && <>
      <LessonSummary lesson={lesson} />
      <nav className="lesson-tabs" aria-label="Вкладки пары">
        {lessonTabs.map(item => <Link key={item.id} className={cn("lesson-tab", item.id === tab && "active")}
          aria-current={item.id === tab ? "page" : undefined} href={lessonUrl(lesson, item.id)} scroll={false}>{item.label}</Link>)}
      </nav>
      {tab === "review" ? <LessonReviews key={lesson.id} lesson={lesson} requested={requested} />
        : <LessonWorkspace key={`${lesson.id}/${tab}`} teacher={teacher} lesson={lesson} kind={tab === "plan" ? "lecture" : tab}
          requested={requested} open={id => router.replace(lessonUrl(lesson, tab, id), { scroll: false })} />}
    </>}
  </div>;
}
