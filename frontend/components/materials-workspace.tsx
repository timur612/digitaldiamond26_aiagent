"use client";

import { BookOpen, CheckCircle2, Download, FileText, LoaderCircle, Upload, UsersRound } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";
import { api, errorText, type Material, type MaterialMetadata } from "@/lib/api";
import { formatDay } from "@/lib/dates";
import type { Course, Teacher } from "@/lib/types";
import { Button } from "./ui/button";
import { Card } from "./ui/card";
import { Dialog, ErrorState, IconBox, Select, Skeleton } from "./shared";

const types: Record<string, string> = {
  slides: "Слайды", lecture: "Лекция", lecture_notes: "Конспект лекции", seminar: "Семинар",
  assignment: "Задание", rubric: "Критерии оценки", methodology: "Методические материалы",
  textbook: "Учебник", research_paper: "Научная статья", journal_issue: "Выпуск журнала",
  calendar_plan: "Календарный план", curriculum: "Учебный план", syllabus: "Рабочая программа",
  educational_program: "Образовательная программа", reference: "Справочный материал", dataset: "Набор данных",
};
const fileTypes = ".pdf,.pptx,.docx,.txt,.xlsx";
const materialStatus = {
  indexed: "добавлен в поиск и проиндексирован в Qdrant.",
  pending: "сохранён. Индексация в Qdrant ожидает повтора.",
  searchable: "добавлен в поиск.",
  no_text: "сохранён. Текст для поиска не найден.",
};
const processingStatus = {
  indexed: "Готов к поиску",
  pending: "Текст извлечён · Индексация в очереди",
  searchable: "Готов к поиску",
  no_text: "Файл сохранён · Текст не найден",
};

export function MaterialsWorkspace({ teacher }: { teacher: Teacher }) {
  const [selectedCourse, setCourse] = useState(teacher.teaching[0]?.course_id ?? "");
  const [selectedGroup, setGroup] = useState("");
  const courses = new Map(teacher.teaching.map(pair => [pair.course_id, pair.course]));
  const groups = teacher.teaching.filter(pair => pair.course_id === selectedCourse);
  const scope = groups.find(pair => pair.group_id === selectedGroup) ?? groups[0];

  return <div className="page-content materials-workspace">
    <header className="page-heading"><h1>Материалы</h1></header>
    {!scope ? <Card className="materials-empty">У вас пока нет доступных дисциплин.</Card> : <>
      <section className="course-chooser materials-scope" aria-label="Область материалов">
        <label>Дисциплина<Select value={scope.course_id} onChange={event => {
          setCourse(event.target.value);
          setGroup("");
        }}>
          {[...courses].map(([id, name]) => <option key={id} value={id}>{name}</option>)}
        </Select></label>
        <label>Группа<Select value={scope.group_id} onChange={event => setGroup(event.target.value)}>
          {groups.map(pair => <option key={pair.group_id} value={pair.group_id}>{pair.study_group}</option>)}
        </Select></label>
      </section>
      <MaterialCatalog key={JSON.stringify([scope.course_id, scope.group_id])} scope={scope} />
    </>}
  </div>;
}

