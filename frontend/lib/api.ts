// lib/api.ts — the ONE place that talks to the FastAPI backend.
// Every page uses these typed functions; no page calls fetch()
// directly. Token handling lives here too, so a page never has
// to think about refresh tokens.
//
// Auth model (mirrors the backend, app/routers/auth.py):
//   POST /auth/login  — form fields username=<email>&password=<...>
//   -> { access_token, refresh_token, user_id, role, org_id }
//   Access token: 60 min, sent as `Authorization: Bearer <token>`.
//   Refresh token: 7 days, one-use, rotates on every refresh
//   (Phase 5). Stored in localStorage; the backend is the only
//   authority on what a token may do — the UI only hides buttons.

export const API_URL =
  process.env.NEXT_PUBLIC_API_URL ?? "http://127.0.0.1:8000";

export type Role = "super_admin" | "admin" | "agent" | "customer";

export interface User {
  id: number;
  email: string;
  role: Role;
  org_id: number;
  email_verified: boolean;
  created_at?: string | null;
}

export interface Ticket {
  id: number;
  org_id: number;
  created_by: number;
  assigned_to?: number | null;
  title: string;
  description: string;
  status: "open" | "in_progress" | "resolved" | "closed";
  priority: "low" | "medium" | "high" | "urgent";
  category: string;
  sentiment?: string | null;
  department?: string | null;
  suggested_action?: string | null;
  resolved_at?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  version: number;
}

export interface Comment {
  id: number;
  ticket_id: number;
  author_id: number;
  content: string;
  is_draft: boolean;
  created_at?: string | null;
}

export interface Citation {
  doc_id: number;
  document_title: string;
  page_ref: string;
  chunk_index: number;
  excerpt: string;
  score: number;
}

export interface AskResult {
  answer: string;
  citations: Citation[];
  confidence: number;
  ticket_created: boolean;
  ticket_id?: number | null;
  conversation_id?: string | null;
}

export interface AuditLog {
  id: number;
  org_id: number;
  user_id: number;
  question: string;
  answer: string;
  confidence: number;
  ticket_id?: number | null;
  citations: Citation[];
  latency_ms: number;
  tokens_estimated: number;
  conversation_id?: string | null;
  created_at?: string | null;
}

export interface Doc {
  id: number;
  org_id: number;
  title: string;
  filename?: string | null;
  file_type: string;
  content: string;
  uploaded_by: number;
  created_at?: string | null;
  job_id?: number | null;
}

export interface Job {
  id: number;
  org_id: number;
  kind: string;
  status: "pending" | "running" | "done" | "failed";
  payload: Record<string, unknown>;
  result?: Record<string, unknown> | null;
  error?: string | null;
  created_by?: number | null;
  created_at?: string | null;
  finished_at?: string | null;
}

export interface AnalyticsSummary {
  org_id: number;
  total_tickets: number;
  by_status: Record<string, number>;
  by_category: Record<string, number>;
  avg_resolution_hours?: number | null;
  ai_answered: number;
  ai_escalated: number;
  ai_escalated_resolved: number;
  agent_turns: number;
  agent_tool_calls: number;
  approvals_pending: number;
  approvals_approved: number;
  approvals_rejected: number;
  agent_fallbacks: number;
}

export interface TokenUsage {
  org_id: number;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_tokens: number;
  estimated_cost_usd: number;
  per_day: { date: string; prompt_tokens: number; completion_tokens: number; total_tokens: number; estimated_cost_usd: number }[];
}

export interface PendingAction {
  id: number;
  org_id: number;
  requested_by: number;
  tool_name: string;
  arguments: Record<string, unknown>;
  reason: string;
  status: "pending" | "approved" | "rejected";
  decided_by?: number | null;
  result?: Record<string, unknown> | null;
  created_at?: string | null;
}

export interface Refund {
  id: number;
  org_id: number;
  order_number: string;
  amount: number;
  status: string;
  requested_by: number;
  approved_by?: number | null;
  pending_action_id?: number | null;
  created_at?: string | null;
}

export interface Org {
  id: number;
  name: string;
  created_at?: string | null;
  user_count: number;
  ticket_count: number;
}

