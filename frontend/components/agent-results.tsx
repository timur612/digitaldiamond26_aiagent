"use client";

import { Check, ChevronDown, ChevronLeft, ChevronRight, Circle, CircleAlert, Download, ExternalLink, FileText, LoaderCircle, Workflow } from "lucide-react";
import type { Nodes, Parents, Root } from "mdast";
import Link from "next/link";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Button } from "@/components/ui/button";
import { api, errorText } from "@/lib/api";
import { toArtifact, type AgentProgress } from "@/lib/assistant";
import { chunkReference, citationLabel } from "@/lib/citations";
import { TIME_ZONE } from "@/lib/dates";
import type { AgentResponse, Artifact, Slide, Source, SourceLink, ToolCall } from "@/lib/types";
import { citationId, downloadBlob } from "@/lib/utils";
import { Dialog, ErrorState, IconBox, LessonSummary, Select } from "./shared";

function remarkDraftCitations() {
  function visit(parent: Parents) {
    const children: Nodes[] = parent.children;
    for (let index = 0; index < children.length; index++) {
      const current = children[index];
      if (current.type !== "text" && (current.type !== "inlineCode" || current.value.match(chunkReference)?.[0] !== current.value)) {
        if ("children" in current && current.type !== "link" && current.type !== "linkReference") visit(current);
        continue;
      }
      const pieces: Nodes[] = [];
      let end = 0;
      for (const match of current.value.matchAll(chunkReference)) {
        if (match.index > end) pieces.push({ type: "text", value: current.value.slice(end, match.index) });
        pieces.push({
          type: "link", url: `#${match[1]}`, data: { hProperties: { dataCitation: match[1] } },
          children: [{ type: "text", value: "Источник" }],
        });
        end = match.index + match[0].length;
      }
      if (!pieces.length) continue;
      if (end < current.value.length) pieces.push({ type: "text", value: current.value.slice(end) });
      children.splice(index, 1, ...pieces);
      index += pieces.length - 1;
    }
  }
  return (tree: Root) => visit(tree);
}

export function Markdown({ children, citations }: {
  children: string;
  citations?: { sources: ReadonlyMap<string, SourceLink>; onOpen: (source: SourceLink) => void };
}) {
  return <div className="markdown"><ReactMarkdown remarkPlugins={citations ? [remarkGfm, remarkDraftCitations] : [remarkGfm]} components={{
    a: ({ node, ...props }) => {
      const id = node?.properties.dataCitation;
      if (citations && typeof id === "string") {
        const source = citations.sources.get(id) ?? { id, title: "Источник" };
        return <button className="inline-citation" type="button" onClick={() => citations.onOpen(source)}>[{citationLabel(source)}]</button>;
      }
      return <a {...props} target="_blank" rel="noreferrer" />;
    },
    img: ({ alt }) => <span>{alt}</span>,
    table: ({ node: _node, ...props }) => <div className="markdown-table"><table {...props} /></div>,
  }}>{children}</ReactMarkdown></div>;
}

export function AgentProgressView({ progress, label }: { progress: AgentProgress; label: string }) {
  const searching = progress.searches.length > 0;
  return <div className="agent-progress">
    <p className="agent-progress-status" role="status">
      <LoaderCircle className="spin" size={17} aria-hidden />{searching ? "Идёт поиск материалов…" : label}
    </p>
    {progress.text && <div className="document-preview" aria-live="off"><Markdown>{progress.text}</Markdown></div>}
  </div>;
}

export function PresentationPreview({ slides }: { slides: Slide[] }) {
  const [selected, setSelected] = useState(0);
  const index = Math.min(selected, slides.length - 1);
  const slide = slides[index];
  if (!slide) return null;
  return <section className="presentation-preview" aria-label="Эскиз слайдов">
    <figure className="slide-preview" data-first={index === 0} aria-live="polite">
      <div className="slide-preview-content" tabIndex={0} aria-label="Содержание слайда">
        <h3>{slide.title || "Без заголовка"}</h3>
        <Markdown>{slide.body}</Markdown>
      </div>
    </figure>
    <div className="slide-navigation">
      <Button variant="outline" size="icon" aria-label="Предыдущий слайд" disabled={index === 0}
        onClick={() => setSelected(index - 1)}><ChevronLeft size={17} /></Button>
      <Select aria-label="Выбрать слайд" value={index} onChange={event => setSelected(Number(event.target.value))}>
        {slides.map((item, position) => <option key={position} value={position}>{position + 1} из {slides.length} · {item.title || "Без заголовка"}</option>)}
      </Select>
      <Button variant="outline" size="icon" aria-label="Следующий слайд" disabled={index === slides.length - 1}
        onClick={() => setSelected(index + 1)}><ChevronRight size={17} /></Button>
    </div>
  </section>;
}

