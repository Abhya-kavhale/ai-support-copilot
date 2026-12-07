# Pydantic schemas — the shapes of data going in and out of the API.
# (Lesson 4 idea: Pydantic validates every request before your code
# runs. Bad data gets a 422 error with a clear message.)
#
# Two kinds of schema per resource:
#   ...Create / ...Update  — what the client sends us (input)
#   ...Out                — what we send back (output). Never
#                          includes hashed_password — the client
#                          must never see password hashes.

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

# NOTE: we validate emails with a small regex instead of
# pydantic's EmailStr, because EmailStr rejects ".test" demo
# domains (admin@acme.test) — email-validator treats .test as a
# reserved TLD. This regex just checks "something@something.tld".

# The allowed words for status and priority. Literal means Pydantic
# rejects anything else with a 422 — e.g. status="banana" fails.
TicketStatus = Literal["open", "in_progress", "resolved", "closed"]
TicketPriority = Literal["low", "medium", "high", "urgent"]
# Phase 5: "super_admin" is the platform admin (SPEC.md roles).
# They belong to the special "Platform" org and manage
# organisations, not tickets — see routers/platform.py. The
# RoleUpdate used by company admins can never grant it.
Role = Literal["super_admin", "admin", "agent", "customer"]


# --- Auth ---

class RegisterIn(BaseModel):
    """Register a new account. Exactly one of org_name / org_id:
    - org_name: create a NEW organisation; you become its admin.
    - org_id: join an EXISTING organisation; you join as customer.
      (An admin of that org can promote you later.)
    The role is decided by the server, never by the client — if
    clients could pick their own role, anyone could register as
    admin of someone else's org."""
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    password: str = Field(min_length=6, description="At least 6 characters")
    org_name: Optional[str] = None
    org_id: Optional[int] = None


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: int
    role: str
    org_id: int
    # Phase 2: login also returns a refresh token. Swap it for a
    # new access token at POST /auth/refresh when the access token
    # expires, instead of asking the user to log in again.
    refresh_token: Optional[str] = None


class RefreshIn(BaseModel):
    refresh_token: str


class ForgotPasswordIn(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class ResetPasswordIn(BaseModel):
    token: str
    new_password: str = Field(min_length=6)


class RequestVerificationIn(BaseModel):
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class VerifyEmailIn(BaseModel):
    token: str


class UserOut(BaseModel):
    id: int
    email: str
    role: str
    org_id: int
    email_verified: bool = False
    created_at: Optional[datetime] = None

    class Config:
        # Lets FastAPI build this straight from a SQLAlchemy User.
        from_attributes = True


class RoleUpdate(BaseModel):
    role: Role


# --- Platform (Phase 5: Super Admin) ---

class OrgCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)


class OrgOut(BaseModel):
    id: int
    name: str
    created_at: Optional[datetime] = None
    user_count: int = 0
    ticket_count: int = 0

    class Config:
        from_attributes = True


# --- Tickets ---

class TicketCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    priority: TicketPriority = "medium"
    # Optional: if given, it is kept. If omitted, the local
    # classifier (Phase 2) / LLM (Phase 4) fills it in.
    category: Optional[str] = None


class TicketUpdate(BaseModel):
    # Every field optional: PATCH means "change only what you send".
    title: Optional[str] = Field(default=None, min_length=1, max_length=300)
    description: Optional[str] = None
    status: Optional[TicketStatus] = None
    priority: Optional[TicketPriority] = None
    assigned_to: Optional[int] = None
    # Phase 5: optimistic locking. Send the `version` you read
    # with the ticket; if someone else changed it since, you get
    # 409 instead of silently overwriting their change. Omit it
    # and the update applies unconditionally (old clients keep
    # working).
    version: Optional[int] = None


class TicketOut(BaseModel):
    id: int
    org_id: int
    created_by: int
    assigned_to: Optional[int] = None
    title: str
    description: str
    status: str
    priority: str
    category: str = "general"
    sentiment: Optional[str] = None
    department: Optional[str] = None
    suggested_action: Optional[str] = None
    resolved_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    # Phase 5: optimistic-locking version (see TicketUpdate).
    version: int = 1

    class Config:
        from_attributes = True


class TicketClassification(BaseModel):
    """Structured AI output for a ticket (SPEC.md section 4).
    A Pydantic model, not free text — so code can act on it
    (route to a department, set priority, suggest an action)."""
    category: str
    priority: str
    sentiment: str
    department: str
    suggested_action: str


class CommentCreate(BaseModel):
    content: str = Field(min_length=1)


class CommentOut(BaseModel):
    id: int
    ticket_id: int
    author_id: int
    content: str
    is_draft: bool
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- Knowledge base / Copilot ---

class DocumentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1)


