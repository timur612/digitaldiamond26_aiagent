"use client";

import { ArrowDown, ArrowUp, Download, FilePenLine, LoaderCircle, Plus, Trash2 } from "lucide-react";
import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { api, ApiError, errorText, type Approval, type DraftEdits, type ExportStatus } from "@/lib/api";
import { draftCitationIds, editCitationText, restoreCitationText } from "@/lib/citations";
import { TIME_ZONE } from "@/lib/dates";
import type { DraftKind, Lesson, LessonStage, Slide, SourceLink, Teacher } from "@/lib/types";
import { citationId, cn, scopeOf } from "@/lib/utils";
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

export function LessonWorkspace({ teacher, lesson, kind, requested, open }: {
  teacher: Teacher; lesson: Lesson; kind: Exclude<DraftKind, "announcement">;
  requested: string | null; open: (id?: string) => void;
}) {
  const [list, setList] = useState<Approval[]>();
  const [listError, setListError] = useState("");
  const [revision, refresh] = useState(0);
  const [instructions, setInstructions] = useState("");
  const [pending, setPending] = useState(false);
  const [operationError, setOperationError] = useState("");
  const [removeTarget, setRemoveTarget] = useState<Approval>();
  const [removeError, setRemoveError] = useState("");
  const [removing, setRemoving] = useState(false);
  const [removedSelection, setRemovedSelection] = useState<string>();
  const request = useRef<AbortController | null>(null);
  const [loaded, setLoaded] = useState<{ id: string; draft?: Approval; versions?: Approval[]; error?: string }>();
  const drafts = list?.filter(item => item.preview.kind === kind && item.lesson_id === lesson.id);
  const unlinked = list?.filter(item => item.preview.kind === kind && !item.lesson_id) ?? [];
  const id = (requested !== removedSelection ? requested : null) ?? drafts?.[0]?.approval_id;
  const current = loaded?.id === id ? loaded : undefined;
  useEffect(() => () => request.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    api.lessonDrafts(lesson.id, controller.signal).then(
      result => { if (!controller.signal.aborted) { setList(result.drafts); setListError(""); } },
      error => { if (!controller.signal.aborted) setListError(errorText(error)); },
    );
    return () => controller.abort();
  }, [lesson.id, revision]);

  useEffect(() => {
    if (!id) return;
    const selected = id;
    const controller = new AbortController();
    async function load() {
      try {
        const draft = await api.draft(selected, controller.signal);
        if (!draft.preview.draft_id || draft.preview.kind !== kind
          || draft.scope.course_id !== lesson.course_id || draft.scope.group_id !== lesson.group_id
          || (draft.lesson_id && draft.lesson_id !== lesson.id)) throw new Error("Черновик не относится к выбранной паре и вкладке.");
        const history = await api.versions(draft.preview.draft_id, controller.signal);
        if (!controller.signal.aborted) setLoaded({ id: selected, draft, versions: history.drafts });
      } catch (error) {
        if (!controller.signal.aborted) setLoaded({ id: selected, error: errorText(error) });
      }
    }
    void load();
    return () => controller.abort();
  }, [id, kind, lesson.id, lesson.course_id, lesson.group_id, revision]);

  function changed(result: Approval) {
    setLoaded({ id: result.approval_id, draft: result, versions: current?.versions });
    open(result.approval_id);
    refresh(value => value + 1);
  }

  async function generate(event: FormEvent) {
    event.preventDefault();
    const controller = new AbortController();
    request.current = controller;
    setPending(true);
    setOperationError("");
    try {
      const prompt = kind === "lecture" ? "Подготовь план занятия" : kind === "assignment" ? "Подготовь задание" : "Подготовь презентацию";
      const draft = await api.generateDraft({
        action: "draft", kind, scope: scopeOf(lesson), lesson_id: lesson.id,
        title: `${kinds[kind]} · ${lesson.title}`.slice(0, 200),
        instructions: [`${prompt} по теме «${lesson.title}».`, instructions.trim()].filter(Boolean).join("\n\n"),
      }, controller.signal);
      if (!controller.signal.aborted) { setInstructions(""); changed(draft); }
    } catch (error) {
      if (!controller.signal.aborted) setOperationError(errorText(error));
    } finally {
      if (!controller.signal.aborted) setPending(false);
    }
  }

  async function attach(draft: Approval) {
    setPending(true);
    setOperationError("");
    try { changed(await api.attachDraft(lesson.id, draft.approval_id)); }
    catch (error) { setOperationError(errorText(error)); }
    finally { setPending(false); }
  }

  async function remove() {
    if (!removeTarget || removing) return;
    setRemoving(true);
    setRemoveError("");
    try {
      await api.removeLessonMaterial(lesson.id, removeTarget.approval_id);
      const root = removeTarget.preview.draft_id ?? removeTarget.approval_id;
      setList(items => items?.filter(item => (item.preview.draft_id ?? item.approval_id) !== root));
      if (id === removeTarget.approval_id || current?.draft?.preview.draft_id === root) {
        setRemovedSelection(id);
        setLoaded(undefined);
        open();
      }
      setRemoveTarget(undefined);
      refresh(value => value + 1);
    } catch (error) {
      setRemoveError(errorText(error));
      if (error instanceof ApiError && (error.status === 404 || error.status === 409)) refresh(value => value + 1);
    } finally {
      setRemoving(false);
    }
  }

  const selectedDraft = current?.draft;
  return <section className="draft-layout">
      <aside className="draft-list" aria-label="Список черновиков">
        <form className="lesson-draft-create" onSubmit={generate}>
          <label>Пожелания к черновику<textarea maxLength={2000} rows={2} value={instructions} disabled={pending} onChange={event => setInstructions(event.target.value)} /></label>
          <Button type="submit" size="sm" disabled={pending}>{pending ? <LoaderCircle size={16} className="spin" /> : <Plus size={16} />}Создать с ассистентом</Button>
        </form>
        {operationError && <ErrorState message={operationError} />}
        {listError && <ErrorState message={listError} retry={() => refresh(value => value + 1)} />}
        {!list && !listError && <Skeleton className="context-skeleton" />}
        {drafts?.length === 0 && <p className="muted">На этой вкладке пока нет материалов.</p>}
        {drafts?.map(item => {
          const label = item.status === "confirmed" ? "Удалить публикацию" : "Удалить черновик";
          return <div className="draft-list-row" key={item.approval_id}>
            <button className={cn("draft-list-item", item.preview.draft_id === selectedDraft?.preview.draft_id && "active")}
              type="button" onClick={() => open(item.approval_id)}>
              <FilePenLine size={17} /><span><strong>{item.preview.title}</strong><small>{kinds[item.preview.kind as DraftKind]} · {statuses[item.status]}</small></span>
            </button>
            <Button className="delete-material" variant="ghost" size="icon" title={label} aria-label={`${label} «${item.preview.title}»`}
              disabled={pending} onClick={() => { setRemoveTarget(item); setRemoveError(""); }}><Trash2 size={17} /></Button>
          </div>;
        })}
        {unlinked.length > 0 && <details className="lesson-unlinked">
          <summary>Черновики без пары</summary>
          {unlinked.map(item => <button className="draft-list-item" type="button" key={item.approval_id} onClick={() => open(item.approval_id)}>{item.preview.title}</button>)}
        </details>}
      </aside>
      {current?.error && <ErrorState message={current.error} retry={() => refresh(value => value + 1)} />}
      {id && !current && <Skeleton className="page-skeleton" />}
      {selectedDraft && (selectedDraft.lesson_id ? <DraftEditor key={`${selectedDraft.approval_id}/${selectedDraft.status}`} draft={selectedDraft}
        versions={current?.versions ?? []} teacher={teacher} open={open} onChange={changed} />
        : <article className="draft-editor lesson-link-prompt"><h2>{selectedDraft.preview.title}</h2><Markdown>{selectedDraft.preview.body ?? ""}</Markdown>
          <Button disabled={pending} onClick={() => attach(selectedDraft)}>Привязать к этой паре</Button>
        </article>)}
      {removeTarget && <Dialog title={removeTarget.status === "confirmed" ? "Удалить публикацию?" : "Удалить черновик?"}
        onClose={() => { if (!removing) setRemoveTarget(undefined); }}>
        <div className="delete-material-dialog">
          <p>«{removeTarget.preview.title}» исчезнет из материалов пары{removeTarget.status === "confirmed" && " и поиска"}.</p>
          {removeError && <ErrorState message={removeError} />}
          <div className="material-actions">
            <Button variant="outline" onClick={() => setRemoveTarget(undefined)} disabled={removing}>Отмена</Button>
            <Button className="delete-material-confirm" onClick={() => void remove()} disabled={removing}>
              {removing ? <LoaderCircle size={16} className="spin" /> : <Trash2 size={16} />}Удалить
            </Button>
          </div>
        </div>
      </Dialog>}
  </section>;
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

