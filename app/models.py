# Database models — the tables. (SQLAlchemy ORM: each class is
# one table, each attribute is one column.)
#
# The golden rule of multi-tenancy: EVERY row that belongs to a
# customer carries an org_id, and EVERY query filters by it.
# Forget the filter once, and one company sees another company's
# tickets. The tests check exactly this.
#
# Tenant naming: the tenant is called Organisation and the column
# is org_id. That IS the "company_id" of SPEC.md — same concept,
# local name. A rename is a trivial migration later.
#
# Phase 1 tables: Organisation, User, Ticket.
# Phase 2 adds: Comment, Document, DocumentChunk, AuditLog,
# RefreshToken, VerificationToken. Ticket also gains classification
# columns (category / sentiment / department / suggested_action)
# and resolved_at, which the analytics endpoint uses.

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from .database import Base


class Organisation(Base):
    __tablename__ = "organisations"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(200), nullable=False, unique=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    users = relationship("User", back_populates="org")
    tickets = relationship("Ticket", back_populates="org")
    documents = relationship("Document", back_populates="org")
    audit_logs = relationship("AuditLog", back_populates="org")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    # Which org this person belongs to. NOT nullable: a user
    # without an org belongs nowhere, and nowhere is a bug.
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    email = Column(String(200), unique=True, index=True, nullable=False)
    # NEVER a plain-text password. Only the bcrypt hash, made by
    # security.hash_password(). See security.py for why.
    hashed_password = Column(String(300), nullable=False)
    # Roles: "admin" | "agent" | "customer". (SPEC.md: Super Admin
    # arrives in Phase 5 as an admin of a platform organisation.)
    role = Column(String(20), nullable=False, default="customer")
    # Email verification stub (Phase 2): set True by /auth/verify-email.
    email_verified = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    org = relationship("Organisation", back_populates="users")


class Ticket(Base):
    __tablename__ = "tickets"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    # Who opened the ticket. Customers may only ever see tickets
    # where created_by == their own id.
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    # Who is working on it. Nullable: a fresh ticket has nobody.
    assigned_to = Column(Integer, ForeignKey("users.id"), nullable=True)
    title = Column(String(300), nullable=False)
    description = Column(Text, nullable=False, default="")
    # Status: "open" | "in_progress" | "resolved" | "closed"
    status = Column(String(30), nullable=False, default="open")
    # Priority: "low" | "medium" | "high" | "urgent"
    priority = Column(String(20), nullable=False, default="medium")
    # --- Phase 2: structured AI classification (see classifier.py) ---
    category = Column(String(100), nullable=False, default="general")
    sentiment = Column(String(20), nullable=True)
    department = Column(String(100), nullable=True)
    suggested_action = Column(Text, nullable=True)
    resolved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    # onupdate: SQLAlchemy refreshes this automatically on UPDATE.
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Phase 5: optimistic-locking version. Every PATCH bumps it
    # by 1; a client that sends a stale `version` gets 409
    # ("someone else changed this ticket — reload and retry").
    # This is the portable concurrency guard: it works on SQLite
    # today and on Postgres tomorrow, with no row locks held.
    version = Column(Integer, nullable=False, default=1)

    org = relationship("Organisation", back_populates="tickets")
    comments = relationship("Comment", back_populates="ticket", cascade="all, delete-orphan")


class Comment(Base):
    __tablename__ = "comments"

    id = Column(Integer, primary_key=True, index=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), nullable=False)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    content = Column(Text, nullable=False)
    # Draft replies from the copilot are saved here with
    # is_draft=True. Drafts are never sent automatically.
    is_draft = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    ticket = relationship("Ticket", back_populates="comments")


class Document(Base):
    __tablename__ = "documents"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    title = Column(String(300), nullable=False)
    # Original file name for uploads (e.g. "refund-policy.pdf");
    # None for docs created via the JSON endpoint.
    filename = Column(String(300), nullable=True)
    # "txt" | "pdf" | "docx"
    file_type = Column(String(10), nullable=False, default="txt")
    # Extracted plain text — this is what gets chunked and indexed.
    content = Column(Text, nullable=False)
    uploaded_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow)

    org = relationship("Organisation", back_populates="documents")
    chunks = relationship("DocumentChunk", back_populates="document", cascade="all, delete-orphan")