export function DownloadDocx({ id, disabled }: { id: string; disabled?: boolean }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");

  async function download() {
    setPending(true);
    setError("");
    try {
      const { file, filename } = await api.approvalDocx(id);
      downloadBlob(file, filename);
    } catch (reason) {
      setError(errorText(reason));
    } finally {
      setPending(false);
    }
  }

  return <>
    <Button variant="outline" size="sm" disabled={disabled || pending} onClick={() => void download()}>
      {pending ? <LoaderCircle size={16} className="spin" /> : <Download size={16} />}Скачать DOCX
    </Button>
    {error && <ErrorState message={error} />}
  </>;
}

const toolStatus = {
  waiting: { label: "Ожидание", icon: Circle },
  running: { label: "Выполняется", icon: LoaderCircle },
  success: { label: "Готово", icon: Check },
  error: { label: "Ошибка", icon: CircleAlert },
};

export function AgentTools({ calls }: { calls: ToolCall[] }) {
  if (!calls.length) return null;
  return <details className="agent-tools">
    <summary><Workflow size={16} />Действия агента <span>{calls.length}</span><ChevronDown size={15} /></summary>
    <ul>{calls.map(call => {
      const { label, icon: Icon } = toolStatus[call.status];
      return <li key={call.name} data-status={call.status}>
        <Icon size={15} className={call.status === "running" ? "spin" : undefined} />
        <span>{call.label} <code>{call.name}</code></span><small>{label}</small>
      </li>;
    })}</ul>
  </details>;
}

function sourceUrl(url: string | undefined) {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return ["http:", "https:"].includes(parsed.protocol) ? parsed.href : null;
  } catch {
    return null;
  }
}

export function SourceLinks({ sources, onOpen }: { sources: SourceLink[]; onOpen: (source: SourceLink) => void }) {
  return <div className="source-links">{sources.map(source => {
    const url = sourceUrl(source.url);
    const id = citationId(source);
    const location = source.pages?.length ? `стр. ${source.pages.join(", ")}` : source.headings?.at(-1);
    const contents = <><FileText size={15} /><span>{source.title}{location && ` · ${location}`}</span>{url && <ExternalLink size={13} />}</>;
    return url
      ? <a key={id} className="source-link" href={url} target="_blank" rel="noreferrer">{contents}</a>
      : <button key={id} className="source-link" type="button" onClick={() => onOpen(source)}>{contents}</button>;
  })}</div>;
}

export function SourcePreview({ source, onClose, highlight = false }: { source: SourceLink; onClose: () => void; highlight?: boolean }) {
  const id = citationId(source);
  const [result, setResult] = useState<{ fragment: Source } | { error: string }>();
  useEffect(() => {
    const controller = new AbortController();
    api.source(id, controller.signal).then(
      fragment => { if (!controller.signal.aborted) setResult({ fragment }); },
      error => { if (!controller.signal.aborted) setResult({ error: errorText(error) }); },
    );
    return () => controller.abort();
  }, [id]);

  const fragment = result && "fragment" in result ? result.fragment : undefined;
  return <Dialog title={fragment?.title ?? source.title} onClose={onClose} side={highlight}><div className="source-body">
    {!result && <p className="muted" role="status">Загружаем источник…</p>}
    {result && "error" in result && <ErrorState message={result.error} />}
    {fragment && <>
      <span className="muted">{[
        fragment.kind === "assignment" ? "Задание" : "Учебный материал",
        fragment.document_version && `Версия ${fragment.document_version}`,
        fragment.pages?.length && `стр. ${fragment.pages.join(", ")}`,
      ].filter(Boolean).join(" · ")}</span>
      {fragment.relative_path && <p className="muted">{fragment.relative_path}</p>}
      {Boolean(fragment.headings?.length) && <p className="muted">{fragment.headings?.join(" / ")}</p>}
      {fragment.due_at && <p>Срок сдачи — {formatDeadline(fragment.due_at)}</p>}
      {highlight ? <section className="source-excerpt" aria-label="Цитируемый фрагмент">
        <Markdown>{fragment.fragment ?? fragment.body}</Markdown>
      </section> : <Markdown>{fragment.body}</Markdown>}
    </>}
  </div></Dialog>;
}

