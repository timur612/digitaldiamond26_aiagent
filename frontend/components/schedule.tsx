"use client";

import { CalendarDays, ChevronLeft, ChevronRight, ClipboardCheck, Clock3, FilePenLine, List, LoaderCircle, MapPin, PanelTop, Pencil, Plus, Presentation, Search, Sparkles, Trash2, Users } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useState, type CSSProperties, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { api, errorText, type LessonFields } from "@/lib/api";
import { actions } from "@/lib/assistant";
import { clockTime, formatDay, formatLongDay, lessonDuration, lessonKind, lessonTime, minutes, rangeLabel, shiftDay, weekStart } from "@/lib/dates";
import { useLessons } from "@/lib/use-lessons";
import type { Action, Course, Lesson, Teacher } from "@/lib/types";
import { cn, courseTone } from "@/lib/utils";
import { CourseTag, Dialog, EmptyState, ErrorState, IconBox, LessonMeta, Select, Skeleton } from "./shared";

type Mode = "day" | "week" | "list";
const modes = [{ id: "day", label: "День", icon: PanelTop }, { id: "week", label: "Неделя", icon: CalendarDays }, { id: "list", label: "Список", icon: List }] as const;
const detailActions = [{ id: "prepare", icon: Sparkles }, { id: "materials", icon: Search }, { id: "presentation", icon: Presentation }, { id: "assignment", icon: FilePenLine }, { id: "review", icon: ClipboardCheck }] as const;
const calendarDate = /^\d{4}-\d{2}-\d{2}$/;

interface Props {
  today: string;
  teacher: Teacher | null;
  launch: (action: Action, lesson: Lesson) => void;
  onChange: () => void;
}

export function Schedule(props: Props) {
  const search = useSearchParams();
  const queryDay = search.get("day");
  const initialDay = queryDay && calendarDate.test(queryDay) && Number.isFinite(Date.parse(queryDay)) && shiftDay(queryDay, 0) === queryDay ? queryDay : props.today;
  const initialLesson = search.get("lesson");
  return <ScheduleView key={`${initialDay}/${initialLesson ?? ""}`} {...props} initialDay={initialDay} initialLesson={initialLesson} />;
}

