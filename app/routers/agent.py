# Agent routes — Phase 3 (SPEC.md section 5 + Feature 5).
#
#   POST /agent/chat                     — talk to the agent
#   GET  /agent/approvals                — the human-approval queue
#   GET  /agent/approvals/{id}
#   POST /agent/approvals/{id}/approve   — agent/admin: run the action
#   POST /agent/approvals/{id}/reject    — agent/admin: leave it undone
#   GET  /agent/turns                    — agent turn history (cost/tokens)
#   GET  /agent/events                   — per-step audit trail
#   GET  /agent/refunds                  — refunds that were approved+issued
#
# Visibility, same rules as everywhere else: customers see only
# their own turns / approval requests / events; agents/admins see
# the whole org; another org's rows are 403, never 404.
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .. import agent as agent_engine
from ..database import get_db
from ..models import AgentEvent, AgentTurn, PendingAction, Refund, User
from ..schemas import (
    AgentChatIn, AgentChatOut, AgentEventOut, AgentTurnOut,
    PendingActionOut, RefundOut,
)
from ..security import check_same_org, get_current_user, require_roles
from .copilot import _check_rate_limit

router = APIRouter(prefix="/agent", tags=["agent"])


def _action_to_out(a: PendingAction) -> PendingActionOut:
    try:
        args = json.loads(a.arguments_json or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        args = {}
    try:
        result = json.loads(a.result_json) if a.result_json else None
    except (json.JSONDecodeError, TypeError, ValueError):
        result = None
    return PendingActionOut(id=a.id, org_id=a.org_id, requested_by=a.requested_by,
                            tool_name=a.tool_name, arguments=args, reason=a.reason,
                            status=a.status, decided_by=a.decided_by,
                            decided_at=a.decided_at, result=result,
                            created_at=a.created_at)


def _turn_to_out(t: AgentTurn) -> AgentTurnOut:
    try:
        calls = json.loads(t.tool_calls_json or "[]")
    except (json.JSONDecodeError, TypeError, ValueError):
        calls = []
    return AgentTurnOut(id=t.id, user_id=t.user_id, message=t.message,
                        answer=t.answer, model=t.model,
                        prompt_tokens=t.prompt_tokens,
                        completion_tokens=t.completion_tokens,
                        latency_ms=t.latency_ms, tool_calls=calls,
                        fallback=t.fallback, status=t.status,
                        conversation_id=t.conversation_id, created_at=t.created_at)


def _event_to_out(e: AgentEvent) -> AgentEventOut:
    try:
        detail = json.loads(e.detail_json or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        detail = {}
    return AgentEventOut(id=e.id, user_id=e.user_id,
                         conversation_id=e.conversation_id,
                         event_type=e.event_type, detail=detail,
                         created_at=e.created_at)


def _get_action_or_403(action_id: int, user: User, db: Session) -> PendingAction:
    a = db.query(PendingAction).filter(PendingAction.id == action_id).first()
    if a is None:
        raise HTTPException(status_code=404, detail="Approval request not found")
    check_same_org(user, a.org_id)
    if user.role == "customer" and a.requested_by != user.id:
        raise HTTPException(
            status_code=403, detail="Customers can only view their own approval requests")
    return a


@router.post("/chat", response_model=AgentChatOut)
def chat(payload: AgentChatIn, user: User = Depends(get_current_user),
         db: Session = Depends(get_db)):
    """Talk to the agent in natural language. Same 10/min rate
    limit as /copilot/ask. The response carries the answer, the
    tool-call trace, citations (when RAG was used), and any
    approval-request ids for consequential actions."""
    _check_rate_limit(user.id)
    return agent_engine.run_agent_turn(db, user, payload.message,
                                       payload.conversation_id)


@router.get("/approvals", response_model=list[PendingActionOut])
def list_approvals(user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    """The approval queue. Agents/admins see the org's queue;
    customers see only requests they made."""
    q = db.query(PendingAction).filter(PendingAction.org_id == user.org_id)
    if user.role == "customer":
        q = q.filter(PendingAction.requested_by == user.id)
    return [_action_to_out(a) for a in q.order_by(PendingAction.id.desc()).all()]


@router.get("/approvals/{action_id}", response_model=PendingActionOut)
def get_approval(action_id: int, user: User = Depends(get_current_user),
                 db: Session = Depends(get_db)):
    return _action_to_out(_get_action_or_403(action_id, user, db))


@router.post("/approvals/{action_id}/approve", response_model=PendingActionOut)
def approve(action_id: int, user: User = Depends(require_roles("admin", "agent")),
            db: Session = Depends(get_db)):
    """Approve AND execute. The stored arguments are re-validated
    and run with the approver as the caller; the result is stored
    on the row and the decision is audit-logged. Approving twice
    is a 409 — an action executes at most once."""
    a = _get_action_or_403(action_id, user, db)
    if a.status != "pending":
        raise HTTPException(status_code=409,
                            detail=f"Already {a.status} — an action executes at most once")
    result = agent_engine.execute_pending_action(db, a, user)
    a.status = "approved"
    a.decided_by = user.id
    a.decided_at = datetime.utcnow()
    a.result_json = json.dumps(result, default=str)
    db.commit()
    db.refresh(a)
    agent_engine._event(db, user, None, "approval_decision",
                        {"pending_action_id": a.id, "decision": "approved",
                         "tool": a.tool_name, "decided_by": user.id})
    agent_engine._event(db, user, None, "execution",
                        {"pending_action_id": a.id, "tool": a.tool_name,
                         "result": result})
    return _action_to_out(a)


@router.post("/approvals/{action_id}/reject", response_model=PendingActionOut)
def reject(action_id: int, user: User = Depends(require_roles("admin", "agent")),
           db: Session = Depends(get_db)):
    """Reject: the action stays unexecuted, forever. Nothing
    moves, nothing is deleted, no money changes hands."""
    a = _get_action_or_403(action_id, user, db)
    if a.status != "pending":
        raise HTTPException(status_code=409, detail=f"Already {a.status}")
    a.status = "rejected"
    a.decided_by = user.id
    a.decided_at = datetime.utcnow()
    a.result_json = json.dumps({"status": "rejected",
                                "detail": "Rejected by a human — action not executed."})
    db.commit()
    db.refresh(a)
    agent_engine._event(db, user, None, "approval_decision",
                        {"pending_action_id": a.id, "decision": "rejected",
                         "tool": a.tool_name, "decided_by": user.id})
    return _action_to_out(a)


@router.get("/turns", response_model=list[AgentTurnOut])
def list_turns(user: User = Depends(get_current_user),
               db: Session = Depends(get_db)):
    """Agent turn history with model / tokens / latency / fallback
    per turn. Customers see only their own turns."""
    q = db.query(AgentTurn).filter(AgentTurn.org_id == user.org_id)
    if user.role == "customer":
        q = q.filter(AgentTurn.user_id == user.id)
    return [_turn_to_out(t) for t in q.order_by(AgentTurn.id.desc()).limit(50).all()]


@router.get("/events", response_model=list[AgentEventOut])
def list_events(user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    """Per-step audit trail: plan, tool_call, approval_requested,
    approval_decision, execution, answer. Customers see only
    their own events."""
    q = db.query(AgentEvent).filter(AgentEvent.org_id == user.org_id)
    if user.role == "customer":
        q = q.filter(AgentEvent.user_id == user.id)
    return [_event_to_out(e) for e in q.order_by(AgentEvent.id.desc()).limit(100).all()]


@router.get("/refunds", response_model=list[RefundOut])
def list_refunds(user: User = Depends(require_roles("admin", "agent")),
                 db: Session = Depends(get_db)):
    """Refunds that were approved and issued in this org. A refund
    only exists here if a human approved it — that is the proof
    the approval queue works."""
    return db.query(Refund).filter(Refund.org_id == user.org_id)\
        .order_by(Refund.id.desc()).all()
