"use client";

import { ClipboardCheck, LoaderCircle } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { api, errorText, type Approval, type LessonAssignment } from "@/lib/api";
import { initialProgress, toArtifact, updateProgress, type AgentProgress } from "@/lib/assistant";
import { isTextAttachment, textAttachmentAccept } from "@/lib/attachments";
import type { Lesson } from "@/lib/types";
import { cn, scopeOf } from "@/lib/utils";
import { AgentProgressView, ArtifactCard } from "./agent-results";
import { ErrorState, Select, Skeleton } from "./shared";

export function LessonReviews({ lesson, requested }: { lesson: Lesson; requested: string | null }) {
  const [data, setData] = useState<{ assignments: LessonAssignment[]; reviews: Approval[] }>();
  const [revision, refresh] = useState(0);
  const [assignmentId, setAssignmentId] = useState("");
  const [file, setFile] = useState<{ name: string; body: string; reference: string }>();
  const [selected, setSelected] = useState(requested);
  const [progress, setProgress] = useState<AgentProgress | null>(null);
  const pending = progress !== null;
  const [loadError, setLoadError] = useState("");
  const [error, setError] = useState("");
  const readVersion = useRef(0);
  const reviewRequest = useRef<AbortController | null>(null);
  const assignments = data?.assignments ?? [];
  const review = data?.reviews.find(item => item.approval_id === selected) ?? data?.reviews[0];
  const chosen = assignments.find(item => item.id === assignmentId) ?? (assignments.length === 1 ? assignments[0] : undefined);

  useEffect(() => () => reviewRequest.current?.abort(), []);
  useEffect(() => {
    const controller = new AbortController();
    api.lessonReviews(lesson.id, controller.signal).then(
      result => { if (!controller.signal.aborted) { setData(result); setLoadError(""); } },
      reason => { if (!controller.signal.aborted) setLoadError(errorText(reason)); },
    );
    return () => controller.abort();
  }, [lesson.id, revision]);

  async function readFile(selectedFile?: File) {
    const version = ++readVersion.current;
    setError("");
    setFile(undefined);
    if (!selectedFile) return;
    if (!isTextAttachment(selectedFile) || selectedFile.size > 64_000) {
      setError("Выберите текстовый файл объёмом до 16 000 символов.");
      return;
    }
    try {
      const body = (await selectedFile.text()).trim();
      if (version !== readVersion.current) return;
      if (!body || body.length > 16_000 || body.includes("\0")) throw new Error("Файл должен содержать от 1 до 16 000 текстовых символов.");
      setFile({ name: selectedFile.name.slice(0, 200), body, reference: crypto.randomUUID() });
    } catch (reason) {
      if (version === readVersion.current) setError(errorText(reason));
    }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!chosen || !file) return;
    const controller = new AbortController();
    reviewRequest.current = controller;
    setError("");
    setProgress(initialProgress);
    try {
      const result = await api.reviewWork({
        action: "review", scope: scopeOf(lesson), lesson_id: lesson.id, assignment_id: chosen.id,
        submission_ref: file.reference, submission_name: file.name, submission: file.body,
      }, controller.signal, event => {
        if (!controller.signal.aborted) setProgress(current => current && updateProgress(current, event));
      });
      if (!controller.signal.aborted) { setSelected(result.approval_id); refresh(value => value + 1); }
    } catch (reason) {
      if (!controller.signal.aborted) setError(errorText(reason));
    } finally {
      if (!controller.signal.aborted) setProgress(null);
    }
  }

  return <section className="draft-layout">
    <aside className="draft-list" aria-label="Работы по паре">
      <form className="lesson-draft-create" onSubmit={submit}>
        <label>Задание<Select value={chosen?.id ?? ""} onChange={event => setAssignmentId(event.target.value)} disabled={pending || !assignments.length}>
          <option value="">Выберите задание</option>
          {assignments.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}
        </Select></label>
        {!assignments.length && data && <p className="muted">Сначала опубликуйте задание на соседней вкладке.</p>}
        <label>Файл работы<input type="file" accept={textAttachmentAccept} disabled={pending} onChange={event => void readFile(event.target.files?.[0])} /></label>
        <Button type="submit" size="sm" disabled={pending || !chosen || !file}>{pending ? <LoaderCircle size={16} className="spin" /> : <ClipboardCheck size={16} />}{pending ? "Проверяем работу…" : "Проверить работу"}</Button>
      </form>
      {error && <ErrorState message={error} />}
      {loadError && <ErrorState message={loadError} retry={() => refresh(value => value + 1)} />}
      {!data && !loadError && <Skeleton className="context-skeleton" />}
      {data?.reviews.map(item => <button className={cn("draft-list-item", review?.approval_id === item.approval_id && "active")}
        key={item.approval_id} type="button" onClick={() => setSelected(item.approval_id)}>
        <ClipboardCheck size={17} /><span><strong>{item.preview.submission_name ?? item.preview.assignment_title}</strong>
          <small>{item.status === "confirmed" ? "Оценка сохранена" : item.status === "pending" ? "Проект отзыва" : "Закрытый отзыв"}</small></span>
      </button>)}
    </aside>
    {progress ? <article className="draft-editor"><AgentProgressView progress={progress} label="Проверяем работу…" /></article>
      : review ? <div className="lesson-review-preview"><ArtifactCard artifact={toArtifact(review)} onChange={() => refresh(value => value + 1)} /></div>
      : data && <p className="muted">Проверенные работы этой пары появятся здесь.</p>}
  </section>;
}