function ScheduleView({ today, teacher, initialDay, initialLesson, launch, onChange }: Props & { initialDay: string; initialLesson: string | null }) {
  const [day, setDay] = useState(initialDay);
  const [mode, setMode] = useState<Mode>(initialLesson ? "day" : "week");
  const [course, setCourse] = useState("");
  const [group, setGroup] = useState("");
  const [selected, setSelected] = useState(initialLesson);
  const [editor, setEditor] = useState<{ lesson?: Lesson }>();
  const start = mode === "week" ? weekStart(day) : day;
  const span = mode === "day" ? 1 : mode === "week" ? 7 : 14;
  const end = shiftDay(start, span - 1);
  const { lessons, loading, error, retry } = useLessons(start, end, Boolean(teacher));
  const visible = lessons.filter(lesson => (!course || lesson.course_id === course) && (!group || lesson.group_id === group));
  const activeLesson = lessons.find(lesson => lesson.id === selected);
  const teaching = teacher?.teaching ?? [];
  const courses = new Map(teaching.map(item => [item.course_id, item.course]));
  const groups = new Map(teaching.map(item => [item.group_id, item.study_group]));
  const chooseDay = (value: string) => { setDay(value); setSelected(null); };
  const defaultScope = teaching.find(item => (!course || item.course_id === course) && (!group || item.group_id === group));

  function applyChange(lesson?: Lesson) {
    setEditor(undefined);
    setSelected(null);
    if (lesson) {
      setDay(lesson.day);
      if (course) setCourse(lesson.course_id);
      if (group) setGroup(lesson.group_id);
    }
    retry();
    onChange();
  }

  return <div className="page-content schedule-page">
    <div className="page-heading">
      <div><h1>Расписание</h1><p>Занятия, аудитории и учебные группы.</p></div>
      <div className="schedule-actions">
        <div className="segmented" role="group" aria-label="Вид расписания">
          {modes.map(({ id, label, icon: Icon }) => <button type="button" aria-pressed={mode === id} key={id} className={cn(mode === id && "selected")} onClick={() => { setMode(id); setSelected(null); }}><Icon size={16} />{label}</button>)}
        </div>
        {!!teaching.length && <Button onClick={() => setEditor({})}><Plus size={17} />Добавить занятие</Button>}
      </div>
    </div>

    <Card className="calendar-card">
      <div className="calendar-controls">
        <div className="date-controls">
          <div className="date-arrows">
            <Button variant="outline" size="icon" aria-label="Предыдущий период" onClick={() => chooseDay(shiftDay(day, -span))}><ChevronLeft size={18} /></Button>
            <Button variant="outline" size="icon" aria-label="Следующий период" onClick={() => chooseDay(shiftDay(day, span))}><ChevronRight size={18} /></Button>
          </div>
          <Button variant="outline" size="sm" onClick={() => chooseDay(today)}>Сегодня</Button>
          <label className="date-picker">
            <CalendarDays size={17} />
            <span>{rangeLabel(start, end)}</span>
            <input type="date" aria-label="Выбрать дату" value={day} onChange={event => { if (calendarDate.test(event.target.value)) chooseDay(event.target.value); }} />
          </label>
        </div>
        <div className="calendar-filters">
          <Select aria-label="Дисциплина" value={course} onChange={event => setCourse(event.target.value)}><option value="">Все дисциплины</option>{[...courses].map(([id, label]) => <option key={id} value={id}>{label}</option>)}</Select>
          <Select aria-label="Учебная группа" value={group} onChange={event => setGroup(event.target.value)}><option value="">Все группы</option>{[...groups].map(([id, label]) => <option key={id} value={id}>{label}</option>)}</Select>
        </div>
      </div>
      {loading ? <div className="calendar-loading" role="status" aria-label="Загрузка расписания"><Skeleton /><Skeleton /><Skeleton /></div>
        : error ? <div className="calendar-error"><ErrorState message={error} retry={retry} /></div>
        : mode === "week"
          ? <WeekGrid start={start} today={today} lessons={visible} open={setSelected} jump={value => { chooseDay(value); setMode("day"); }} />
          : <Agenda lessons={visible} open={setSelected} day={mode === "day" ? day : undefined} filtered={Boolean(course || group)} />}
    </Card>
    <div className="calendar-legend">{[...courses].map(([id, label]) => <span key={id} data-tone={courseTone(id)}><i />{label}</span>)}<span className="legend-zone">Время Якутска · UTC+9</span></div>

    {activeLesson && !editor && <LessonDetails lesson={activeLesson} close={() => setSelected(null)} launch={launch}
      edit={() => setEditor({ lesson: activeLesson })} />}
    {editor && <LessonEditor lesson={editor.lesson} day={day} teaching={teaching} defaultScope={defaultScope}
      onClose={() => setEditor(undefined)} onChange={applyChange} />}
  </div>;
}

function positionLessons(lessons: Lesson[]) {
  const groups: { items: { lesson: Lesson; column: number }[]; ends: number[] }[] = [];
  for (const lesson of [...lessons].sort((a, b) => a.start_time.localeCompare(b.start_time))) {
    const start = minutes(lesson.start_time);
    let cluster = groups.at(-1);
    if (!cluster || Math.max(...cluster.ends) <= start) {
      cluster = { items: [], ends: [] };
      groups.push(cluster);
    }
    const free = cluster.ends.findIndex(end => end <= start);
    const column = free === -1 ? cluster.ends.length : free;
    cluster.ends[column] = minutes(lesson.end_time);
    cluster.items.push({ lesson, column });
  }
  return groups.flatMap(({ items, ends }) => items.map(item => ({ ...item, columns: ends.length })));
}