const artifactStatus = { pending: "Черновик", confirmed: "Сохранено в базе", cancelled: "Отменён", expired: "Истёк срок просмотра" };

function formatDeadline(timestamp: string) {
  return new Intl.DateTimeFormat("ru-RU", {
    timeZone: TIME_ZONE, dateStyle: "medium", timeStyle: "short",
  }).format(new Date(timestamp));
}

function download(artifact: Artifact) {
  const file = new Blob([`# ${artifact.title}\n\n${artifact.body}`], { type: "text/markdown;charset=utf-8" });
  downloadBlob(file, `${artifact.title.replace(/[^\p{L}\p{N} -]/gu, "").trim() || "lectra"}.md`);
}

export function ArtifactCard({ artifact, onChange }: { artifact: Artifact; onChange: (artifact: Artifact) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function decide(confirm: boolean) {
    setBusy(true);
    setError(null);
    try {
      onChange(toArtifact(await api.decide(artifact.id, confirm), artifact.kind));
    } catch (error) {
      setError(errorText(error));
    } finally {
      setBusy(false);
    }
  }

  return <div className="artifact">
    <div className="artifact-header">
      <IconBox><FileText size={18} /></IconBox>
      <div><strong>{artifact.title}</strong><small>{artifactStatus[artifact.status]}</small></div>
      {artifact.body && <Button size="icon" variant="ghost" aria-label="Скачать Markdown" title="Скачать Markdown" onClick={() => download(artifact)}><Download size={17} /></Button>}
    </div>
    {artifact.slides?.length ? <PresentationPreview slides={artifact.slides} />
      : artifact.body && <div className="document-preview"><Markdown>{artifact.body}</Markdown></div>}
    {artifact.criteria && <div className="rubric">
      <strong>{artifact.points} / {artifact.maxPoints} баллов</strong>
      {Object.entries(artifact.criteria).map(([name, criterion]) => <div key={name}><span>{name}</span><strong>{criterion.points} / {criterion.max_points}</strong><p>{criterion.feedback}</p></div>)}
    </div>}
    {artifact.dueAt && <p className="muted">Срок сдачи — {formatDeadline(artifact.dueAt)}</p>}
    <div className="draft-actions">
      <DownloadDocx id={artifact.id} />
      {artifact.kind !== "review" && <Button asChild variant="outline" size="sm"><Link href={`/courses?draft=${artifact.id}`}>Открыть в дисциплине</Link></Button>}
    </div>
    {artifact.status === "pending" && <div className="artifact-controls">
      <Button size="sm" disabled={busy || !artifact.canConfirm} onClick={() => decide(true)}>{busy && <LoaderCircle className="spin" size={15} />}{artifact.kind === "review" ? "Сохранить оценку" : "Подтвердить и сохранить"}</Button>
      <Button variant="outline" size="sm" disabled={busy} onClick={() => decide(false)}>Отменить черновик</Button>
      {artifact.kind === "assignment" && !artifact.canConfirm && <span className="muted">Укажите срок сдачи в следующем сообщении.</span>}
    </div>}
    {error && <ErrorState message={error} />}
  </div>;
}

export function AgentResult({ result, onSource, onArtifact }: { result: AgentResponse; onSource: (source: SourceLink) => void; onArtifact: (artifact: Artifact) => void }) {
  return <>
    <Markdown>{result.text}</Markdown>
    {Boolean(result.lessons?.length) && <div className="result-lessons">{result.lessons?.map(lesson => <LessonSummary key={lesson.id} lesson={lesson} />)}</div>}
    {result.artifact && <ArtifactCard artifact={result.artifact} onChange={onArtifact} />}
    {Boolean(result.sources?.length) && <div className="result-sources"><strong>Источники</strong><SourceLinks sources={result.sources!} onOpen={onSource} /></div>}
    <AgentTools calls={result.tools ?? []} />
  </>;
}
