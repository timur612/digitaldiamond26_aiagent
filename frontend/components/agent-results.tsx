"use client";

import { Check, ChevronDown, Circle, CircleAlert, Download, ExternalLink, FileText, LoaderCircle, Workflow } from "lucide-react";
import type { Nodes, Parents, Root } from "mdast";
import Link from "next/link";
import { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Button } from "@/components/ui/button";
import { api, errorText } from "@/lib/api";
import { toArtifact } from "@/lib/assistant";
import { chunkReference, citationLabel } from "@/lib/citations";
import { TIME_ZONE } from "@/lib/dates";
import type { AgentResponse, Artifact, Source, SourceLink, ToolCall } from "@/lib/types";
import { citationId } from "@/lib/utils";
import { Dialog, ErrorState, IconBox, LessonSummary } from "./shared";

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
    table: props => <div className="markdown-table"><table {...props} /></div>,
  }}>{children}</ReactMarkdown></div>;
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
  const url = URL.createObjectURL(new Blob([`# ${artifact.title}\n\n${artifact.body}`], { type: "text/markdown;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = `${artifact.title.replace(/[^\p{L}\p{N} -]/gu, "").trim() || "lectra"}.md`;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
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
    {artifact.body && <Markdown>{artifact.body}</Markdown>}
    {artifact.criteria && <div className="rubric">
      <strong>{artifact.points} / {artifact.maxPoints} баллов</strong>
      {Object.entries(artifact.criteria).map(([name, criterion]) => <div key={name}><span>{name}</span><strong>{criterion.points} / {criterion.max_points}</strong><p>{criterion.feedback}</p></div>)}
    </div>}
    {artifact.dueAt && <p className="muted">Срок сдачи — {formatDeadline(artifact.dueAt)}</p>}
    {artifact.kind !== "review" && <Button asChild variant="outline" size="sm"><Link href={`/courses?draft=${artifact.id}`}>Открыть в дисциплине</Link></Button>}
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