function WeekGrid({ start, today, lessons, open, jump }: { start: string; today: string; lessons: Lesson[]; open: (id: string) => void; jump: (day: string) => void }) {
  const days = Array.from({ length: 7 }, (_, index) => shiftDay(start, index));
  const firstHour = Math.min(8, ...lessons.map(lesson => Math.floor(minutes(lesson.start_time) / 60)));
  const lastHour = Math.max(18, ...lessons.map(lesson => Math.ceil(minutes(lesson.end_time) / 60)));
  const hours = Array.from({ length: lastHour - firstHour }, (_, index) => firstHour + index);
  const height = 55;
  return <div className="week-scroll"><div className="week-grid" style={{ "--hour": `${height}px` } as CSSProperties}>
    <div className="week-head"><span>UTC+9</span>
      {days.map(day => <button key={day} type="button" onClick={() => jump(day)} className={cn(day === today && "is-today")} aria-current={day === today ? "date" : undefined} aria-label={formatLongDay(day)}>
        <span>{formatDay(day, { weekday: "short" })}</span><strong>{Number(day.slice(8))}</strong>
      </button>)}
    </div>
    <div className="week-body">
      <div className="hour-labels">{hours.map(hour => <span key={hour}>{clockTime(hour * 60)}</span>)}</div>
      {days.map(day => <div className={cn("week-column", day === today && "is-today")} key={day} style={{ height: hours.length * height }}>
        {positionLessons(lessons.filter(lesson => lesson.day === day)).map(({ lesson, column, columns }) => {
          const offset = (minutes(lesson.start_time) / 60 - firstHour) * height;
          const eventHeight = lessonDuration(lesson) / 60 * height;
          return <button key={lesson.id} type="button" className="week-lesson" data-tone={courseTone(lesson.course_id)}
            style={{ top: offset + 2, height: Math.max(16, eventHeight - 4), left: `calc(${column / columns * 100}% + 4px)`, width: `calc(${100 / columns}% - 8px)` }}
            onClick={() => open(lesson.id)} aria-label={`${lesson.title}, ${lessonTime(lesson)}, ${lesson.study_group}, ${lesson.room}`}>
            <small>{lessonTime(lesson)}</small><strong>{lesson.title}</strong><span>{lesson.study_group} · {lesson.room}</span>
          </button>;
        })}
      </div>)}
    </div>
    {!lessons.length && <div className="week-empty">За эту неделю занятий нет</div>}
  </div></div>;
}

function Agenda({ lessons, day, filtered, open }: { lessons: Lesson[]; day?: string; filtered: boolean; open: (id: string) => void }) {
  const days = [...new Set(lessons.map(lesson => lesson.day))];
  if (!lessons.length) return <EmptyState title={filtered ? "По этим фильтрам занятий нет" : "Занятий нет"} description={filtered ? "Выберите другую дисциплину или группу." : "Выберите другую дату или период."} />;
  return <div className="calendar-agenda">
    {(day ? [day] : days).map(date => <section key={date}>
      <h2>{formatLongDay(date)}</h2>
      {lessons.filter(lesson => lesson.day === date).map(lesson => <button key={lesson.id} type="button" className="agenda-row" data-tone={courseTone(lesson.course_id)} onClick={() => open(lesson.id)}>
        <span className="time-text">{lessonTime(lesson)}</span>
        <span className="agenda-topic"><CourseTag lesson={lesson} /><strong>{lesson.title}</strong></span>
        <LessonMeta lesson={lesson} />
      </button>)}
    </section>)}
  </div>;
}

function LessonDetails({ lesson, close, launch, edit }: { lesson: Lesson; close: () => void; launch: Props["launch"]; edit: () => void }) {
  return <Dialog side title="Занятие" onClose={close}>
    <div className="drawer-content">
      <CourseTag lesson={lesson} />
      <h3>{lesson.title}</h3>
      <p className="muted">{lessonKind(lesson.kind)}</p>
      <dl className="lesson-details">
        <div><dt><CalendarDays size={17} />Дата</dt><dd>{formatLongDay(lesson.day)}</dd></div>
        <div><dt><Clock3 size={17} />Время</dt><dd>{lessonTime(lesson)} · {lessonDuration(lesson)} мин</dd></div>
        <div><dt><Users size={17} />Группа</dt><dd>{lesson.study_group}</dd></div>
        <div><dt><MapPin size={17} />Аудитория</dt><dd>{lesson.room}</dd></div>
      </dl>
      <div className="drawer-actions">
        <Button variant="outline" onClick={edit}><Pencil size={17} />Редактировать занятие</Button>
        {detailActions.map(({ id, icon: Icon }) => <Button key={id} variant={id === "prepare" ? "default" : "outline"} onClick={() => { close(); launch(id, lesson); }}><Icon size={17} />{id === "assignment" ? "Составить задание" : actions[id]}</Button>)}
      </div>
    </div>
  </Dialog>;
}