export interface AgentChatResult {
  answer: string;
  citations: Citation[];
  tool_calls: { tool: string; arguments: Record<string, unknown>; status: string; result_summary: string; pending_action_id?: number | null }[];
  pending_action_ids: number[];
  ticket_id?: number | null;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  fallback: boolean;
  status: string;
  conversation_id?: string | null;
}

export class ApiError extends Error {
  status: number;
  retryAfter?: number;
  constructor(status: number, message: string, retryAfter?: number) {
    super(message);
    this.status = status;
    this.retryAfter = retryAfter;
  }
}

// --- token storage -------------------------------------------------------
const ACCESS_KEY = "copilot_access_token";
const REFRESH_KEY = "copilot_refresh_token";
const USER_KEY = "copilot_user";

export function getAccessToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(ACCESS_KEY);
}
export function getRefreshToken(): string | null {
  if (typeof window === "undefined") return null;
  return localStorage.getItem(REFRESH_KEY);
}
export function getStoredUser(): User | null {
  if (typeof window === "undefined") return null;
  const raw = localStorage.getItem(USER_KEY);
  return raw ? (JSON.parse(raw) as User) : null;
}
export function saveSession(tokens: { access_token: string; refresh_token?: string | null }, user: User) {
  localStorage.setItem(ACCESS_KEY, tokens.access_token);
  if (tokens.refresh_token) localStorage.setItem(REFRESH_KEY, tokens.refresh_token);
  localStorage.setItem(USER_KEY, JSON.stringify(user));
}
export function clearSession() {
  localStorage.removeItem(ACCESS_KEY);
  localStorage.removeItem(REFRESH_KEY);
  localStorage.removeItem(USER_KEY);
}

// --- core fetch with refresh-on-401 --------------------------------------
async function request<T>(path: string, init: RequestInit = {}, retried = false): Promise<T> {
  const headers: Record<string, string> = { ...(init.headers as Record<string, string> | undefined) };
  const token = getAccessToken();
  if (token) headers["Authorization"] = `Bearer ${token}`;
  const res = await fetch(`${API_URL}${path}`, { ...init, headers });
  if (res.status === 401 && !retried && getRefreshToken()) {
    // Access token expired (60 min). Swap the one-use refresh token
    // for a fresh pair and retry exactly once. If the refresh itself
    // is rejected (reuse / revoked — Phase 5), the user must log in.
    const ok = await refreshTokens();
    if (ok) return request<T>(path, init, true);
    clearSession();
    if (typeof window !== "undefined") window.location.href = "/login";
    throw new ApiError(401, "Session expired — please log in again.");
  }
  if (res.status === 429) {
    const retryAfter = Number(res.headers.get("Retry-After") ?? "60");
    throw new ApiError(429, `Rate limit — please wait ${retryAfter}s and try again.`, retryAfter);
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail ?? JSON.stringify(body);
    } catch { /* keep statusText */ }
    throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

async function refreshTokens(): Promise<boolean> {
  const refresh = getRefreshToken();
  if (!refresh) return false;
  try {
    const res = await fetch(`${API_URL}/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refresh }),
    });
    if (!res.ok) return false;
    const data = await res.json();
    localStorage.setItem(ACCESS_KEY, data.access_token);
    if (data.refresh_token) localStorage.setItem(REFRESH_KEY, data.refresh_token);
    return true;
  } catch {
    return false;
  }
}

// --- auth ------------------------------------------------------------------
export async function login(email: string, password: string): Promise<User> {
  const form = new URLSearchParams({ username: email, password });
  const res = await fetch(`${API_URL}/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: form,
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, body.detail ?? "Login failed");
  }
  const data = await res.json();
  // Store the tokens BEFORE fetching /auth/me — that call needs
  // the new access token in the Authorization header. /auth/me is
  // the source of truth for the profile, not the login body.
  localStorage.setItem(ACCESS_KEY, data.access_token);
  if (data.refresh_token) localStorage.setItem(REFRESH_KEY, data.refresh_token);
  const me = await request<User>("/auth/me");
  saveSession(data, me);
  return me;
}

export async function logout(): Promise<void> {
  const refresh = getRefreshToken();
  try {
    if (refresh) {
      await fetch(`${API_URL}/auth/logout`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: refresh }),
      });
    }
  } finally {
    clearSession();
  }
}

export async function fetchMe(): Promise<User> {
  return request<User>("/auth/me");
}

