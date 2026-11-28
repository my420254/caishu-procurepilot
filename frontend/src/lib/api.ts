import { Conversation, ChatRequest, ResumeRequest, UserIdentity } from "./types";

const BASE_URL = process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8010/api";
const API_ORIGIN = BASE_URL.replace(/\/api\/?$/, "");
const TOKEN_KEY = "erp_access_token";

export function getAccessToken(): string {
  if (typeof window === "undefined") return "";
  try {
    return window.localStorage.getItem(TOKEN_KEY) ?? "";
  } catch {
    return "";
  }
}

export function setAccessToken(token: string): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(TOKEN_KEY, token);
  } catch {
    // ignore storage errors
  }
}

export function clearAccessToken(): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.removeItem(TOKEN_KEY);
  } catch {
    // ignore storage errors
  }
}

export async function login(
  username: string,
  password: string
): Promise<{ access_token: string; user: UserIdentity }> {
  const res = await fetch(`${BASE_URL}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ username, password }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `登录失败 (${res.status})`);
  }
  const data = await res.json();
  setAccessToken(data.access_token);
  return data;
}

export async function fetchMe(): Promise<UserIdentity> {
  const res = await fetch(`${BASE_URL}/auth/me`, {
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw new Error(`AUTH_${res.status}`);
  }
  return res.json();
}

function authHeaders(extra?: Record<string, string>): Record<string, string> {
  const headers: Record<string, string> = { ...(extra ?? {}) };
  let token = "";
  if (typeof window !== "undefined") {
    try {
      token = window.localStorage.getItem("erp_access_token") ?? "";
    } catch {
      token = "";
    }
  }
  if (!token) {
    token = process.env.NEXT_PUBLIC_API_TOKEN ?? "";
  }
  if (token.trim()) {
    headers["Authorization"] = `Bearer ${token.trim()}`;
  }
  return headers;
}

export function isProtectedDownloadHref(href?: string): boolean {
  if (!href) return false;
  return href.startsWith("/api/download/") || href.includes("/api/download/");
}

export function resolveApiHref(href: string): string {
  if (href.startsWith("http://") || href.startsWith("https://")) {
    return href;
  }
  return `${API_ORIGIN}${href.startsWith("/") ? "" : "/"}${href}`;
}

export async function fetchDownloadBlob(href: string): Promise<Blob> {
  const res = await fetch(resolveApiHref(href), {
    headers: authHeaders(),
  });
  if (!res.ok) {
    throw new Error(`下载失败 (${res.status})`);
  }
  return res.blob();
}

export async function triggerAuthenticatedDownload(href: string, filename?: string): Promise<void> {
  const blob = await fetchDownloadBlob(href);
  const objectUrl = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = objectUrl;
    const fallbackName = href.split("/").pop()?.split("?")[0] || "download";
    a.download = filename || decodeURIComponent(fallbackName);
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

// ===== 对话 API =====
export async function streamChat(
  request: ChatRequest,
  onChunk: (chunk: string) => void,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetch(`${BASE_URL}/chat/stream`, {
    method: "POST",
    headers: authHeaders({ "Content-Type": "application/json" }),
    body: JSON.stringify(request),
    signal,
  });

  if (!response.ok) {
    throw new Error(`Stream failed: ${response.status}`);
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk(decoder.decode(value, { stream: true }));
  }
}

export async function resumeChat(
  request: ResumeRequest,
  onChunk: (chunk: string) => void,
  signal?: AbortSignal
): Promise<void> {
  const response = await fetch(
    `${BASE_URL}/chat/${request.thread_id}/resume`,
    {
      method: "POST",
      headers: authHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ resume: request.resume }),
      signal,
    }
  );

  if (!response.ok) {
    throw new Error(`Resume failed: ${response.status}`);
  }

  const reader = response.body?.getReader();
  if (!reader) throw new Error("No response body");

  const decoder = new TextDecoder();
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    onChunk(decoder.decode(value, { stream: true }));
  }
}

export async function getChatState(threadId: string) {
  const res = await fetch(`${BASE_URL}/chat/${threadId}/state`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`State failed: ${res.status}`);
  return res.json();
}

// ===== 历史 API =====
export async function getConversations(): Promise<Conversation[]> {
  const res = await fetch(`${BASE_URL}/history`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`History failed: ${res.status}`);
  const data = await res.json();
  return data.conversations ?? [];
}

export async function getMessages(threadId: string) {
  const res = await fetch(`${BASE_URL}/history/${threadId}/messages`, {
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Messages failed: ${res.status}`);
  const data = await res.json();
  return data.messages ?? [];
}

export async function deleteConversation(threadId: string): Promise<void> {
  const res = await fetch(`${BASE_URL}/history/${threadId}`, {
    method: "DELETE",
    headers: authHeaders(),
  });
  if (!res.ok) throw new Error(`Delete failed: ${res.status}`);
}

export async function submitChatFeedback(
  threadId: string,
  payload: { message_id?: string; rating: "up" | "down"; comment?: string }
): Promise<{ status: string; thread_id: string; turn_id: string; rating: "up" | "down" }> {
  const res = await fetch(`${BASE_URL}/chat/${encodeURIComponent(threadId)}/feedback`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...authHeaders(),
    },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Feedback failed: ${res.status}`);
  return res.json();
}