export function DraftEditor({ draft, versions, teacher, open, onChange }: {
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
  const [resolvedSources, setResolvedSources] = useState<Record<string, SourceLink>>({});
  const [textEdit, setTextEdit] = useState<ReturnType<typeof editCitationText>>();
  const textLabel = useId();
  const [exportStatus, setExportStatus] = useState<ExportStatus>("idle");
  const [exportCheck, setExportCheck] = useState(0);
  const editable = draft.status === "pending";
  const scope = teacher.teaching.find(pair => pair.course_id === draft.scope.course_id && pair.group_id === draft.scope.group_id);
  const plan = edits.lesson_plan;
  const slides = edits.slides;
  const body = edits.body ?? "";
  const assignment = kind === "assignment";
  const inlineIds = assignment ? draftCitationIds(body) : [];
  const citationEditor = !plan && !slides && (inlineIds.length > 0 || textEdit !== undefined);
  const sourceMap = new Map((preview.sources ?? []).map(item => [citationId(item), item]));
  const missingSources = [...new Set([...inlineIds, ...(preview.evidence_chunk_ids ?? []).map(chunk => `chunk-${chunk}`)])]
    .filter(id => !sourceMap.has(id));
  const lookup = assignment ? missingSources.sort().join(",") : "";
  for (const id of missingSources) sourceMap.set(id, resolvedSources[id] ?? { id, title: "Источник" });
  const sources = [...sourceMap.values()];
  const citations = assignment ? { sources: sourceMap, onOpen: setSource } : undefined;

  useEffect(() => {
    if (!lookup) return;
    const controller = new AbortController();
    const ids = lookup.split(",");
    async function resolve() {
      for (let index = 0; index < ids.length && !controller.signal.aborted; index += 5) {
        const responses = await Promise.allSettled(ids.slice(index, index + 5).map(async id => (
          [id, await api.source(id, controller.signal)] as const
        )));
        if (controller.signal.aborted) return;
        const found = Object.fromEntries(responses.flatMap(item => item.status === "fulfilled" ? [item.value] : []));
        if (Object.keys(found).length) setResolvedSources(items => ({ ...items, ...found }));
      }
    }
    void resolve();
    return () => controller.abort();
  }, [lookup]);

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
    if (!plan && !slides && body.length > 16_000) {
      setError("Текст не может превышать 16 000 символов.");
      return;
    }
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
      <div className="draft-fields">
        <fieldset disabled={!editable || busy} className="draft-fields">
          <label>Название<input required maxLength={200} value={edits.title ?? ""} onChange={event => update({ title: event.target.value })} /></label>
          {plan && <><label>Учебные цели<textarea required rows={3} maxLength={2500} value={plan.goals} onChange={event => update({ lesson_plan: { ...plan, goals: event.target.value } })} /></label>
            <h3>Этапы занятия <small>{plan.stages.reduce((total, stage) => total + stage.minutes, 0)} мин.</small></h3>
            <BlockEditor<LessonStage> items={plan.stages} label="Этап" add={() => ({ title: "", body: "", minutes: 10 })} onChange={stages => update({ lesson_plan: { ...plan, stages } })} />
            <label>Домашнее задание<textarea rows={3} maxLength={2500} value={plan.homework ?? ""} onChange={event => update({ lesson_plan: { ...plan, homework: event.target.value || null } })} /></label></>}
          {slides && <BlockEditor items={slides} label="Слайд" add={() => ({ title: "", body: "" })} onChange={items => update({ slides: items })} />}
          {!plan && !slides && !citationEditor &&
            <label>Текст<textarea required rows={12} maxLength={16000} value={body} onChange={event => update({ body: event.target.value })} /></label>}
          {kind === "announcement" && <label>Дата события<input type="date" value={edits.event_date ?? ""} onChange={event => update({ event_date: event.target.value })} /></label>}
        </fieldset>
        {citationEditor && <section className="assignment-text">
          <div className="assignment-text-header">
            <h3 id={textLabel}>Текст</h3>
            {editable && <Button variant="outline" size="sm" disabled={busy} onClick={() => setTextEdit(textEdit ? undefined : editCitationText(body, sourceMap))}>
              {textEdit ? "Готово" : "Редактировать текст"}
            </Button>}
          </div>
          {textEdit ? <textarea aria-labelledby={textLabel} required disabled={busy} rows={12} value={textEdit.text} onChange={event => {
            const text = event.target.value;
            setTextEdit({ ...textEdit, text });
            update({ body: restoreCitationText(text, textEdit.references) });
          }} /> : <div className="assignment-text-preview"><Markdown citations={citations}>{body}</Markdown></div>}
        </section>}
        {assignment && <fieldset disabled={!editable || busy} className="draft-fields">
            <label>Срок сдачи по Якутску<input type="datetime-local" value={deadline} onChange={event => { setDeadline(event.target.value); setDirty(true); }} /></label>
            <h3>Критерии оценивания</h3>
            {rubric.map(([name, points], index) => <div className="draft-field-row" key={index}>
              <label>Критерий<input required maxLength={200} value={name} onChange={event => { setRubric(values => values.map((item, i) => i === index ? [event.target.value, points] : item)); setDirty(true); }} /></label>
              <label>Баллы<input type="number" required min={1} max={100} value={points || ""} onChange={event => { setRubric(values => values.map((item, i) => i === index ? [name, Number(event.target.value)] : item)); setDirty(true); }} /></label>
              <Button type="button" size="icon" variant="ghost" aria-label="Удалить критерий" onClick={() => { setRubric(values => values.filter((_, i) => i !== index)); setDirty(true); }}><Trash2 size={16} /></Button>
            </div>)}
            <Button type="button" variant="outline" size="sm" disabled={rubric.length >= 20} onClick={() => { setRubric(values => [...values, ["", 1]]); setDirty(true); }}><Plus size={16} />Добавить критерий</Button>
        </fieldset>}
      </div>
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
      <div className="source-body"><Markdown citations={citations}>{preview.body ?? ""}</Markdown>
        {kind === "assignment" && preview.due_at && <p>Срок сдачи по Якутску · {dueInput(preview.due_at).replace("T", " ")}</p>}
        {preview.rubric && <ul>{Object.entries(preview.rubric).map(([name, points]) => <li key={name}>{name} · {points} балл.</li>)}</ul>}
        {kind === "announcement" && preview.event_date && <p>Дата события · {preview.event_date}</p>}
        {error && <ErrorState message={error} />}
        {editable && !draft.can_confirm && <p className="muted">Укажите срок сдачи перед публикацией.</p>}
        {editable && <div className="draft-actions"><Button disabled={busy || !draft.can_confirm} onClick={publish}>Подтвердить публикацию</Button></div>}
      </div>
    </Dialog>}
    {source && <SourcePreview key={citationId(source)} source={source} highlight={assignment} onClose={() => setSource(null)} />}
  </article>;
}
