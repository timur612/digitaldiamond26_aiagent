"use client";

import {
  BookOpen, CalendarDays, Check, FileText, History, LoaderCircle, MessageSquare, PanelRight,
  Paperclip, Plus, Presentation, Send, Sparkles, Square, Trash2, X,
} from "lucide-react";
import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { AgentProgressView, AgentResult, AgentTools, SourceLinks, SourcePreview } from "./agent-results";
import { BrandMark, Dialog, ErrorState, IconBox, LessonSummary, Select } from "./shared";
import { Button } from "@/components/ui/button";
import { ApiError, api, errorText } from "@/lib/api";
import { isTextAttachment, textAttachmentAccept } from "@/lib/attachments";
import { actions, initialProgress, makePrompt, sendToAgent, tool, updateProgress, type AgentProgress } from "@/lib/assistant";
import { formatDay } from "@/lib/dates";
import type { Action, Artifact, Attachment, ChatSession, Course, Lesson, Message, Source, SourceLink, Teacher, ToolCall } from "@/lib/types";
import { citationId, cn, scopeOf, teacherName } from "@/lib/utils";

export interface AssistantLaunch { id: string; action: Action; lesson?: Lesson; }
type ModelStatus = "unchecked" | "connected" | "unavailable";
type Pending = { session: string; controller: AbortController; calls: ToolCall[]; progress: AgentProgress };

const limits = { count: 4, chars: 15500 };
const recommendations = [
  { action: "schedule", text: "Что у меня сегодня?", icon: CalendarDays, tone: "indigo" },
  { action: "prepare", text: "Подготовь практику по JOIN для ИС-21.", icon: BookOpen, tone: "teal" },
  { action: "materials", text: "Найди требования к домашнему заданию.", icon: FileText, tone: "amber" },
  { action: "presentation", text: "Создай презентацию к ближайшему занятию.", icon: Presentation, tone: "rose" },
] as const;

function newSession(lesson?: Lesson): ChatSession {
  return { id: crypto.randomUUID(), title: "Новый диалог", updatedAt: Date.now(), messages: [], lesson };
}

function restore(key: string): ChatSession[] {
  try {
    const value = JSON.parse(localStorage.getItem(key) ?? "[]") as ChatSession[];
    if (Array.isArray(value)) return value.filter(item => typeof item?.id === "string" && Array.isArray(item.messages));
  } catch {
    // The workspace is available when local storage is blocked.
  }
  return [];
}

function pairKey(course: Course) {
  return JSON.stringify([course.course_id, course.group_id]);
}

function showContextByDefault() {
  return window.matchMedia("(min-width: 641px)").matches;
}

interface Props {
  teacher: Teacher;
  today: string;
  lessons: Lesson[];
  launch: AssistantLaunch | null;
  consume: () => void;
  visible: boolean;
}