// --- tickets ---------------------------------------------------------------
export async function listTickets(params?: { status?: string; priority?: string }): Promise<Ticket[]> {
  const q = new URLSearchParams();
  if (params?.status) q.set("status", params.status);
  if (params?.priority) q.set("priority", params.priority);
  const s = q.toString();
  return request<Ticket[]>(`/tickets${s ? `?${s}` : ""}`);
}
export async function getTicket(id: number): Promise<Ticket> {
  return request<Ticket>(`/tickets/${id}`);
}
export async function createTicket(data: { title: string; description?: string; priority?: string; category?: string }): Promise<Ticket> {
  return request<Ticket>("/tickets", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}
export async function updateTicket(id: number, data: Partial<Ticket> & { version?: number }): Promise<Ticket> {
  return request<Ticket>(`/tickets/${id}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(data),
  });
}
export async function listComments(ticketId: number): Promise<Comment[]> {
  return request<Comment[]>(`/tickets/${ticketId}/comments`);
}
export async function addComment(ticketId: number, content: string): Promise<Comment> {
  return request<Comment>(`/tickets/${ticketId}/comments`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
}
export async function draftReply(ticketId: number): Promise<{ draft: string; citations: Citation[]; comment_id: number }> {
  return request(`/tickets/${ticketId}/draft-reply`, { method: "POST" });
}

// --- copilot ---------------------------------------------------------------
export async function askCopilot(question: string, conversationId?: string | null): Promise<AskResult> {
  return request<AskResult>("/copilot/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question, conversation_id: conversationId ?? undefined }),
  });
}
export async function copilotHistory(): Promise<AuditLog[]> {
  return request<AuditLog[]>("/copilot/history");
}

// --- documents + jobs -------------------------------------------------------
export async function listDocuments(q?: string): Promise<Doc[]> {
  return request<Doc[]>(`/documents${q ? `?q=${encodeURIComponent(q)}` : ""}`);
}
export async function createDocument(title: string, content: string): Promise<Doc> {
  return request<Doc>("/documents", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, content }),
  });
}
export async function uploadDocument(file: File): Promise<{ job_id: number; document_id: number; title: string; file_type: string; status: string }> {
  const form = new FormData();
  form.append("file", file);
  return request("/documents/upload", { method: "POST", body: form });
}
export async function deleteDocument(id: number): Promise<void> {
  await request(`/documents/${id}`, { method: "DELETE" });
}
export async function listJobs(): Promise<Job[]> {
  return request<Job[]>("/jobs");
}
export async function getJob(id: number): Promise<Job> {
  return request<Job>(`/jobs/${id}`);
}
export async function reindex(): Promise<Job> {
  return request<Job>("/jobs/reindex", { method: "POST" });
}

// --- agent -----------------------------------------------------------------
export async function agentChat(message: string, conversationId?: string | null): Promise<AgentChatResult> {
  return request<AgentChatResult>("/agent/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, conversation_id: conversationId ?? undefined }),
  });
}
export async function listApprovals(): Promise<PendingAction[]> {
  return request<PendingAction[]>("/agent/approvals");
}
export async function decideApproval(id: number, approve: boolean): Promise<PendingAction> {
  return request<PendingAction>(`/agent/approvals/${id}/${approve ? "approve" : "reject"}`, { method: "POST" });
}
export async function listRefunds(): Promise<Refund[]> {
  return request<Refund[]>("/agent/refunds");
}

// --- analytics / admin ------------------------------------------------------
export async function analyticsSummary(): Promise<AnalyticsSummary> {
  return request<AnalyticsSummary>("/analytics/summary");
}
export async function tokenUsage(): Promise<TokenUsage> {
  return request<TokenUsage>("/analytics/token-usage");
}
export async function listUsers(): Promise<User[]> {
  return request<User[]>("/users");
}
export async function changeRole(userId: number, role: string): Promise<User> {
  return request<User>(`/users/${userId}/role`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ role }),
  });
}
export async function listOrgs(): Promise<Org[]> {
  return request<Org[]>("/platform/orgs");
}
export async function createOrg(name: string): Promise<Org> {
  return request<Org>("/platform/orgs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name }),
  });
}
export async function health(): Promise<{ status: string; cache_backend: string; version: string }> {
  const res = await fetch(`${API_URL}/health`);
  return res.json();
}
