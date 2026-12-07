# Analytics — SPEC.md section 6. Org-scoped summary for the
# admin dashboard (the Next.js dashboard in Phase 6 consumes
# exactly this endpoint). Admin/agent only; customers never see
# org-wide numbers.
#
# Phase 4: the summary is cached per org (TTL 60 s) and
# invalidated whenever tickets, asks or agent turns change the
# numbers (see cache.invalidate_analytics callers). Token usage
# is NOT cached — it is a cost report, so it reads fresh.
import json
from collections import Counter, defaultdict
from datetime import datetime

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..cache import analytics_key, get_cache
from ..database import get_db
from ..models import AgentTurn, AuditLog, PendingAction, Ticket, User
from ..schemas import AnalyticsSummary, TokenUsageDay, TokenUsageOut
from ..security import get_current_user, require_roles

router = APIRouter(prefix="/analytics", tags=["analytics"])

# Cost model for the token-usage report (documented in README):
# the local model is free, but we price it as if it were a cheap
# hosted model so the report is meaningful once a real provider
# is plugged in. Real provider usage (OpenAI) is recorded on
# AgentTurn rows and priced with the same rate here.
COST_PER_1K_TOKENS_USD = 0.002


def _cost(tokens: int) -> float:
    return round(tokens * COST_PER_1K_TOKENS_USD / 1000, 6)


@router.get("/summary", response_model=AnalyticsSummary)
def summary(user: User = Depends(require_roles("admin", "agent")),
            db: Session = Depends(get_db)):
    cache = get_cache()
    key = analytics_key(user.org_id)
    cached = cache.get(key)
    if cached is not None:
        return AnalyticsSummary(**cached)
    data = _compute_summary(user, db)
    cache.set(key, data.model_dump(mode="json"), ttl=60)
    return data


def _compute_summary(user: User, db: Session) -> AnalyticsSummary:
    tickets = db.query(Ticket).filter(Ticket.org_id == user.org_id).all()
    by_status = dict(Counter(t.status for t in tickets))
    by_category = dict(Counter(t.category for t in tickets))
    resolved = [t for t in tickets if t.resolved_at and t.created_at]
    avg_hours = None
    if resolved:
        secs = [(t.resolved_at - t.created_at).total_seconds() for t in resolved]
        avg_hours = round(sum(secs) / len(secs) / 3600, 2)
    logs = db.query(AuditLog).filter(AuditLog.org_id == user.org_id).all()
    escalated_ids = {log.ticket_id for log in logs if log.ticket_id}
    ai_resolved = sum(1 for t in tickets
                      if t.id in escalated_ids and t.status in ("resolved", "closed"))
    # Phase 3: agent stats from AgentTurn + PendingAction.
    turns = db.query(AgentTurn).filter(AgentTurn.org_id == user.org_id).all()
    tool_calls = 0
    for t in turns:
        try:
            tool_calls += len(json.loads(t.tool_calls_json or "[]"))
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    actions = db.query(PendingAction).filter(PendingAction.org_id == user.org_id).all()
    return AnalyticsSummary(
        org_id=user.org_id,
        total_tickets=len(tickets),
        by_status=by_status,
        by_category=by_category,
        avg_resolution_hours=avg_hours,
        ai_answered=len(logs),
        ai_escalated=len(escalated_ids),
        ai_escalated_resolved=ai_resolved,
        agent_turns=len(turns),
        agent_tool_calls=tool_calls,
        approvals_pending=sum(1 for a in actions if a.status == "pending"),
        approvals_approved=sum(1 for a in actions if a.status == "approved"),
        approvals_rejected=sum(1 for a in actions if a.status == "rejected"),
        agent_fallbacks=sum(1 for t in turns if t.fallback),
    )

@router.get("/token-usage", response_model=TokenUsageOut)
def token_usage(user: User = Depends(require_roles("admin")),
                db: Session = Depends(get_db)):
    """Token + cost report for the org (Phase 4). Copilot asks
    contribute estimated tokens (prompt + completion, ~4 chars
    per token — the local model is free, priced as if hosted so
    the number is meaningful once a real provider is plugged
    in); agent turns contribute real provider usage when a key
    is set (0/0 for the local planner). Admin only — this is
    the org's spend, not a customer's business."""
    per_day: dict[str, dict] = defaultdict(
        lambda: {"prompt": 0, "completion": 0, "total": 0})
    total_prompt = total_completion = 0

    def _add(when, prompt: int, completion: int, total: int):
        nonlocal total_prompt, total_completion
        total_prompt += prompt
        total_completion += completion
        day = (when.date().isoformat() if when else "unknown")
        bucket = per_day[day]
        bucket["prompt"] += prompt
        bucket["completion"] += completion
        bucket["total"] += total

    for log in db.query(AuditLog).filter(AuditLog.org_id == user.org_id).all():
        _add(log.created_at, log.prompt_tokens or 0,
             log.completion_tokens or 0, log.tokens_estimated or 0)
    for turn in db.query(AgentTurn).filter(AgentTurn.org_id == user.org_id).all():
        _add(turn.created_at, turn.prompt_tokens or 0,
             turn.completion_tokens or 0,
             (turn.prompt_tokens or 0) + (turn.completion_tokens or 0))

    total_tokens = total_prompt + total_completion
    # AuditLog tokens_estimated can exceed prompt+completion only
    # if rows predate the split columns; count the larger total.
    audit_total = sum(
        (log.tokens_estimated or 0)
        for log in db.query(AuditLog).filter(AuditLog.org_id == user.org_id).all())
    agent_total = sum(
        (t.prompt_tokens or 0) + (t.completion_tokens or 0)
        for t in db.query(AgentTurn).filter(AgentTurn.org_id == user.org_id).all())
    total_tokens = max(total_tokens, audit_total + agent_total)

    days = [
        TokenUsageDay(date=day, prompt_tokens=b["prompt"],
                      completion_tokens=b["completion"], total_tokens=b["total"],
                      estimated_cost_usd=_cost(b["total"]))
        for day, b in sorted(per_day.items())
    ]
    return TokenUsageOut(
        org_id=user.org_id,
        total_prompt_tokens=total_prompt,
        total_completion_tokens=total_completion,
        total_tokens=total_tokens,
        estimated_cost_usd=_cost(total_tokens),
        per_day=days,
    )
