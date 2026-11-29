"use client";

import {
  BookOpen, CalendarDays, ChevronDown, ChevronRight, ClipboardCheck, FilePenLine, FolderOpen, LayoutGrid,
  LoaderCircle, LogOut, Menu, Moon, Settings2, Sparkles, Sun, X,
} from "lucide-react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { Suspense, useCallback, useEffect, useState, type FormEvent } from "react";
import { api, ApiError, errorText } from "@/lib/api";
import { anchorDay, shiftDay } from "@/lib/dates";
import type { Action, Lesson, Teacher } from "@/lib/types";
import { useLessons } from "@/lib/use-lessons";
import { cn, teacherName } from "@/lib/utils";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Assistant, type AssistantLaunch } from "./assistant";
import { Overview } from "./overview";
import { Schedule } from "./schedule";
import { LessonWorkspace } from "./lesson-workspace";
import { BrandMark, Dialog, ErrorState, IconBox, Skeleton } from "./shared";

const navigation = [
  { path: "/", label: "Обзор", icon: LayoutGrid, planned: false },
  { path: "/assistant", label: "AI-ассистент", icon: Sparkles, planned: false },
  { path: "/schedule", label: "Расписание", icon: CalendarDays, planned: false },
  { path: "/courses", label: "Дисциплины", icon: BookOpen, planned: true },
  { path: "/materials", label: "Материалы", icon: FolderOpen, planned: true },
  { path: "/drafts", label: "Черновики", icon: FilePenLine, planned: false },
  { path: "/submissions", label: "Работы студентов", icon: ClipboardCheck, planned: true },
] as const;

function rememberLogout(loggedOut: boolean) {
  try {
    if (loggedOut) sessionStorage.setItem("lectra-signed-out", "true");
    else sessionStorage.removeItem("lectra-signed-out");
  } catch {
    // Session storage is only used to suppress automatic demo login after logout.
  }
}

function canEnterDemo() {
  try { return sessionStorage.getItem("lectra-signed-out") !== "true"; } catch { return true; }
}

export function Workspace() {
  const router = useRouter();
  const path = usePathname();
  const selected = navigation.find(item => item.path === path);
  const [teacher, setTeacher] = useState<Teacher | null>(null);
  const [authStatus, setAuthStatus] = useState<"loading" | "ready">("loading");
  const [authError, setAuthError] = useState<string | null>(null);
  const [authVersion, setAuthVersion] = useState(0);
  const [launch, setLaunch] = useState<AssistantLaunch | null>(null);
  const [drawer, setDrawer] = useState(false);
  const [settings, setSettings] = useState(false);
  const [dark, setDark] = useState(false);
  const consume = useCallback(() => setLaunch(null), []);
  const today = anchorDay(teacher?.demo ?? true, teacher?.now);
  const overview = useLessons(today, shiftDay(today, 14), Boolean(teacher));

  useEffect(() => { setDark(document.documentElement.dataset.theme === "dark"); }, []);
  useEffect(() => {
    const controller = new AbortController();
    async function initialize() {
      try {
        let profile: Teacher;
        try {
          profile = await api.me(controller.signal);
        } catch (error) {
          if (!(error instanceof ApiError) || error.status !== 401) throw error;
          if (!canEnterDemo()) return;
          try {
            await api.demo(controller.signal);
          } catch (error) {
            if (error instanceof ApiError && (error.status === 404 || error.status === 401)) return;
            throw error;
          }
          profile = await api.me(controller.signal);
        }
        if (!controller.signal.aborted) setTeacher(profile);
      } catch (error) {
        if (!controller.signal.aborted) setAuthError(errorText(error));
      } finally {
        if (!controller.signal.aborted) setAuthStatus("ready");
      }
    }
    void initialize();
    return () => controller.abort();
  }, [authVersion]);

  function toggleTheme() {
    const next = !dark;
    setDark(next);
    document.documentElement.dataset.theme = next ? "dark" : "light";
    try { localStorage.setItem("lectra-theme", next ? "dark" : "light"); } catch {}
  }

  function retryAuth() {
    setAuthError(null);
    setAuthStatus("loading");
    setAuthVersion(value => value + 1);
  }

  function openAssistant(action: Action, lesson?: Lesson) {
    setLaunch({ id: crypto.randomUUID(), action, lesson });
    router.push("/assistant");
  }

  const name = teacher ? teacherName(teacher.username) : "Преподаватель";

  return <div className={cn("workspace", drawer && "drawer-open")}>
    <aside className="sidebar" aria-label="Рабочее пространство">
      <Link href="/" className="brand" onClick={() => setDrawer(false)}>
        <BrandMark /><span><strong>Lectra <b>AI</b></strong><small>Ассистент преподавателя</small></span>
      </Link>
      <Button className="close-sidebar" variant="ghost" size="icon" aria-label="Закрыть меню" onClick={() => setDrawer(false)}><X size={20} /></Button>
      <nav aria-label="Основная навигация">
        {navigation.map(({ path: href, label, icon: Icon, planned }) => <Link href={href} key={href} className={cn("nav-link", path === href && "active", planned && "planned")} aria-current={path === href ? "page" : undefined} onClick={() => setDrawer(false)}>
          <Icon size={19} /><span>{label}</span>
        </Link>)}
      </nav>

      <div className="sidebar-bottom">
        <button type="button" className="nav-link" onClick={() => { setDrawer(false); setSettings(true); }}><Settings2 size={19} /><span>Настройки</span></button>
        <button type="button" className="nav-link theme-switch" onClick={toggleTheme} aria-label={dark ? "Включить светлую тему" : "Включить тёмную тему"}>
          {dark ? <Moon size={19} /> : <Sun size={19} />}<span>{dark ? "Тёмная тема" : "Светлая тема"}</span><span className="theme-toggle" data-on={dark} aria-hidden><i /></span>
        </button>
        <button type="button" className="profile" onClick={() => { setDrawer(false); setSettings(true); }}>
          <span className="avatar">{name.charAt(0).toUpperCase()}</span><span className="profile-info"><strong>{name}</strong><small>{teacher?.demo ? "Демо-профиль" : teacher ? "Преподаватель" : "Вход в аккаунт"}</small></span><ChevronDown size={16} />
        </button>
      </div>
    </aside>
    {drawer && <button className="sidebar-backdrop" type="button" onClick={() => setDrawer(false)} aria-label="Закрыть меню" />}

    <div className="workspace-main">
      <header className="topbar">
        <Button className="open-sidebar" variant="ghost" size="icon" aria-label="Открыть меню" onClick={() => setDrawer(true)}><Menu size={20} /></Button>
        <div className="breadcrumbs"><span>Рабочее пространство</span><ChevronRight size={15} /><strong>{selected?.label ?? "Страница"}</strong></div>
        {teacher?.demo && <span className="demo-badge"><i /> Демо-данные</span>}
      </header>
      <main className={cn("workspace-content", path === "/assistant" && teacher && "chat-route")}>
        {!teacher && authStatus === "ready" && <Login authError={authError} retry={retryAuth} onLogin={profile => { setAuthError(null); setTeacher(profile); }} />}
        {(teacher || authStatus === "loading") && <>
          {path === "/" && <Overview {...overview} today={today} launch={openAssistant} />}
          {path === "/schedule" && <Suspense fallback={<Skeleton className="page-skeleton" />}><Schedule today={today} teacher={teacher} launch={openAssistant} /></Suspense>}
          {path === "/drafts" && teacher && <Suspense fallback={<Skeleton className="page-skeleton" />}><LessonWorkspace teacher={teacher} launch={openAssistant} /></Suspense>}
          {selected?.planned && <div className="page-content planned-page">
            <h1>{selected.label}</h1>
            <Card className="planned-card"><IconBox><selected.icon size={24} /></IconBox><h2>Раздел в разработке</h2><Button asChild variant="outline"><Link href="/assistant"><Sparkles size={17} />Открыть ассистента</Link></Button></Card>
          </div>}
          {path === "/assistant" && !teacher && <Skeleton className="page-skeleton" />}
        </>}
        {teacher && <div className={cn("assistant-holder", path !== "/assistant" && "hidden")}>
          <Assistant key={teacher.username} teacher={teacher} today={today} lessons={overview.lessons} visible={path === "/assistant"} launch={launch} consume={consume} />
        </div>}
      </main>
    </div>
    {settings && <Settings teacher={teacher} dark={dark} close={() => setSettings(false)} toggleTheme={toggleTheme} signOut={() => {
      rememberLogout(true);
      setTeacher(null);
      setLaunch(null);
      setSettings(false);
      setAuthStatus("ready");
    }} />}
  </div>;
}