class DocumentChunk(Base):
    """One retrievable unit of a document. ~500 chars with overlap,
    so a question can match the exact paragraph that answers it.
    page_ref is a best-effort "p.2" derived from character offset
    (real page numbers arrive with PDF parsing in Phase 3)."""
    __tablename__ = "document_chunks"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(Integer, ForeignKey("documents.id"), nullable=False)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    chunk_index = Column(Integer, nullable=False, default=0)
    page_ref = Column(String(20), nullable=False, default="p.1")
    text = Column(Text, nullable=False)
    # Phase 5: pgvector-ready. The embedding lives here as a JSON
    # array of floats (portable: works on SQLite and Postgres
    # today). When real embeddings land (spec Phase 3), the
    # migration swaps this for a pgvector `vector(1536)` column —
    # the Alembic migration already creates the `vector`
    # extension on Postgres, so that swap is a column change,
    # not an infrastructure change. No code reads this yet.
    embedding_json = Column(Text, nullable=True)

    document = relationship("Document", back_populates="chunks")


class AuditLog(Base):
    """Every copilot ask, logged. This is the audit trail AND the
    conversation history (grouped by conversation_id)."""
    __tablename__ = "audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    question = Column(Text, nullable=False)
    answer = Column(Text, nullable=False, default="")
    confidence = Column(Float, nullable=False, default=0.0)
    ticket_id = Column(Integer, ForeignKey("tickets.id"), nullable=True)
    # Citations stored as JSON: [{doc_id, document_title, page_ref,
    # chunk_index, excerpt, score}] — so history shows what the
    # answer was based on, long after the fact.
    citations_json = Column(Text, nullable=False, default="[]")
    latency_ms = Column(Integer, nullable=False, default=0)
    tokens_estimated = Column(Integer, nullable=False, default=0)
    # Phase 4: split the estimate into prompt / completion, so
    # /analytics/token-usage can report cost per side. Copilot
    # asks estimate both from text length (~4 chars/token);
    # agent turns record real provider usage when a key is set.
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    conversation_id = Column(String(64), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)

    org = relationship("Organisation", back_populates="audit_logs")


class RefreshToken(Base):
    """Refresh tokens are stored (hashed) so they can be revoked.
    A JWT alone cannot be revoked — that is why the long-lived
    token lives in the DB and the short-lived access token doesn't."""
    __tablename__ = "refresh_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    token_hash = Column(String(128), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    revoked = Column(Boolean, default=False)
    # Phase 5: refresh-token rotation. When a token is consumed
    # by POST /auth/refresh it is revoked AND marked rotated, so
    # presenting it again is provably a REUSE (a stolen token
    # being replayed), not just an old logout — reuse revokes
    # every refresh token the user owns (see security.py).
    # A plain logout revokes without setting rotated.
    rotated = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