function LessonEditor({ lesson, day, teaching, defaultScope, onClose, onChange }: {
  lesson?: Lesson;
  day: string;
  teaching: Course[];
  defaultScope?: Course;
  onClose: () => void;
  onChange: (lesson?: Lesson) => void;
}) {
  const [pending, setPending] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [error, setError] = useState<string>();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    const form = new FormData(event.currentTarget);
    const value = (name: keyof LessonFields) => String(form.get(name) ?? "").trim();
    const fields: LessonFields = {
      day: value("day"), start_time: value("start_time"), end_time: value("end_time"),
      title: value("title"), kind: value("kind"), room: value("room"),
    };
    if (fields.end_time.padEnd(8, ":00") <= fields.start_time.padEnd(8, ":00")) {
      setError("Окончание должно быть позже начала.");
      return;
    }
    setError(undefined);
    setPending(true);
    try {
      const saved = lesson ? await api.editLesson(lesson.id, fields) : await api.addLesson(fields, teaching[Number(form.get("scope"))]);
      onChange(saved);
    } catch (reason) {
      setError(errorText(reason));
      setPending(false);
    }
  }

  async function remove() {
    if (!lesson || pending) return;
    setError(undefined);
    setPending(true);
    try {
      await api.cancelLesson(lesson.id);
      onChange();
    } catch (reason) {
      setError(errorText(reason));
      setPending(false);
    }
  }

  return <Dialog title={lesson ? "Редактировать занятие" : "Добавить занятие"} onClose={() => { if (!pending) onClose(); }}>
    <form className="material-form schedule-form" onSubmit={submit}>
      <fieldset disabled={pending || removing}>
        {lesson ? <p className="muted">{lesson.course} · {lesson.study_group}</p>
          : <label>Дисциплина и группа<Select name="scope" required
            defaultValue={String(defaultScope ? teaching.indexOf(defaultScope) : 0)}>
            {teaching.map((choice, index) => <option value={index} key={JSON.stringify([choice.course_id, choice.group_id])}>
              {choice.course} · {choice.study_group}
            </option>)}
          </Select></label>}
        <label>Тема<input name="title" defaultValue={lesson?.title} maxLength={200} required /></label>
        <div className="material-fields">
          <label>Вид занятия<input name="kind" list="schedule-lesson-kinds" defaultValue={lesson?.kind ?? "лекция"} maxLength={100} required />
            <datalist id="schedule-lesson-kinds"><option value="лекция" /><option value="семинар" /><option value="практика" /></datalist>
          </label>
          <label>Аудитория<input name="room" defaultValue={lesson?.room} maxLength={100} /></label>
          <label>Дата<input type="date" name="day" defaultValue={lesson?.day ?? day} required /></label>
        </div>
        <div className="material-fields">
          <label>Начало<input type="time" name="start_time" defaultValue={lesson?.start_time.slice(0, 8)} step={1} required /></label>
          <label>Окончание<input type="time" name="end_time" defaultValue={lesson?.end_time.slice(0, 8)} step={1} required /></label>
        </div>
        <small className="muted">Время Якутска · UTC+9</small>
      </fieldset>
      {error && <ErrorState message={error} />}
      {removing && <p role="status">Убрать «{lesson?.title}» из расписания?</p>}
      <div className="schedule-editor-actions">
        {lesson && !removing && <Button type="button" variant="outline" onClick={() => setRemoving(true)} disabled={pending}>
          <Trash2 size={16} />Убрать из расписания
        </Button>}
        <div className="material-actions">
          <Button type="button" variant="outline" disabled={pending} onClick={removing ? () => setRemoving(false) : onClose}>Отмена</Button>
          {removing
            ? <Button type="button" variant="outline" className="schedule-remove" onClick={() => void remove()} disabled={pending}>Убрать</Button>
            : <Button type="submit" disabled={pending}>{pending && <LoaderCircle size={16} className="spin" />}Сохранить</Button>}
        </div>
      </div>
    </form>
  </Dialog>;
}
