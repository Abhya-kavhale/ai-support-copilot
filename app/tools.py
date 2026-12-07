"""Agent tool registry — SPEC.md section 5.

Tools are plain Python functions with one rule baked in: every
tool checks the caller's RBAC role and tenant (org_id) before it
does anything, and consequential actions (refunds, deletes,
external sends) NEVER execute here — they return
{"status": "needs_approval"} and wait for a human. Phase 3 wires
these into a plain-Python agent loop (app/agent.py) with a
human-approval queue; the registry, the checks and the approval
rule already exist, so that wiring changes no tool.

Tools:
  get_order_status      — reads the org's Order rows; demo dict
                          is the fallback for unknown order numbers
  search_knowledge_base — real, calls the RAG retriever
  create_support_ticket — real, creates a ticket in the caller's org
  escalate_ticket       — real, bumps a ticket to high + in_progress
  update_ticket_priority — real (Phase 3), agent/admin only
  assign_support_agent  — real (Phase 3), agent/admin only
  issue_refund          — CONSEQUENTIAL: always needs_approval

Phase 3 adds: every tool has a Pydantic argument schema in
ARG_SCHEMAS, validated by the agent BEFORE the tool runs, and the
CONSEQUENTIAL_TOOLS set — the single definition of "changes money,
deletes data, or sends something outside the system". Only tools
in that set go to the approval queue; everything else executes
directly.
"""
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from . import rag
from .models import Order, Ticket, User
from .schemas import TicketPriority

TOOLS = {}


def tool(fn):
    TOOLS[fn.__name__] = fn
    return fn


# --- Argument schemas: the agent validates every tool call
# against these BEFORE running it. Bad args -> the plan is
# rejected, never executed with half-valid data. ---

class GetOrderStatusArgs(BaseModel):
    order_id: str = Field(min_length=1, max_length=30)


class SearchKnowledgeBaseArgs(BaseModel):
    question: str = Field(min_length=1)
    top_k: int = Field(default=3, ge=1, le=5)