class DocumentOut(BaseModel):
    id: int
    org_id: int
    title: str
    filename: Optional[str] = None
    file_type: str = "txt"
    content: str
    uploaded_by: int
    created_at: Optional[datetime] = None
    # Phase 4: the background ingestion job for this document
    # (None for docs created before jobs existed).
    job_id: Optional[int] = None

    class Config:
        from_attributes = True


class AskIn(BaseModel):
    question: str = Field(min_length=1)
    # Continue a thread: pass back the conversation_id from a
    # previous answer. Omitted -> a new conversation starts.
    conversation_id: Optional[str] = None


class Citation(BaseModel):
    doc_id: int
    document_title: str
    page_ref: str = "p.1"
    chunk_index: int = 0
    excerpt: str
    score: float


class AskOut(BaseModel):
    answer: str
    citations: list[Citation] = []
    confidence: float
    ticket_created: bool = False
    ticket_id: Optional[int] = None
    conversation_id: Optional[str] = None


class DraftReplyOut(BaseModel):
    draft: str
    citations: list[Citation] = []
    comment_id: int


class AuditLogOut(BaseModel):
    id: int
    org_id: int
    user_id: int
    question: str
    answer: str
    confidence: float
    ticket_id: Optional[int] = None
    citations: list[Citation] = []
    latency_ms: int = 0
    tokens_estimated: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    conversation_id: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# --- Analytics ---

class AnalyticsSummary(BaseModel):
    org_id: int
    total_tickets: int
    by_status: dict
    by_category: dict
    avg_resolution_hours: Optional[float] = None
    ai_answered: int
    ai_escalated: int
    ai_escalated_resolved: int
    # Phase 3: agent stats (defaults keep old callers working).
    agent_turns: int = 0
    agent_tool_calls: int = 0
    approvals_pending: int = 0
    approvals_approved: int = 0
    approvals_rejected: int = 0
    agent_fallbacks: int = 0


# --- Agent (Phase 3) ---

class AgentChatIn(BaseModel):
    message: str = Field(min_length=1)
    conversation_id: Optional[str] = None


class ToolCallTrace(BaseModel):
    tool: str
    arguments: dict = {}
    status: str
    result_summary: str = ""
    pending_action_id: Optional[int] = None


class AgentChatOut(BaseModel):
    answer: str
    citations: list[Citation] = []
    tool_calls: list[ToolCallTrace] = []
    pending_action_ids: list[int] = []
    ticket_id: Optional[int] = None
    model: str = "local-planner"
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    fallback: bool = False
    status: str = "answered"
    conversation_id: Optional[str] = None


class PendingActionOut(BaseModel):
    id: int
    org_id: int
    requested_by: int
    tool_name: str
    arguments: dict = {}
    reason: str = ""
    status: str
    decided_by: Optional[int] = None
    decided_at: Optional[datetime] = None
    result: Optional[dict] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AgentTurnOut(BaseModel):
    id: int
    user_id: int
    message: str
    answer: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int = 0
    tool_calls: list[ToolCallTrace] = []
    fallback: bool = False
    status: str
    conversation_id: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AgentEventOut(BaseModel):
    id: int
    user_id: int
    conversation_id: Optional[str] = None
    event_type: str
    detail: dict = {}
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class RefundOut(BaseModel):
    id: int
    org_id: int
    order_number: str
    amount: float
    status: str
    requested_by: int
    approved_by: Optional[int] = None
    pending_action_id: Optional[int] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True

# --- Phase 4: jobs, ops, token usage ---

class JobOut(BaseModel):
    id: int
    org_id: int
    kind: str
    status: str
    payload: dict = {}
    result: Optional[dict] = None
    error: Optional[str] = None
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class UploadOut(BaseModel):
    """202 response for an async file upload: the document exists,
    ingestion is a job — poll GET /jobs/{job_id} for completion."""
    job_id: int
    document_id: int
    title: str
    file_type: str
    status: str = "pending"


class TokenUsageDay(BaseModel):
    date: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0


class TokenUsageOut(BaseModel):
    org_id: int
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    per_day: list[TokenUsageDay] = []


class HealthOut(BaseModel):
    status: str = "ok"
    db: str = "ok"
    cache_backend: str = "memory"
    uptime_seconds: int = 0
    version: str = "0.5.0"


class CacheHealthOut(BaseModel):
    backend: str
    hits: int = 0
    misses: int = 0
    hit_rate: float = 0.0


class MetricsOut(BaseModel):
    total_asks: int = 0
    total_tickets: int = 0
    total_agent_turns: int = 0
    cache_hits: int = 0
    cache_misses: int = 0
    cache_hit_rate: float = 0.0
    jobs_by_status: dict = {}
    uptime_seconds: int = 0
