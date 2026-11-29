"use client";

import { ArrowDown, ArrowUp, Download, FilePenLine, LoaderCircle, Plus, Trash2 } from "lucide-react";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { api, errorText, type Approval, type DraftEdits, type ExportStatus } from "@/lib/api";
import { TIME_ZONE } from "@/lib/dates";
import type { Action, DraftKind, LessonStage, Slide, SourceLink, Teacher } from "@/lib/types";
import { citationId, cn } from "@/lib/utils";
import { Markdown, SourceLinks, SourcePreview } from "./agent-results";
import { Dialog, ErrorState, Select, Skeleton } from "./shared";

const kinds: Record<DraftKind, string> = {
  lecture: "План занятия", assignment: "Задание", announcement: "Объявление", presentation: "Презентация",
};
const statuses = { pending: "Черновик", confirmed: "Опубликовано", cancelled: "Закрытая версия", expired: "Срок истёк" };

function dueInput(value?: string | null) {
  if (!value) return "";
  return new Intl.DateTimeFormat("sv-SE", {
    timeZone: TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
  }).format(new Date(value)).replace(" ", "T");
}

export function LessonWorkspace({ teacher, launch }: { teacher: Teacher; launch: (action: Action) => void }) {
  const router = useRouter();
  const requested = useSearchParams().get("draft");
  const [list, setList] = useState<Approval[]>();
  const [listError, setListError] = useState("");
  const [revision, refresh] = useState(0);
  const [loaded, setLoaded] = useState<{ id: string; draft?: Approval; versions?: Approval[]; error?: string }>();
  const id = requested ?? list?.[0]?.approval_id;
  const current = loaded?.id === id ? loaded : undefined;

  useEffect(() => {
    const controller = new AbortController();
    api.drafts(controller.signal).then(
      result => { if (!controller.signal.aborted) { setList(result.drafts); setListError(""); } },
      error => { if (!controller.signal.aborted) setListError(errorText(error)); },
    );
    return () => controller.abort();
  }, [revision]);

  useEffect(() => {
    if (!id) return;
    const selected = id;
    const controller = new AbortController();
    async function load() {
      try {
        const draft = await api.draft(selected, controller.signal);
        if (!draft.preview.draft_id) throw new Error("Черновик не найден");
        const history = await api.versions(draft.preview.draft_id, controller.signal);
        if (!controller.signal.aborted) setLoaded({ id: selected, draft, versions: history.drafts });
      } catch (error) {
        if (!controller.signal.aborted) setLoaded({ id: selected, error: errorText(error) });
      }
    }
    void load();
    return () => controller.abort();
  }, [id, revision]);

  function open(next: string) {
    router.replace(`/drafts?draft=${encodeURIComponent(next)}`, { scroll: false });
  }

  return <div className="page-content lesson-workspace">
    <header className="draft-page-header"><h1>Черновики</h1><div className="draft-actions">
      <Button variant="outline" size="sm" onClick={() => launch("prepare")}>План занятия</Button>
      <Button variant="outline" size="sm" onClick={() => launch("assignment")}>Задание</Button>
      <Button variant="outline" size="sm" onClick={() => launch("presentation")}>Презентация</Button>
      <Button variant="outline" size="sm" onClick={() => launch("announcement")}>Объявление</Button>
    </div></header>
    <div className="draft-layout">
      <aside className="draft-list" aria-label="Список черновиков">
        {listError && <ErrorState message={listError} retry={() => refresh(value => value + 1)} />}
        {!list && !listError && <Skeleton className="context-skeleton" />}
        {list?.length === 0 && <p className="muted">Здесь появятся материалы, созданные с ассистентом.</p>}
        {list?.map(item => <button className={cn("draft-list-item", item.preview.draft_id === current?.draft?.preview.draft_id && "active")}
          type="button" key={item.approval_id} onClick={() => open(item.approval_id)}>
          <FilePenLine size={17} /><span><strong>{item.preview.title}</strong><small>{kinds[item.preview.kind as DraftKind]} · {statuses[item.status]}</small></span>
        </button>)}
      </aside>
      {current?.error && <ErrorState message={current.error} retry={() => refresh(value => value + 1)} />}
      {id && !current && <Skeleton className="page-skeleton" />}
      {current?.draft && <DraftEditor key={`${current.draft.approval_id}/${current.draft.status}`} draft={current.draft}
        versions={current.versions ?? []} teacher={teacher} open={open} onChange={result => {
          setLoaded({ id: result.approval_id, draft: result, versions: current.versions });
          open(result.approval_id);
          refresh(value => value + 1);
        }} />}
    </div>
  </div>;
}