function Login({ authError, retry, onLogin }: { authError: string | null; retry: () => void; onLogin: (teacher: Teacher) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function signIn(event: FormEvent) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      await api.login(username, password);
      const profile = await api.me();
      rememberLogout(false);
      onLogin(profile);
    } catch (error) {
      setError(error instanceof ApiError ? error.message : errorText(error));
    } finally {
      setPending(false);
    }
  }
  return <div className="login-page"><Card className="login-card">
    <BrandMark /><h1>Вход в Lectra AI</h1>
    {(error || authError) && <ErrorState message={error ?? authError!} retry={authError ? retry : undefined} />}
    <form onSubmit={signIn}>
      <label>Логин<input required autoComplete="username" value={username} onChange={event => setUsername(event.target.value)} /></label>
      <label>Пароль<input required type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
      <Button type="submit" disabled={pending}>{pending && <LoaderCircle className="spin" size={16} />}Войти</Button>
    </form>
  </Card></div>;
}

function Settings({ teacher, dark, close, toggleTheme, signOut }: { teacher: Teacher | null; dark: boolean; close: () => void; toggleTheme: () => void; signOut: () => void }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function logout() {
    setPending(true);
    setError(null);
    try {
      await api.logout();
      signOut();
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) signOut();
      else setError(errorText(error));
    } finally {
      setPending(false);
    }
  }
  return <Dialog title="Настройки" onClose={close}><div className="settings-body">
    {teacher && <div className="settings-profile"><span className="avatar">{teacherName(teacher.username).charAt(0).toUpperCase()}</span><span><strong>{teacherName(teacher.username)}</strong><small>{teacher.username}</small></span></div>}
    <div className="settings-row"><span>Оформление</span><Button variant="outline" size="sm" onClick={toggleTheme}>{dark ? <Sun size={16} /> : <Moon size={16} />}{dark ? "Светлая тема" : "Тёмная тема"}</Button></div>
    {teacher?.demo && <div className="settings-row"><span>Данные</span><span className="muted">Деморежим · FastAPI</span></div>}
    {error && <ErrorState message={error} />}
    {teacher && <Button variant="outline" onClick={logout} disabled={pending}>{pending ? <LoaderCircle className="spin" size={16} /> : <LogOut size={16} />}Выйти</Button>}
  </div></Dialog>;
}