export function Assistant({ teacher, today, lessons, launch, consume, visible }: Props) {
  const key = `lectra-chats-v1:${teacher.username}`;
  const [sessions, setSessions] = useState(() => restore(key));
  const [id, setId] = useState<string | undefined>(() => sessions[0]?.id);
  const [draft, setDraft] = useState("");
  const [preset, setPreset] = useState<Action>();
  const [files, setFiles] = useState<Attachment[]>([]);
  const [scopeKey, setScopeKey] = useState("");
  const [assignment, setAssignment] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [model, setModel] = useState<ModelStatus>("unchecked");
  const [error, setError] = useState<string | null>(null);
  const [storageError, setStorageError] = useState(false);
  const [history, setHistory] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<ChatSession>();
  const [removingChat, setRemovingChat] = useState(false);
  const [removeError, setRemoveError] = useState("");
  const [context, setContext] = useState(showContextByDefault);
  const [sourcePreview, setSourcePreview] = useState<SourceLink | null>(null);
  const [related, setRelated] = useState<{ key: string; sources?: Source[]; error?: string }>();
  const [assignmentQuery, setAssignmentQuery] = useState("");
  const [lookupVersion, setLookupVersion] = useState(0);
  const fileInput = useRef<HTMLInputElement>(null);
  const textInput = useRef<HTMLTextAreaElement>(null);
  const scrollArea = useRef<HTMLDivElement>(null);
  const followScroll = useRef(true);
  const activeRequest = useRef<AbortController | null>(null);
  const seenLaunch = useRef<string | null>(null);
  const session = sessions.find(item => item.id === id);
  const lesson = session?.lesson;
  const scope = lesson ?? teacher.teaching.find(pair => pairKey(pair) === scopeKey) ?? (teacher.teaching.length === 1 ? teacher.teaching[0] : undefined);
  const reviewMode = preset === "review";
  const requiresScope = preset && preset !== "schedule" && !scope;
  const query = reviewMode ? assignmentQuery.trim() || lesson?.title || "" : lesson?.title ?? "";
  const lookupKey = scope && query ? `${pairKey(scope)}/${query}/${reviewMode}/${lookupVersion}` : null;
  const lookup = related?.key === lookupKey ? related : undefined;
  const sources = lookup?.sources ?? [];
  const assignments = sources.filter(source => source.kind === "assignment");
  const selectedAssignment = assignments.find(source => source.id === assignment) ?? (assignments.length === 1 ? assignments[0] : undefined);
  const artifacts = [...new Map((session?.messages ?? []).flatMap(message => {
    const artifact = message.result?.artifact;
    return artifact ? [[artifact.id, artifact] as const] : [];
  })).values()];

  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(sessions.filter(item => item.messages.length)));
      setStorageError(false);
    } catch {
      setStorageError(true);
    }
  }, [key, sessions]);

  useEffect(() => {
    if (!lookupKey || !scope) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api.search(scopeOf(scope), query.slice(0, 200), controller.signal, reviewMode ? "assignment" : undefined).then(
        result => setRelated({ key: lookupKey, sources: result.sources }),
        error => { if (!controller.signal.aborted) setRelated({ key: lookupKey, error: errorText(error) }); },
      );
    }, reviewMode ? 250 : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [lookupKey, query, reviewMode, scope]);

  useEffect(() => {
    followScroll.current = true;
  }, [id, visible]);

  useEffect(() => {
    if (visible && followScroll.current && scrollArea.current) scrollArea.current.scrollTop = scrollArea.current.scrollHeight;
  }, [id, session?.messages, pending, visible]);

  useEffect(() => () => activeRequest.current?.abort(), []);

  useEffect(() => {
    if (!launch || seenLaunch.current === launch.id) return;
    seenLaunch.current = launch.id;
    start(launch.action, launch.lesson);
    consume();
    // Each navigation intent is consumed once.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [launch, consume]);

  function updateSession(sessionId: string, update: (chat: ChatSession) => ChatSession) {
    setSessions(items => items.map(item => item.id === sessionId ? update(item) : item));
  }

  function resetComposer() {
    setDraft("");
    setPreset(undefined);
    setFiles([]);
    setScopeKey("");
    setAssignment("");
    setAssignmentQuery("");
    setError(null);
  }

  function start(action?: Action, selectedLesson?: Lesson, text?: string) {
    resetComposer();
    const next = newSession(selectedLesson);
    setSessions(items => [next, ...items.filter(item => item.messages.length || item.id === pending?.session)]);
    setId(next.id);
    setHistory(false);
    setContext(showContextByDefault());
    if (action) {
      setPreset(action);
      setDraft(text ?? makePrompt(action, selectedLesson));
      requestAnimationFrame(() => textInput.current?.focus());
    }
  }

  function openSession(chat: ChatSession) {
    if (chat.id !== id) {
      resetComposer();
      setContext(showContextByDefault());
      setId(chat.id);
    }
    setHistory(false);
  }

  async function removeChat() {
    if (!removeTarget || removingChat || pending?.session === removeTarget.id) return;
    setRemovingChat(true);
    setRemoveError("");
    try {
      const threads = new Set([...(removeTarget.threadIds ?? []), removeTarget.threadId]);
      for (const thread of threads) {
        if (!thread) continue;
        try { await api.removeConversation(thread); }
        catch (reason) { if (!(reason instanceof ApiError && reason.status === 404)) throw reason; }
      }
      setSessions(items => items.filter(item => item.id !== removeTarget.id));
      if (id === removeTarget.id) {
        resetComposer();
        setId(sessions.find(item => item.id !== removeTarget.id)?.id);
      }
      setRemoveTarget(undefined);
    } catch (reason) {
      setRemoveError(errorText(reason));
    } finally {
      setRemovingChat(false);
    }
  }

  async function attach(event: ChangeEvent<HTMLInputElement>) {
    const incoming = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!incoming.length) return;
    if (incoming.some(file => !isTextAttachment(file))) {
      setError("Поддерживаются текстовые файлы, например TXT, SQL, CSV и Markdown.");
      return;
    }
    if (incoming.length + files.length > limits.count || incoming.some(file => file.size > limits.chars * 4)) {
      setError("Можно прикрепить до 4 файлов общим объёмом до 15 500 символов.");
      return;
    }
    try {
      const extracted = await Promise.all(incoming.map(async file => ({ name: file.name, content: (await file.text()).trim() })));
      if (extracted.some(file => !file.content || file.content.includes("\0"))) throw new Error("Файл пуст или не содержит обычного текста.");
      if ([...files, ...extracted].reduce((size, file) => size + file.content.length + file.name.length + 12, 0) > limits.chars) {
        throw new Error("Можно прикрепить до 4 файлов общим объёмом до 15 500 символов.");
      }
      setFiles(current => [...current, ...extracted]);
      setError(null);
    } catch (error) {
      setError(errorText(error));
    }
  }

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    const text = draft.trim();
    if (!text || activeRequest.current) return;
    if (requiresScope) { setError("Выберите дисциплину и учебную группу."); return; }
    if (reviewMode && (!files.length || !selectedAssignment)) {
      setError("Выберите задание и прикрепите работу студента.");
      return;
    }

    const chat = session ?? newSession();
    const user: Message = { id: crypto.randomUUID(), role: "user", text, files: files.map(file => file.name) };
    const started = {
      ...chat, updatedAt: Date.now(), title: chat.messages.length ? chat.title : text.replace(/\s+/g, " ").slice(0, 60),
      messages: [...chat.messages, user],
    };
    const controller = new AbortController();
    activeRequest.current = controller;
    followScroll.current = true;
    setPending({ session: chat.id, controller, calls: [], progress: initialProgress });
    setId(chat.id);
    setSessions(items => [started, ...items.filter(item => item.id !== chat.id)]);
    setDraft("");
    setFiles([]);
    setPreset(undefined);
    setError(null);
    const calls = new Map<string, ToolCall>();

    try {
      const result = await sendToAgent({ text, action: preset, day: today, teaching: teacher.teaching, scope, session: chat, files, assignment: selectedAssignment },
        controller.signal,
        call => {
          calls.set(call.name, call);
          setPending(item => item?.controller === controller ? { ...item, calls: [...calls.values()] } : item);
        },
        threadId => updateSession(chat.id, item => ({
          ...item, threadId, threadIds: [...new Set([...(item.threadIds ?? []), threadId])],
        })),
        event => setPending(item => item?.controller === controller && !controller.signal.aborted
          ? { ...item, progress: updateProgress(item.progress, event) } : item),
      );
      if (controller.signal.aborted) throw new DOMException("Остановлено", "AbortError");
      if (result.response.modelUsed) setModel("connected");
      updateSession(chat.id, item => ({
        ...item, ...(result.approvalId && { approvalId: result.approvalId, threadId: undefined }),
        messages: [...item.messages, { id: crypto.randomUUID(), role: "assistant", text: result.response.text, result: result.response }],
      }));
    } catch (error) {
      const stopped = controller.signal.aborted;
      if (error instanceof ApiError && error.status === 502) setModel("unavailable");
      const text = stopped ? "Ожидание ответа остановлено." : errorText(error);
      updateSession(chat.id, item => ({ ...item, messages: [...item.messages, {
        id: crypto.randomUUID(), role: "assistant", text, stopped,
        ...(stopped ? {} : { result: { text, tools: [...calls.values()] } }),
      }] }));
    } finally {
      if (activeRequest.current === controller) {
        activeRequest.current = null;
        setPending(null);
      }
    }
  }

  const hasMessages = Boolean(session?.messages.length);
  const runningHere = pending && pending.session === id;
  const showContext = Boolean(lesson && context);
  const status = { unchecked: "Через FastAPI", connected: "Подключён", unavailable: "Недоступен" }[model];

  return <div className={cn("assistant-page", showContext && "has-context", history && "history-open")}>
    <aside className="chat-history" aria-label="История диалогов">
      <div className="history-heading"><span><History size={17} /> Диалоги</span><Button size="icon" variant="ghost" aria-label="Закрыть историю" className="history-close" onClick={() => setHistory(false)}><X size={18} /></Button></div>
      <Button variant="outline" className="new-chat" onClick={() => start()}><Plus size={18} /> Новый диалог</Button>
      <div className="history-list">{sessions.some(item => item.messages.length)
        ? sessions.filter(item => item.messages.length).map(item => <div key={item.id} className="history-row">
          <button type="button" className={cn("history-item", item.id === id && "active")} onClick={() => openSession(item)}>
            <MessageSquare size={16} /><span>{item.title}</span>{pending?.session === item.id && <LoaderCircle size={15} className="spin" />}
          </button>
          <Button size="icon" variant="ghost" className="delete-material" title="Удалить диалог"
            aria-label={`Удалить диалог «${item.title}»`} disabled={pending?.session === item.id}
            onClick={() => { setRemoveTarget(item); setRemoveError(""); }}><Trash2 size={16} /></Button>
        </div>)
        : <p>Здесь появятся ваши диалоги.</p>}</div>
    </aside>
    {history && <button type="button" className="history-backdrop" aria-label="Закрыть историю" onClick={() => setHistory(false)} />}

    <div className="chat-main">
      <header className="chat-header">
        <Button variant="ghost" size="icon" className="mobile-history" aria-label="История диалогов" onClick={() => setHistory(true)}><History size={19} /></Button>
        <div className="chat-header-title"><strong>{session?.title ?? "Новый диалог"}</strong><span>AI-ассистент</span></div>
        <span className="model-badge" data-status={model} title={status}><i /> GigaChat <span>· {status}</span></span>
        <Button variant="ghost" size="icon" aria-label="Новый диалог" title="Новый диалог" onClick={() => start()}><Plus size={20} /></Button>
        {lesson && <Button variant={showContext ? "soft" : "ghost"} size="icon" aria-label={showContext ? "Свернуть контекст" : "Открыть контекст"} title="Контекст занятия" aria-pressed={showContext} onClick={() => setContext(value => !value)}><PanelRight size={19} /></Button>}
      </header>

      <div className="chat-scroll" ref={scrollArea} onScroll={event => {
        const area = event.currentTarget;
        followScroll.current = area.scrollHeight - area.scrollTop - area.clientHeight < 64;
      }}>
        {!hasMessages ? <div className="chat-welcome">
          <IconBox className="welcome-sparkles"><Sparkles size={26} /></IconBox>
          <h1>Чем займёмся сегодня?</h1>
          <p>Задайте вопрос или выберите готовый запрос.</p>
          <div className="recommendations">{recommendations.map(({ action, text, icon: Icon, tone }) => <button type="button" key={action} onClick={() => start(action, action === "schedule" ? undefined : lesson
            ?? (action === "prepare" ? lessons.find(item => item.study_group === "ИС-21") : undefined) ?? lessons[0], text)}>
            <IconBox tone={tone}><Icon size={17} /></IconBox><span>{text}</span>
          </button>)}</div>
        </div> : <div className="messages" role="log" aria-label="Сообщения диалога">
          {session?.messages.map(message => <article key={message.id} className={cn("message", message.role === "user" ? "user-message" : "agent-message")}>
            <div className="message-header">{message.role === "user" ? <span className="avatar">{teacherName(teacher.username).charAt(0).toUpperCase()}</span> : <BrandMark />}
              <strong>{message.role === "user" ? "Вы" : "Lectra AI"}</strong>
            </div>
            <div className="message-content">
              {message.result ? <AgentResult result={message.result} onSource={setSourcePreview} onArtifact={artifact => {
                updateSession(session.id, item => ({ ...item, messages: item.messages.map(entry => entry.result?.artifact?.id === artifact.id ? { ...entry, result: { ...entry.result, artifact } } : entry) }));
              }} /> : <p className={message.stopped ? "muted" : undefined}>{message.text}</p>}
              {message.files?.map((file, index) => <span className="chat-file" key={`${file}/${index}`}><Paperclip size={14} />{file}</span>)}
            </div>
          </article>)}
          {runningHere && <article className="message agent-message running-message">
            <div className="message-header"><BrandMark /><strong>Lectra AI</strong></div>
            <div className="message-content">
              <AgentProgressView progress={pending.progress} label={pending.progress.text ? "Формируем ответ…" : "Выполняем запрос…"} />
              <AgentTools calls={[...pending.calls.filter(call => call.name !== "format_answer"), pending.calls.find(call => call.name === "format_answer") ?? tool("format_answer", "waiting")]} />
            </div>
          </article>}
        </div>}
      </div>

      <div className="composer-area">
        {error && <ErrorState message={error} />}
        <form className="composer" onSubmit={submit}>
          {preset && preset !== "schedule" && <div className="composer-mode"><span>{actions[preset]}</span><button type="button" onClick={() => setPreset(undefined)} aria-label="Снять выбранное действие"><X size={14} /></button></div>}
          {preset && preset !== "schedule" && !lesson && teacher.teaching.length > 1 && <label className="composer-field"><span>Дисциплина и группа</span><Select value={scopeKey} onChange={event => { setScopeKey(event.target.value); setAssignment(""); }} aria-label="Дисциплина и группа">
            <option value="">Выберите дисциплину и группу</option>{teacher.teaching.map(pair => <option key={pairKey(pair)} value={pairKey(pair)}>{pair.course} · {pair.study_group}</option>)}
          </Select></label>}
          {reviewMode && scope && <div className="review-fields">
            <label className="composer-field"><span>Поиск задания</span><input value={assignmentQuery} placeholder={lesson?.title ?? "Введите тему или название"} onChange={event => { setAssignmentQuery(event.target.value); setAssignment(""); }} /></label>
            <label className="composer-field"><span>Задание для проверки</span><Select aria-label="Задание для проверки" value={selectedAssignment?.id ?? ""} onChange={event => setAssignment(event.target.value)} disabled={!assignments.length}>
              <option value="">{lookupKey && !lookup ? "Поиск…" : lookup?.error ? "Ошибка поиска" : assignments.length ? "Выберите задание" : "Нет совпадений"}</option>
              {assignments.map(source => <option key={source.id} value={source.id}>{source.title}</option>)}
            </Select></label>
            {lookupKey && !lookup && <p className="agent-progress-status" role="status"><LoaderCircle size={16} className="spin" aria-hidden />Идёт поиск заданий…</p>}
            {lookup?.error && <ErrorState message={lookup.error} retry={() => setLookupVersion(value => value + 1)} />}
          </div>}
          {Boolean(files.length) && <div className="attached-files">{files.map((file, index) => <span className="chat-file" key={`${file.name}/${index}`}><Paperclip size={14} />{file.name}<button type="button" aria-label={`Удалить файл ${file.name}`} onClick={() => setFiles(items => items.filter((_, position) => position !== index))}><X size={15} /></button></span>)}</div>}
          <textarea ref={textInput} aria-label="Сообщение ассистенту" placeholder="Напишите сообщение…" rows={2} maxLength={2000} value={draft} onChange={event => {
            setDraft(event.target.value);
            setError(null);
          }} onKeyDown={event => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault();
              void submit();
            }
          }} />
          <div className="composer-controls">
            <input ref={fileInput} type="file" className="sr-only" tabIndex={-1} aria-label="Выбрать текстовые файлы" accept={textAttachmentAccept} multiple onChange={attach} />
            <Button variant="ghost" size="icon" aria-label="Прикрепить файл" title="Прикрепить текстовый файл" onClick={() => fileInput.current?.click()}><Paperclip size={20} /></Button>
            {lesson && <span className="composer-context"><BookOpen size={15} /> {lesson.study_group} · {lesson.title}</span>}
            <span className="composer-spacer" />
            {pending ? <Button size="icon" variant="outline" aria-label="Остановить генерацию" title="Остановить ожидание ответа" onClick={() => pending.controller.abort()}><Square size={16} fill="currentColor" /></Button>
              : <Button type="submit" size="icon" aria-label="Отправить сообщение" disabled={!draft.trim()}><Send size={17} /></Button>}
          </div>
        </form>
        <div className="composer-hint">{storageError ? "История сохраняется до закрытия вкладки" : "Enter — отправить · Shift+Enter — новая строка"}</div>
      </div>
    </div>

    {showContext && lesson && <aside className="context-panel" aria-label="Контекст занятия">
      <div className="context-heading"><h2>Контекст занятия</h2><Button variant="ghost" size="icon" aria-label="Закрыть контекст" onClick={() => setContext(false)}><X size={18} /></Button></div>
      <div className="context-content">
        <p className="context-date"><CalendarDays size={16} />{formatDay(lesson.day, { day: "numeric", month: "long", year: "numeric" })}</p>
        <LessonSummary lesson={lesson} />
        <section>
          <h3>Связанные материалы</h3>
          {lookupKey && !lookup ? <p className="agent-progress-status" role="status"><LoaderCircle size={16} className="spin" aria-hidden />Идёт поиск материалов…</p> : lookup?.error
            ? <ErrorState message={lookup.error} retry={() => setLookupVersion(value => value + 1)} />
            : sources.length ? <SourceLinks sources={sources} onOpen={setSourcePreview} /> : <p className="muted">Материалы по теме не найдены.</p>}
        </section>
        <section>
          <h3>Созданные черновики</h3>
          {artifacts.length ? <ul className="context-artifacts">{artifacts.map(artifact => <li key={artifact.id}>
            {artifact.status === "confirmed" ? <Check size={16} /> : <FileText size={16} />}
            <span>{artifact.title}</span>
          </li>)}</ul> : <p className="muted">В этом диалоге пока нет черновиков.</p>}
        </section>
      </div>
    </aside>}
    {removeTarget && <Dialog title="Удалить диалог?" onClose={() => { if (!removingChat) setRemoveTarget(undefined); }}>
      <div className="delete-material-dialog">
        <p>«{removeTarget.title}» исчезнет из истории диалогов.</p>
        {removeError && <ErrorState message={removeError} />}
        <div className="material-actions">
          <Button variant="outline" disabled={removingChat} onClick={() => setRemoveTarget(undefined)}>Отмена</Button>
          <Button className="delete-material-confirm" disabled={removingChat} onClick={() => void removeChat()}>
            {removingChat ? <LoaderCircle size={16} className="spin" /> : <Trash2 size={16} />}Удалить
          </Button>
        </div>
      </div>
    </Dialog>}
    {sourcePreview && <SourcePreview key={citationId(sourcePreview)} source={sourcePreview} onClose={() => setSourcePreview(null)} />}
  </div>;
}