class CreateSupportTicketArgs(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""


class EscalateTicketArgs(BaseModel):
    ticket_id: int
    reason: str = ""


class UpdateTicketPriorityArgs(BaseModel):
    ticket_id: int
    priority: TicketPriority


class AssignSupportAgentArgs(BaseModel):
    ticket_id: int
    agent_id: int


class IssueRefundArgs(BaseModel):
    order_id: str = Field(min_length=1, max_length=30)
    amount: float = Field(gt=0, le=100000)


ARG_SCHEMAS = {
    "get_order_status": GetOrderStatusArgs,
    "search_knowledge_base": SearchKnowledgeBaseArgs,
    "create_support_ticket": CreateSupportTicketArgs,
    "escalate_ticket": EscalateTicketArgs,
    "update_ticket_priority": UpdateTicketPriorityArgs,
    "assign_support_agent": AssignSupportAgentArgs,
    "issue_refund": IssueRefundArgs,
}

# Consequential = moves money, deletes data, or sends something
# outside the system. ONLY these tools go to the human-approval
# queue; every other tool executes directly. This set is the
# definition — add a money/deletes/sends tool here and it is
# automatically approval-gated, no route change needed.
CONSEQUENTIAL_TOOLS = {"issue_refund"}


def tool(fn):
    TOOLS[fn.__name__] = fn
    return fn


def _check(user: User, org_id: int, allowed_roles: tuple[str, ...]):
    if user.role not in allowed_roles:
        return {"status": "error", "detail": f"Role {user.role} may not use this tool"}
    if user.org_id != org_id:
        return {"status": "error", "detail": "Cross-organisation access denied"}
    return None


@tool
def get_order_status(db: Session, user: User, order_id: str) -> dict:
    """Reads the caller's org Order rows first; the Phase 2 demo
    dict is only the fallback for order numbers with no row, so
    the old registry test (which uses an empty test DB) still
    passes and seeded demo orders answer from real data."""
    err = _check(user, user.org_id, ("admin", "agent", "customer"))
    if err:
        return err
    row = db.query(Order).filter(
        Order.org_id == user.org_id, Order.order_number == order_id).first()
    if row is not None:
        return {"status": "ok", "order_id": order_id,
                "order_status": row.status, "total_amount": row.total_amount}
    demo = {"#4821": "shipped — arriving in 2 days", "#1001": "delivered", "#1002": "processing"}
    return {"status": "ok", "order_id": order_id,
            "order_status": demo.get(order_id, "not found — check the order number"),
            "note": "Demo data only (no order row for this number)."}


@tool
def search_knowledge_base(db: Session, user: User, question: str, top_k: int = 3) -> dict:
    err = _check(user, user.org_id, ("admin", "agent", "customer"))
    if err:
        return err
    passages = rag.retrieve(db, user.org_id, question, top_k=top_k)
    return {"status": "ok", "passages": passages}


@tool
def create_support_ticket(db: Session, user: User, title: str, description: str = "") -> dict:
    err = _check(user, user.org_id, ("admin", "agent", "customer"))
    if err:
        return err
    from .classifier import classify_ticket

    c = classify_ticket(title, description)
    t = Ticket(org_id=user.org_id, created_by=user.id, title=title, description=description,
               priority=c.priority, category=c.category, sentiment=c.sentiment,
               department=c.department, suggested_action=c.suggested_action)
    db.add(t)
    db.commit()
    db.refresh(t)
    return {"status": "ok", "ticket_id": t.id, "category": c.category, "priority": c.priority}


@tool
def escalate_ticket(db: Session, user: User, ticket_id: int, reason: str = "") -> dict:
    err = _check(user, user.org_id, ("admin", "agent"))
    if err:
        return err
    t = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not t:
        return {"status": "error", "detail": "Ticket not found"}
    if t.org_id != user.org_id:
        return {"status": "error", "detail": "Cross-organisation access denied"}
    t.status = "in_progress"
    t.priority = "high"
    db.commit()
    return {"status": "ok", "ticket_id": t.id, "new_status": "in_progress", "reason": reason}


@tool
def update_ticket_priority(db: Session, user: User, ticket_id: int, priority: str) -> dict:
    """Agent/admin only: change a ticket's priority. Same-org
    check on the ticket itself — a ticket from another org is
    denied, never leaked."""
    err = _check(user, user.org_id, ("admin", "agent"))
    if err:
        return err
    t = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not t:
        return {"status": "error", "detail": "Ticket not found"}
    if t.org_id != user.org_id:
        return {"status": "error", "detail": "Cross-organisation access denied"}
    if priority not in ("low", "medium", "high", "urgent"):
        return {"status": "error", "detail": f"Invalid priority: {priority}"}
    t.priority = priority
    db.commit()
    return {"status": "ok", "ticket_id": t.id, "new_priority": priority}


@tool
def assign_support_agent(db: Session, user: User, ticket_id: int, agent_id: int) -> dict:
    """Agent/admin only: assign a ticket to an agent/admin of the
    same org. Assigning to a customer or to a user of another org
    is refused."""
    err = _check(user, user.org_id, ("admin", "agent"))
    if err:
        return err
    t = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not t:
        return {"status": "error", "detail": "Ticket not found"}
    if t.org_id != user.org_id:
        return {"status": "error", "detail": "Cross-organisation access denied"}
    assignee = db.query(User).filter(User.id == agent_id).first()
    if assignee is None or assignee.org_id != user.org_id:
        return {"status": "error", "detail": "Assignee must be a user in your organisation"}
    if assignee.role not in ("admin", "agent"):
        return {"status": "error", "detail": "Assignee must be an agent or admin, not a customer"}
    t.assigned_to = agent_id
    db.commit()
    return {"status": "ok", "ticket_id": t.id, "assigned_to": agent_id,
            "assignee_email": assignee.email}


@tool
def issue_refund(db: Session, user: User, order_id: str, amount: float) -> dict:
    """Consequential action — NEVER executes without human approval.
    This is the rule, demonstrated: the tool returns needs_approval."""
    err = _check(user, user.org_id, ("admin", "agent"))
    if err:
        return err
    return {"status": "needs_approval",
            "detail": f"Refund of {amount} for order {order_id} needs a human to approve it first. No money moved."}


def run_tool(name: str, db: Session, user: User, **kwargs) -> dict:
    fn = TOOLS.get(name)
    if fn is None:
        return {"status": "error", "detail": f"Unknown tool: {name}"}
    return fn(db, user, **kwargs)