class VerificationToken(Base):
    """One table for both stubbed flows: purpose is
    'email_verify' or 'password_reset'. Tokens are stored hashed;
    the plain token is only ever logged (dev) / emailed (later)."""
    __tablename__ = "verification_tokens"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    purpose = Column(String(30), nullable=False)
    token_hash = Column(String(128), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    used = Column(Boolean, default=False)
    created_at = Column(DateTime, default=datetime.utcnow)


# --- Phase 3: agent, approvals, orders, refunds ---

class Order(Base):
    """A customer's order, owned by one org. Small seeded table so
    get_order_status answers from real rows instead of only the
    Phase 2 demo dict (the dict stays as a fallback for order
    numbers with no row, so old tests keep passing)."""
    __tablename__ = "orders"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    order_number = Column(String(30), nullable=False, index=True)
    status = Column(String(50), nullable=False, default="processing")
    total_amount = Column(Float, nullable=False, default=0.0)
    created_at = Column(DateTime, default=datetime.utcnow)


class Refund(Base):
    """Proof a refund actually happened. A Refund row is created
    ONLY when a human approves a pending refund action — never by
    the agent alone. That is the whole point of the approval queue."""
    __tablename__ = "refunds"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    order_number = Column(String(30), nullable=False)
    amount = Column(Float, nullable=False)
    status = Column(String(30), nullable=False, default="issued")
    requested_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    pending_action_id = Column(Integer, ForeignKey("pending_actions.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class PendingAction(Base):
    """The human-approval queue (SPEC.md section 5, Feature 5).
    A consequential tool call (money, deletes, external sends)
    never executes directly: the agent writes a row here with
    status 'pending' and stops. An agent/admin approves (the
    action executes, result stored) or rejects (nothing executes).
    arguments_json is the validated tool arguments — re-validated
    at execution time, so a tampered row cannot run bad args."""
    __tablename__ = "pending_actions"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    requested_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    tool_name = Column(String(100), nullable=False)
    arguments_json = Column(Text, nullable=False, default="{}")
    reason = Column(Text, nullable=False, default="")
    # "pending" | "approved" | "rejected"
    status = Column(String(20), nullable=False, default="pending")
    decided_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    decided_at = Column(DateTime, nullable=True)
    result_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)


class AgentTurn(Base):
    """One POST /agent/chat turn: the message, the answer, which
    model/planner ran, cost (tokens — 0 for the local planner),
    latency, the tool-call trace and whether it fell back to local.
    This is the cost/token tracking the analytics endpoint reads."""
    __tablename__ = "agent_turns"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    conversation_id = Column(String(64), nullable=True)
    message = Column(Text, nullable=False)
    answer = Column(Text, nullable=False, default="")
    model = Column(String(100), nullable=False, default="local-planner")
    prompt_tokens = Column(Integer, nullable=False, default=0)
    completion_tokens = Column(Integer, nullable=False, default=0)
    latency_ms = Column(Integer, nullable=False, default=0)
    # JSON: [{tool, arguments, status, result_summary, pending_action_id}]
    tool_calls_json = Column(Text, nullable=False, default="[]")
    fallback = Column(Boolean, default=False)
    # "answered" | "approval_pending" | "clarification" | "refused"
    status = Column(String(30), nullable=False, default="answered")
    created_at = Column(DateTime, default=datetime.utcnow)


class AgentEvent(Base):
    """Audit trail for agent steps. Every agent step — plan,
    tool call, approval request, approval decision, execution —
    writes one row here (the turn itself also lands in the
    copilot AuditLog, so /copilot/history stays complete).
    detail_json holds the step's facts, never raw secrets."""
    __tablename__ = "agent_events"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    conversation_id = Column(String(64), nullable=True)
    # "plan" | "tool_call" | "approval_requested" |
    # "approval_decision" | "execution" | "answer" | "plan_invalid"
    event_type = Column(String(40), nullable=False)
    detail_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, default=datetime.utcnow)

# --- Phase 4: background jobs + idempotency ---

class Job(Base):
    """One background job. Created by an API call (doc upload,
    reindex), executed by a worker — FastAPI BackgroundTasks in
    dev, the app/worker.py poll loop, or Celery in production.
    Status: pending | running | done | failed. The payload is
    JSON (e.g. {"document_id": 3}); the result is JSON too
    (e.g. {"chunks": 4}). A job belongs to one org, and only
    that org's admins/agents may list it — same rule as tickets."""
    __tablename__ = "jobs"

    id = Column(Integer, primary_key=True, index=True)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    kind = Column(String(50), nullable=False)  # document_ingest | reindex
    status = Column(String(20), nullable=False, default="pending")
    payload_json = Column(Text, nullable=False, default="{}")
    result_json = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    finished_at = Column(DateTime, nullable=True)


class IdempotencyKey(Base):
    """Idempotency: the client retries POST /tickets or
    POST /copilot/ask with the same Idempotency-Key header and
    the same payload, and gets the STORED response back instead
    of a duplicate ticket / duplicate ask. Same key + same user
    + same endpoint + DIFFERENT payload is a 409 — the key is
    not a licence to replay a different request. Rows expire
    after 24 h (checked lazily on lookup)."""
    __tablename__ = "idempotency_keys"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    org_id = Column(Integer, ForeignKey("organisations.id"), nullable=False)
    endpoint = Column(String(100), nullable=False)
    key = Column(String(200), nullable=False)
    request_hash = Column(String(64), nullable=False)
    response_json = Column(Text, nullable=False)
    status_code = Column(Integer, nullable=False, default=200)
    created_at = Column(DateTime, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "endpoint", "key", name="uq_idem_user_endpoint_key"),
    )
