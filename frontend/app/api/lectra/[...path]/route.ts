import { NextRequest, NextResponse } from "next/server";

const SESSION = "lectra_session";
const demo = () => process.env.LECTRA_DEMO_MODE !== "false";
const uuid = "(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})";
const id = "[a-z0-9_-]{1,100}";
const routes: Record<string, RegExp> = {
  GET: new RegExp(`^(?:me|materials(?:/${id}/(?:calendar|download|docx))?|sources/${id}|courses/${id}/lessons|lessons/${id}/(?:drafts|reviews)|drafts(?:/${uuid}/versions)?|approvals/${uuid}(?:/export(?:/(?:download|docx))?)?)$`, "i"),
  POST: new RegExp(`^(?:auth/(?:login|logout|demo)|agent|materials|conversations(?:/${uuid}/turns)?|lessons(?:/${id}/drafts/${uuid})?|approvals/${uuid}/(?:confirm|cancel|export))$`, "i"),
  PATCH: new RegExp(`^(?:approvals/${uuid}|lessons/${id})$`, "i"),
  DELETE: new RegExp(`^(?:lessons/${id}(?:/drafts/${uuid})?|materials/${id}|conversations/${uuid})$`, "i"),
};

type Context = { params: Promise<{ path: string[] }> };

async function forward(request: NextRequest, context: Context) {
  const path = (await context.params).path.join("/");
  if (!routes[request.method]?.test(path) || (path === "auth/demo" && !demo())) {
    return NextResponse.json({ detail: "Маршрут недоступен" }, { status: 404 });
  }
  const origin = request.headers.get("origin");
  const host = request.headers.get("host") ?? request.nextUrl.host;
  const requestOrigin = `${request.nextUrl.protocol}//${host}`;
  if (request.method !== "GET" && (request.headers.get("sec-fetch-site") === "cross-site" || origin && origin !== requestOrigin)) {
    return NextResponse.json({ detail: "Запрос с другого сайта отклонён" }, { status: 403 });
  }

  const login = path === "auth/login" || path === "auth/demo";
  const logout = path === "auth/logout";
  const token = request.cookies.get(SESSION)?.value;
  if (!login && !token) return NextResponse.json({ detail: "Требуется вход" }, { status: 401 });

  const base = (process.env.LECTRA_API_BASE_URL ?? "http://127.0.0.1:8000").replace(/\/+$/, "");
  const target = path === "auth/demo" ? "auth/login" : path + (path.startsWith("materials") ? request.nextUrl.search : "");
  const upload = path === "materials" && request.method === "POST";

  try {
    const body = path === "auth/demo"
      ? JSON.stringify({ username: "mock-alina", password: "mock-alina-pass" })
      : request.method === "GET" ? undefined : upload ? request.body : await request.text();
    const init: RequestInit & { duplex?: "half" } = {
      method: request.method,
      headers: {
        ...(body && { "Content-Type": upload ? (request.headers.get("content-type") ?? "") : "application/json" }),
        ...(!login && token && { Authorization: `Bearer ${token}` }),
        Accept: request.headers.get("accept") ?? "application/json",
      },
      body: body || undefined,
      ...(upload && { duplex: "half" }),
      cache: "no-store",
      signal: request.signal,
    };
    const upstream = await fetch(`${base}/${target}`, init);
    if (login && upstream.ok) {
      const session = await upstream.json() as { access_token: string; expires_in: number };
      const response = NextResponse.json({ ok: true }, { headers: { "Cache-Control": "no-store" } });
      response.cookies.set(SESSION, session.access_token, {
        httpOnly: true, sameSite: "lax", secure: request.nextUrl.protocol === "https:",
        maxAge: session.expires_in, path: "/",
      });
      return response;
    }
    if (path === "me" && upstream.ok) {
      return NextResponse.json({ ...await upstream.json(), demo: demo() }, {
        headers: { "Cache-Control": "no-store" },
      });
    }
    const disposition = upstream.headers.get("content-disposition");
    const type = upstream.headers.get("content-type") ?? "application/json";
    const response = new NextResponse(upstream.body, {
      status: upstream.status,
      headers: {
        "Content-Type": type,
        "Cache-Control": upstream.headers.get("cache-control") ?? "no-store",
        ...(type.includes("text/event-stream") && { "X-Accel-Buffering": "no", Vary: "Accept" }),
        ...(disposition && { "Content-Disposition": disposition }),
      },
    });
    if (logout || upstream.status === 401 && !login) response.cookies.delete(SESSION);
    return response;
  } catch {
    return NextResponse.json({ detail: "Не удалось подключиться к FastAPI" }, { status: 503 });
  }
}

export const GET = forward;
export const POST = forward;
export const PATCH = forward;
export const DELETE = forward;