function MaterialCatalog({ scope }: { scope: Course }) {
  const [data, setData] = useState<Awaited<ReturnType<typeof api.materials>>>();
  const [error, setError] = useState<string>();
  const [revision, retry] = useState(0);
  const [uploadTo, setUploadTo] = useState<"shared" | "group">();
  const [saved, setSaved] = useState<Material>();
  const [exporting, setExporting] = useState<{ id: string; calendar: boolean }>();
  const [exportError, setExportError] = useState<string>();
  const { course_id, group_id } = scope;
  const pending = data?.materials.some(item => item.index_status === "pending") ?? false;

  useEffect(() => {
    const controller = new AbortController();
    api.materials({ course_id, group_id }, controller.signal).then(
      result => { if (!controller.signal.aborted) setData(result); },
      reason => { if (!controller.signal.aborted) setError(errorText(reason)); },
    );
    return () => controller.abort();
  }, [course_id, group_id, revision]);

  useEffect(() => {
    if (!pending) return;
    const controller = new AbortController();
    const timer = setInterval(() => {
      api.materials({ course_id, group_id }, controller.signal).then(result => {
        if (!controller.signal.aborted) setData(result);
      }).catch(() => {});
    }, 4000);
    return () => { controller.abort(); clearInterval(timer); };
  }, [course_id, group_id, pending]);

  function onUploaded(material: Material) {
    setData(current => current && {
      ...current, materials: [material, ...current.materials.filter(item => item.id !== material.id)],
    });
    setSaved(material);
    setUploadTo(undefined);
  }

  async function download(material: Material, calendar = false) {
    setExportError(undefined);
    setExporting({ id: material.id, calendar });
    try {
      const file = await (calendar ? api.calendarPlan(scope, material.id) : api.materialFile(scope, material.id));
      const url = URL.createObjectURL(file);
      const link = document.createElement("a");
      link.href = url;
      const name = material.filename?.split(/[\\/]/).pop() || `${material.title}.${material.format}`;
      link.download = calendar ? `${name.replace(/\.xlsx$/i, "")}.ics` : name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (reason) {
      setExportError(errorText(reason));
    } finally {
      setExporting(undefined);
    }
  }

  const currentSaved = data?.materials.find(item => item.id === saved?.id) ?? saved;
  const sections = [
    { id: "shared", title: "Общие материалы", subtitle: "Для всех групп дисциплины", icon: BookOpen },
    { id: "group", title: `Материалы группы ${scope.study_group}`, subtitle: "", icon: UsersRound },
  ] as const;
  return <>
    {currentSaved && <p className="materials-success" role="status"><CheckCircle2 size={18} />
      «{currentSaved.title}» {materialStatus[currentSaved.index_status]}
    </p>}
    {exportError && <ErrorState message={exportError} />}
    {error && <ErrorState message={error} retry={() => { setError(undefined); retry(value => value + 1); }} />}
    {!data && !error && <Skeleton className="context-skeleton" />}
    {data && sections.map(({ id, title, subtitle, icon: Icon }) => {
      const shared = id === "shared";
      const items = data.materials.filter(item => shared ? item.group_id === null : item.group_id === group_id);
      return <section className="materials-section" key={id} aria-labelledby={`materials-${id}`}>
        <header className="materials-section-heading">
          <IconBox tone={shared ? "indigo" : "teal"}><Icon size={19} /></IconBox>
          <div><h2 id={`materials-${id}`}>{title}</h2>{subtitle && <p className="muted">{subtitle}</p>}</div>
          <Button variant={shared ? "outline" : "default"} size="sm"
            onClick={() => { setUploadTo(id); setSaved(undefined); }}>
            <Upload size={16} />{shared ? "Загрузить общий файл" : "Загрузить в группу"}
          </Button>
        </header>
        {items.length ? <ul className="material-list">
          {items.map(item => <li key={item.id}>
            <IconBox><FileText size={19} /></IconBox>
            <div className="material-summary">
              <strong>{item.title}</strong>
              <span className="muted">{[
                item.filename, item.manifest.id, types[item.manifest.type ?? ""],
                item.taught_on && formatDay(item.taught_on, { day: "numeric", month: "short", year: "numeric" }),
                item.version > 1 && `Версия ${item.version}`,
              ].filter(Boolean).join(" · ")}</span>
              {!!item.manifest.topic_tags?.length && <div className="material-tags">
                {item.manifest.topic_tags.map(tag => <span key={tag}>{tag}</span>)}
              </div>}
              <span className="material-processing" data-status={item.index_status}>
                {item.index_status === "indexed" || item.index_status === "searchable" ? <CheckCircle2 size={14} /> : <FileText size={14} />}
                {processingStatus[item.index_status]}
              </span>
            </div>
            <span className="material-format">{item.format.toUpperCase()}</span>
            <div className="material-row-actions">
              {item.manifest.type === "calendar_plan" && item.format === "xlsx" && <Button variant="outline" size="sm"
                disabled={Boolean(exporting)} onClick={() => void download(item, true)}>
                {exporting?.id === item.id && exporting.calendar ? <LoaderCircle size={16} className="spin" /> : <Download size={16} />}Скачать .ics
              </Button>}
              <Button variant="outline" size="sm" disabled={Boolean(exporting)} onClick={() => void download(item)}>
                {exporting?.id === item.id && !exporting.calendar ? <LoaderCircle size={16} className="spin" /> : <Download size={16} />}Скачать оригинал
              </Button>
            </div>
          </li>)}
        </ul> : <p className="materials-section-empty muted">{shared ? "Общих материалов пока нет." : "У этой группы пока нет материалов."}</p>}
      </section>;
    })}
    {uploadTo && data && <MaterialForm scope={scope} shared={uploadTo === "shared"} limit={data.max_file_mb}
      defaults={data.materials.find(item => item.manifest.education_level)?.manifest}
      close={() => setUploadTo(undefined)} onUploaded={onUploaded} />}
  </>;
}

function MaterialForm({ scope, shared, limit, defaults, close, onUploaded }: {
  scope: Course;
  shared: boolean;
  limit: number;
  defaults?: Material["manifest"];
  close: () => void;
  onUploaded: (material: Material) => void;
}) {
  const [id] = useState(() => crypto.randomUUID());
  const [file, setFile] = useState<File>();
  const [title, setTitle] = useState("");
  const [type, setType] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string>();

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!file || pending) return;
    setError(undefined);
    if (!/\.(pdf|pptx|docx|txt|xlsx)$/i.test(file.name)) {
      setError("Выберите PDF, PPTX, DOCX, TXT или XLSX для календарного плана.");
      return;
    }
    if (/\.xlsx$/i.test(file.name) && type !== "calendar_plan") {
      setError("Для XLSX выберите тип «Календарный план».");
      return;
    }
    if (!file.size || file.size > limit * 1024 * 1024) {
      setError(file.size ? `Файл превышает лимит ${limit} МБ.` : "Файл пуст.");
      return;
    }
    const form = new FormData(event.currentTarget);
    const text = (name: string) => String(form.get(name) ?? "").trim() || undefined;
    const number = (name: string) => text(name) ? Number(text(name)) : undefined;
    const metadata: MaterialMetadata = {
      course_id: scope.course_id, group_id: scope.group_id, shared, id: text("id") ?? id, title: title.trim(),
      type: text("type") ?? "", education_level: text("education_level") as MaterialMetadata["education_level"],
      language: text("language") ?? "ru",
      topic_tags: [...new Set((text("topic_tags") ?? "").split(/[,\n]+/).map(tag => tag.trim()).filter(Boolean))],
      lecture: number("lecture"), seminar: number("seminar"), taught_on: text("taught_on"),
      program_code: text("program_code"), program_profile: text("program_profile"), semester: number("semester"),
      notes: text("notes"), access: text("access") as MaterialMetadata["access"],
      source_family_id: text("source_family_id"), derived_from: text("derived_from"),
      authority: text("authority"), url: text("url"),
    };
    if (!metadata.title) {
      setError("Укажите название материала.");
      return;
    }
    setPending(true);
    try {
      onUploaded(await api.uploadMaterial(file, metadata));
    } catch (reason) {
      setError(errorText(reason));
      setPending(false);
    }
  }

  return <Dialog title={shared ? "Загрузить общий материал" : "Загрузить материал для группы"} onClose={() => { if (!pending) close(); }}>
    <form className="material-form" onSubmit={submit}>
      <p className="muted">{scope.course} · {shared ? "Все группы" : scope.study_group}</p>
      <fieldset disabled={pending}>
        <label className="material-file">Файл<input type="file" accept={fileTypes} required onChange={event => {
          const next = event.target.files?.[0];
          setFile(next);
          setError(undefined);
          if (next && /\.xlsx$/i.test(next.name)) setType("calendar_plan");
          if (next && (!title || title === file?.name.replace(/\.[^.]+$/, ""))) {
            setTitle(next.name.replace(/\.[^.]+$/, "").slice(0, 200));
          }
        }} /><small>PDF, PPTX, DOCX, TXT, XLSX для плана · до {limit} МБ</small></label>
        <label>Название<input name="title" value={title} onChange={event => setTitle(event.target.value)} maxLength={200} required /></label>
        <div className="material-fields">
          <label>Тип материала<Select name="type" required value={type} onChange={event => setType(event.target.value)}>
            <option value="" disabled>Выберите тип</option>
            {Object.entries(types).map(([type, label]) => <option value={type} key={type}>{label}</option>)}
          </Select></label>
          <label>Уровень образования<Select name="education_level" required defaultValue={defaults?.education_level ?? ""}>
            <option value="" disabled>Выберите уровень</option>
            <option value="spo">Среднее профессиональное</option>
            <option value="bachelor">Бакалавриат</option>
            <option value="master">Магистратура</option>
          </Select></label>
        </div>
        <div className="material-fields">
          <label>Язык<input name="language" defaultValue="ru" maxLength={20} pattern="[a-z]{2,3}(-[A-Za-z0-9]{2,8})*" required /></label>
          <label>Темы<input name="topic_tags" placeholder="Например, HHI, бюджет" maxLength={5000} /></label>
        </div>
        <div className="material-fields material-fields-numbered">
          <label>№ лекции<input type="number" name="lecture" min={1} step={1} /></label>
          <label>№ семинара<input type="number" name="seminar" min={1} step={1} /></label>
          <label>Дата занятия<input type="date" name="taught_on" /></label>
        </div>
        <details className="material-details">
          <summary>Учебная программа</summary>
          <div className="material-fields">
            <label>Код программы<input name="program_code" defaultValue={defaults?.program_code} maxLength={100} /></label>
            <label>Профиль<input name="program_profile" defaultValue={defaults?.program_profile} maxLength={200} /></label>
            <label>Семестр<input type="number" name="semester" min={1} step={1} defaultValue={defaults?.semester} /></label>
            <label>Примечание<input name="notes" maxLength={2000} /></label>
          </div>
        </details>
        <details className="material-details">
          <summary>Идентификаторы и источник</summary>
          <div className="material-fields">
            <label>ID материала<input name="id" defaultValue={id} maxLength={100} required /></label>
            <label>Семейство источников<input name="source_family_id" maxLength={100} /></label>
            <label>На основе материала (ID)<input name="derived_from" maxLength={100} /></label>
            <label>Статус доступа<Select name="access" defaultValue="teacher_only_pending_review">
              <option value="teacher_only_pending_review">Для преподавателя, на проверке</option>
              <option value="draft_teacher_review">Черновик на проверке</option>
            </Select></label>
            <label>Статус источника<input name="authority" list="material-authority" maxLength={100} />
              <datalist id="material-authority"><option value="derived_unapproved">Производный, без утверждения</option>
                <option value="supplementary_literature">Дополнительная литература</option></datalist>
            </label>
            <label>Ссылка на источник<input type="url" name="url" /></label>
          </div>
        </details>
      </fieldset>
      {error && <ErrorState message={error} />}
      <div className="material-actions">
        <Button type="button" variant="outline" onClick={close} disabled={pending}>Отмена</Button>
        <Button type="submit" disabled={pending}>
          {pending ? <LoaderCircle size={17} className="spin" /> : <Upload size={17} />}
          {pending ? "Обрабатываем файл…" : "Загрузить"}
        </Button>
      </div>
    </form>
  </Dialog>;
}