function BlockEditor<T extends Slide>({ items, label, add, onChange }: {
  items: T[]; label: "Этап" | "Слайд"; add: () => T; onChange: (value: T[]) => void;
}) {
  const steps = label === "Этап";
  function change(index: number, item: T) { onChange(items.map((current, position) => position === index ? item : current)); }
  function move(index: number, direction: -1 | 1) {
    const next = [...items];
    const destination = index + direction;
    [next[index], next[destination]] = [next[destination], next[index]];
    onChange(next);
  }
  return <section className="draft-blocks">
    {items.map((item, index) => <section className="draft-block" key={index} aria-label={`${label} ${index + 1}`}>
      <header><strong>{label} {index + 1}</strong><div className="draft-actions">
        <Button type="button" size="icon" variant="ghost" aria-label={`Переместить вверх ${index + 1}`} disabled={!index} onClick={() => move(index, -1)}><ArrowUp size={16} /></Button>
        <Button type="button" size="icon" variant="ghost" aria-label={`Переместить вниз ${index + 1}`} disabled={index === items.length - 1} onClick={() => move(index, 1)}><ArrowDown size={16} /></Button>
        <Button type="button" size="icon" variant="ghost" aria-label={`Удалить ${index + 1}`} disabled={items.length === 1} onClick={() => onChange(items.filter((_, position) => position !== index))}><Trash2 size={16} /></Button>
      </div></header>
      <div className="draft-field-row"><label>Заголовок<input required maxLength={200} value={item.title} onChange={event => change(index, { ...item, title: event.target.value })} /></label>
        {steps && "minutes" in item && <label>Минуты<input type="number" required min={1} max={1440} value={Number(item.minutes) || ""} onChange={event => change(index, { ...item, minutes: Number(event.target.value) })} /></label>}
      </div>
      <label>Содержание<textarea required rows={3} maxLength={steps ? 2500 : 800} value={item.body} onChange={event => change(index, { ...item, body: event.target.value })} /></label>
    </section>)}
    <Button type="button" variant="outline" size="sm" disabled={items.length >= (steps ? 18 : 15)} onClick={() => onChange([...items, add()])}><Plus size={16} />{steps ? "Добавить этап" : "Добавить слайд"}</Button>
  </section>;
}

