"use client";

import Link from "next/link";
import { BookOpen, CalendarDays, CalendarRange, Clock3, ClipboardCheck, FilePenLine, Presentation, Sparkles } from "lucide-react";
import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { CourseTag, EmptyState, ErrorState, IconBox, LessonMeta, Skeleton } from "./shared";
import { actions } from "@/lib/assistant";
import { formatDay, formatLongDay, lessonDuration, lessonKind, lessonTime } from "@/lib/dates";
import type { Action, Lesson } from "@/lib/types";
import { courseTone } from "@/lib/utils";

export const quickActions = [
  { action: "prepare", icon: BookOpen, tone: "indigo", detail: "План, цели и практика" },
  { action: "presentation", icon: Presentation, tone: "teal", detail: "Структура и содержание слайдов" },
  { action: "assignment", icon: FilePenLine, tone: "amber", detail: "Условие и формат сдачи" },
  { action: "review", icon: ClipboardCheck, tone: "rose", detail: "Оценка по критериям задания" },
] as const;

interface Props {
  today: string;
  lessons: Lesson[];
  loading: boolean;
  error: string | null;
  retry: () => void;
  launch: (action: Action, lesson?: Lesson) => void;
}

export function Overview({ today, lessons, loading, error, retry, launch }: Props) {
  const [calendarDay, setCalendarDay] = useState<string>();

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    function updateDay() {
      clearTimeout(timer);
      const now = new Date();
      setCalendarDay(new Intl.DateTimeFormat("sv-SE").format(now));
      const midnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
      timer = setTimeout(updateDay, midnight.getTime() - now.getTime());
    }
    updateDay();
    window.addEventListener("focus", updateDay);
    return () => { clearTimeout(timer); window.removeEventListener("focus", updateDay); };
  }, []);

  const current = lessons.filter(lesson => lesson.day === today);
  const upcoming = lessons.filter(lesson => lesson.day > today);
  const total = current.reduce((sum, lesson) => sum + lessonDuration(lesson), 0);
  const hours = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 1 }).format(total / 60);
  const stats = [
    { icon: CalendarDays, tone: "indigo", value: current.length, suffix: "", label: "Занятия сегодня" },
    { icon: Clock3, tone: "teal", value: hours, suffix: "ч", label: "Учебное время" },
    { icon: BookOpen, tone: "amber", value: new Set(current.map(lesson => lesson.course_id)).size, suffix: "", label: "Дисциплины" },
  ];

  return <div className="page-content overview">
    <section className="welcome">
      <div className="welcome-main">
        {calendarDay && <h1><time dateTime={calendarDay} aria-label={formatLongDay(calendarDay)}>{formatDay(calendarDay, { day: "numeric" })}</time></h1>}
      </div>
      <Button asChild className="welcome-button"><Link href="/assistant"><Sparkles size={17} /> Открыть ассистента</Link></Button>
    </section>

    <section className="stats-grid" aria-label="Итоги дня">
      {stats.map(({ icon: Icon, tone, value, suffix, label }) => <Card className="stat-card" key={label}>
        <IconBox tone={tone}><Icon size={21} /></IconBox>
        <div>
          <p>{label}</p>
          {loading ? <Skeleton className="stat-loading" /> : <strong>{error ? "—" : value}{!error && suffix && <small> {suffix}</small>}</strong>}
        </div>
      </Card>)}
    </section>

    <div className="overview-grid">
      <div className="overview-agenda">
        <section>
          <div className="section-title">
            <h2>Сегодня в расписании</h2>
            <Button asChild variant="ghost" size="sm" className="text-link"><Link href="/schedule">Всё расписание</Link></Button>
          </div>
          {loading && <div className="lesson-list" role="status" aria-label="Загрузка расписания"><Skeleton className="lesson-skeleton" /><Skeleton className="lesson-skeleton" /></div>}
          {!loading && error && <ErrorState message={error} retry={retry} />}
          {!loading && !error && (current.length ? <div className="lesson-list">
            {current.map(lesson => <Card className="overview-lesson" key={lesson.id} data-tone={courseTone(lesson.course_id)}>
              <div className="overview-lesson-top">
                <CourseTag lesson={lesson} />
                <span className="lesson-clock"><Clock3 size={15} />{lessonTime(lesson)}</span>
              </div>
              <h3>{lesson.title}</h3>
              <p className="lesson-type">{lessonKind(lesson.kind)}</p>
              <div className="lesson-footer">
                <LessonMeta lesson={lesson} />
                <Button variant="outline" size="sm" onClick={() => launch("prepare", lesson)}><Sparkles size={15} />Подготовить занятие</Button>
              </div>
            </Card>)}
          </div> : <Card><EmptyState title="Сегодня занятий нет" description="Откройте расписание, чтобы посмотреть другие даты." /></Card>)}
        </section>

        <section className="upcoming-section">
          <div className="section-title"><h2>Ближайшие занятия</h2></div>
          {loading ? <Skeleton className="upcoming-skeleton" /> : !error && (upcoming.length
            ? <Card className="upcoming-list">{upcoming.slice(0, 4).map(lesson => <Link key={lesson.id} href={`/schedule?day=${lesson.day}&lesson=${lesson.id}`} className="upcoming-row">
              <span className="date-tile"><strong>{lesson.day.slice(8).replace(/^0/, "")}</strong>{formatDay(lesson.day, { month: "short" }).replace(".", "")}</span>
              <span className="upcoming-info"><strong>{lesson.title}</strong><span>{lesson.course} · {lesson.study_group}</span></span>
              <span className="upcoming-time"><Clock3 size={15} />{lessonTime(lesson)}</span>
            </Link>)}</Card>
            : <Card><EmptyState title="Ближайших занятий нет" description="На следующие 14 дней занятия не запланированы." /></Card>)}
        </section>
      </div>

      <aside className="overview-shortcuts">
        <div className="section-title"><h2>Быстрые действия</h2><Sparkles className="section-icon" size={19} /></div>
        <Card className="quick-card">
          {quickActions.map(({ action, icon: Icon, tone, detail }) => <button type="button" className="quick-action" key={action} onClick={() => launch(action, current[0] ?? upcoming[0])}>
            <IconBox tone={tone}><Icon size={19} /></IconBox>
            <span><strong>{actions[action]}</strong><small>{detail}</small></span>
          </button>)}
        </Card>
        <div className="overview-timezone"><CalendarRange size={16} /> Часовой пояс расписания — Якутск (UTC+9)</div>
      </aside>
    </div>
  </div>;
}