function DraftEditor({ draft, versions, teacher, open, onChange }: {
  draft: Approval; versions: Approval[]; teacher: Teacher; open: (id: string) => void; onChange: (result: Approval) => void;
}) {
  const { preview, approval_id: id } = draft;
  const kind = preview.kind as DraftKind;
  const [edits, setEdits] = useState<DraftEdits>({ title: preview.title, lesson_plan: preview.lesson_plan, slides: preview.slides, body: preview.body, event_date: preview.event_date });
  const [deadline, setDeadline] = useState(() => dueInput(preview.due_at));
  const [rubric, setRubric] = useState<[string, number][]>(() => Object.entries(preview.rubric ?? {}));
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [showPreview, setShowPreview] = useState(false);
  const [source, setSource] = useState<SourceLink | null>(null);
  const [exportStatus, setExportStatus] = useState<ExportStatus>("idle");
  const [exportCheck, setExportCheck] = useState(0);
  const editable = draft.status === "pending";
  const scope = teacher.teaching.find(pair => pair.course_id === draft.scope.course_id && pair.group_id === draft.scope.group_id);
  const sources = preview.sources ?? (preview.evidence_chunk_ids ?? []).map(chunk => ({ id: `chunk-${chunk}`, title: `Фрагмент ${chunk}` }));
  const plan = edits.lesson_plan;
  const slides = edits.slides;

  useEffect(() => {
    if (!preview.slides) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function check() {
      try {
        const { status } = await api.exportStatus(id, controller.signal);
        if (!controller.signal.aborted) {
          setExportStatus(status);
          if (status === "pending" || status === "running") timer = setTimeout(check, 750);
        }
      } catch (reason) {
        if (!controller.signal.aborted) setError(errorText(reason));
      }
    }
    void check();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [exportCheck, id, preview.slides]);

  function update(changes: DraftEdits) { setEdits(values => ({ ...values, ...changes })); setDirty(true); setError(""); }

  async function save(event: FormEvent) {
    event.preventDefault();
    const content = plan ? { lesson_plan: plan } : slides ? { slides } : { body: edits.body };
    const changes: DraftEdits = { title: edits.title, ...content };
    if (kind === "assignment") {
      const entries = rubric.map(([description, points]) => [description.trim(), points] as const);
      if (entries.some(([description]) => !description) || new Set(entries.map(([description]) => description)).size !== entries.length) {
        setError("У каждого критерия должно быть уникальное название.");
        return;
      }
      changes.due_at = deadline ? `${deadline}:00+09:00` : null;
      changes.rubric = entries.length ? Object.fromEntries(entries) : null;
    }
    if (kind === "announcement") changes.event_date = edits.event_date || null;
    setBusy(true);
    setError("");
    try { onChange(await api.revise(id, changes)); }
    catch (reason) { setError(errorText(reason)); }
    finally { setBusy(false); }
  }

  async function publish() {
    setBusy(true);
    setError("");
    try { onChange(await api.decide(id, true)); }
    catch (reason) { setError(errorText(reason)); }
    finally { setBusy(false); }
  }

  async function exportDeck() {
    setBusy(true);
    setError("");
    try { setExportStatus((await api.startExport(id)).status); setExportCheck(value => value + 1); }
    catch (reason) { setError(errorText(reason)); }
    finally { setBusy(false); }
  }

  return <article className="draft-editor">
    <header className="draft-editor-header"><div><h2>{preview.title}</h2><p className="muted">{kinds[kind]} · {scope?.course ?? draft.scope.course_id} · {scope?.study_group ?? draft.scope.group_id}</p></div>
      <Select aria-label="Версия черновика" value={id} onChange={event => open(event.target.value)}>
        {versions.map(version => <option key={version.approval_id} value={version.approval_id}>Версия {version.preview.draft_version} · {statuses[version.status]}</option>)}
      </Select>
    </header>
    <form onSubmit={save}>
      <fieldset disabled={!editable || busy} className="draft-fields">
        <label>Название<input required maxLength={200} value={edits.title ?? ""} onChange={event => update({ title: event.target.value })} /></label>
        {plan && <><label>Учебные цели<textarea required rows={3} maxLength={2500} value={plan.goals} onChange={event => update({ lesson_plan: { ...plan, goals: event.target.value } })} /></label>
          <h3>Этапы занятия <small>{plan.stages.reduce((total, stage) => total + stage.minutes, 0)} мин.</small></h3>
          <BlockEditor<LessonStage> items={plan.stages} label="Этап" add={() => ({ title: "", body: "", minutes: 10 })} onChange={stages => update({ lesson_plan: { ...plan, stages } })} />
          <label>Домашнее задание<textarea rows={3} maxLength={2500} value={plan.homework ?? ""} onChange={event => update({ lesson_plan: { ...plan, homework: event.target.value || null } })} /></label></>}
        {slides && <BlockEditor items={slides} label="Слайд" add={() => ({ title: "", body: "" })} onChange={items => update({ slides: items })} />}
        {!plan && !slides && <label>Текст<textarea required rows={12} maxLength={16000} value={edits.body ?? ""} onChange={event => update({ body: event.target.value })} /></label>}
        {kind === "announcement" && <label>Дата события<input type="date" value={edits.event_date ?? ""} onChange={event => update({ event_date: event.target.value })} /></label>}
        {kind === "assignment" && <><label>Срок сдачи по Якутску<input type="datetime-local" value={deadline} onChange={event => { setDeadline(event.target.value); setDirty(true); }} /></label>
          <h3>Критерии оценивания</h3>
          {rubric.map(([name, points], index) => <div className="draft-field-row" key={index}>
            <label>Критерий<input required maxLength={200} value={name} onChange={event => { setRubric(values => values.map((item, i) => i === index ? [event.target.value, points] : item)); setDirty(true); }} /></label>
            <label>Баллы<input type="number" required min={1} max={100} value={points || ""} onChange={event => { setRubric(values => values.map((item, i) => i === index ? [name, Number(event.target.value)] : item)); setDirty(true); }} /></label>
            <Button type="button" size="icon" variant="ghost" aria-label="Удалить критерий" onClick={() => { setRubric(values => values.filter((_, i) => i !== index)); setDirty(true); }}><Trash2 size={16} /></Button>
          </div>)}
          <Button type="button" variant="outline" size="sm" disabled={rubric.length >= 20} onClick={() => { setRubric(values => [...values, ["", 1]]); setDirty(true); }}><Plus size={16} />Добавить критерий</Button></>}
      </fieldset>
      {sources.length > 0 && <section className="draft-sources"><h3>Источники</h3><SourceLinks sources={sources} onOpen={setSource} /></section>}
      {!showPreview && error && <ErrorState message={error} />}
      <footer className="draft-actions draft-footer">
        {editable && <Button type="submit" disabled={!dirty || busy}>Сохранить версию</Button>}
        <Button type="button" variant="outline" disabled={dirty || busy} onClick={() => setShowPreview(true)}>Предпросмотр</Button>
        {slides && (exportStatus === "succeeded" && !dirty ? <Button variant="outline" asChild><a href={api.exportUrl(id)}><Download size={16} />Скачать PPTX</a></Button>
          : <Button type="button" variant="outline" disabled={dirty || busy || exportStatus === "pending" || exportStatus === "running"} onClick={exportDeck}>
            {exportStatus === "pending" || exportStatus === "running" ? <><LoaderCircle size={16} className="spin" />Готовим PPTX…</> : exportStatus === "failed" ? "Повторить экспорт" : "Экспорт PPTX"}
          </Button>)}
      </footer>
    </form>
    {showPreview && <Dialog title={preview.title ?? "Предпросмотр"} onClose={() => { if (!busy) { setShowPreview(false); setError(""); } }}>
      <div className="source-body"><Markdown>{preview.body ?? ""}</Markdown>
        {kind === "assignment" && preview.due_at && <p>Срок сдачи по Якутску · {dueInput(preview.due_at).replace("T", " ")}</p>}
        {preview.rubric && <ul>{Object.entries(preview.rubric).map(([name, points]) => <li key={name}>{name} · {points} балл.</li>)}</ul>}
        {kind === "announcement" && preview.event_date && <p>Дата события · {preview.event_date}</p>}
        {error && <ErrorState message={error} />}
        {editable && !draft.can_confirm && <p className="muted">Укажите срок сдачи перед публикацией.</p>}
        {editable && <div className="draft-actions"><Button disabled={busy || !draft.can_confirm} onClick={publish}>Подтвердить публикацию</Button></div>}
      </div>
    </Dialog>}
    {source && <SourcePreview key={citationId(source)} source={source} onClose={() => setSource(null)} />}
  </article>;
}
