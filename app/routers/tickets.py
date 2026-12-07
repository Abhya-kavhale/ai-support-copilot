# Ticket routes — the heart of Phase 1.
#
# The access rules, enforced on EVERY route (this is the RBAC):
#
#   Customer: create tickets in their own org; list/view ONLY
#             tickets they created; PATCH only to close their
#             own ticket (status -> "closed", nothing else).
#   Agent:    list/view ALL tickets in their org; assign tickets
#             and change status/priority.
#   Admin:    everything an agent can do, plus user management
#             (see routers/users.py).
#
# Multi-tenancy: every query filters org_id == your org_id.
# A ticket from another org behaves as if it doesn't exist for
# you — except we answer 403 (not 404) so the caller knows the
# denial was about permission, which is what the tests assert.

from datetime import datetime

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from ..cache import RateLimitExceeded, check_rate_limit, invalidate_analytics
from ..classifier import classify_ticket
from ..database import get_db
from ..idempotency import lookup as idem_lookup, store as idem_store
from ..models import Ticket, User
from ..schemas import TicketCreate, TicketOut, TicketPriority, TicketStatus, TicketUpdate
from ..security import check_same_org, get_current_user

router = APIRouter(prefix="/tickets", tags=["tickets"])


def _get_ticket_or_403(ticket_id: int, user: User, db: Session) -> Ticket:
    """Load a ticket and enforce visibility in one place, so no
    route can forget a check. Order matters:
      1. Doesn't exist at all -> 404.
      2. Exists but in another org -> 403 (multi-tenancy).
      3. Exists in your org, but you're a customer and it's not
         yours -> 403 (customers see only their own tickets)."""
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found")
    check_same_org(user, ticket.org_id)
    if user.role == "customer" and ticket.created_by != user.id:
        raise HTTPException(
            status_code=403, detail="Customers can only view their own tickets"
        )
    return ticket


@router.post("", response_model=TicketOut, status_code=201)
def create_ticket(
    data: TicketCreate,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create a ticket. Any role can do this — a customer opening
    a ticket is the whole point. The ticket is stamped with YOUR
    org and YOUR id; the client can't set those. It is also
    classified automatically (Phase 2 keyword classifier;
    Phase 4 swaps in the LLM behind the same model).

    Phase 4: Idempotency-Key header — a retry with the same key
    and same body returns the stored ticket (201, same id)
    instead of a duplicate; same key + different body is 409.
    Rate limit: 30 ticket creates / user / hour (429)."""
    payload = data.model_dump(mode="json")
    idem_key = request.headers.get("Idempotency-Key")
    if idem_key:
        replay = idem_lookup(db, user.id, "/tickets", idem_key, payload)
        if replay is not None:
            stored, status_code = replay
            return JSONResponse(status_code=status_code, content=stored)
    try:
        check_rate_limit(user.id, kind="ticket")
    except RateLimitExceeded as exc:
        raise HTTPException(status_code=429,
                            detail="Rate limit: 30 tickets per hour. Please wait.",
                            headers={"Retry-After": str(exc.retry_after)}) from exc
    c = classify_ticket(data.title, data.description)
    ticket = Ticket(
        org_id=user.org_id,
        created_by=user.id,
        title=data.title,
        description=data.description,
        priority=data.priority,
        category=data.category or c.category,
        sentiment=c.sentiment,
        department=c.department,
        suggested_action=c.suggested_action,
    )
    db.add(ticket)
    db.commit()
    db.refresh(ticket)
    invalidate_analytics(user.org_id)
    out = TicketOut.model_validate(ticket)
    if idem_key:
        idem_store(db, user.id, user.org_id, "/tickets", idem_key,
                   payload, out.model_dump(mode="json"), 201)
    return out


@router.get("", response_model=list[TicketOut])
def list_tickets(
    status: TicketStatus | None = None,
    priority: TicketPriority | None = None,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List tickets, role-scoped. Customers see only their own;
    agents/admins see the whole org. Filter with
    ?status=open&priority=urgent (invalid values -> 422)."""
    query = db.query(Ticket).filter(Ticket.org_id == user.org_id)
    if user.role == "customer":
        query = query.filter(Ticket.created_by == user.id)
    if status:
        query = query.filter(Ticket.status == status)
    if priority:
        query = query.filter(Ticket.priority == priority)
    return query.order_by(Ticket.id.desc()).all()


@router.get("/{ticket_id}", response_model=TicketOut)
def get_ticket(
    ticket_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return _get_ticket_or_403(ticket_id, user, db)


@router.patch("/{ticket_id}", response_model=TicketOut)
def update_ticket(
    ticket_id: int,
    data: TicketUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Update a ticket. Agents/admins can change status, priority,
    assignee, title and description. A customer may ONLY close
    their own ticket (status -> "closed") — anything else is 403.
    This is the one place where the customer's PATCH is allowed,
    and the check below is deliberately strict: if a customer
    sends any field besides status="closed", we refuse the
    whole request rather than silently ignoring fields.

    Phase 5: optimistic locking. If the client sends `version`
    (the version it read with the ticket) and the ticket has
    moved on since, the update is refused with 409 — two agents
    can no longer resolve the same ticket at once and silently
    overwrite each other. A successful update bumps version by 1.
    Omitting `version` keeps the old unconditional behaviour."""
    ticket = _get_ticket_or_403(ticket_id, user, db)

    if data.version is not None and data.version != ticket.version:
        raise HTTPException(
            status_code=409,
            detail=f"Ticket was changed by someone else (current version "
                   f"{ticket.version}, you sent {data.version}). "
                   f"Reload the ticket and retry.",
        )

    if user.role == "customer":
        sent = data.model_dump(exclude_unset=True)
        # `version` is a concurrency field, not a change: it does
        # not count against the "only status=closed" rule (the
        # version itself was already checked above).
        sent.pop("version", None)
        if set(sent) != {"status"} or sent.get("status") != "closed":
            raise HTTPException(
                status_code=403,
                detail="Customers can only close their own tickets",
            )
        ticket.status = "closed"
    else:
        if data.assigned_to is not None:
            assignee = db.query(User).filter(User.id == data.assigned_to).first()
            if assignee is None or assignee.org_id != user.org_id:
                raise HTTPException(
                    status_code=400,
                    detail="Assignee must be a user in your organisation",
                )
            ticket.assigned_to = data.assigned_to
        if data.title is not None:
            ticket.title = data.title
        if data.description is not None:
            ticket.description = data.description
        if data.status is not None:
            ticket.status = data.status
            # Track resolution time for analytics: stamp the
            # moment a ticket is resolved/closed, clear it if
            # the ticket is reopened.
            if data.status in ("resolved", "closed"):
                if ticket.resolved_at is None:
                    ticket.resolved_at = datetime.utcnow()
            else:
                ticket.resolved_at = None
        if data.priority is not None:
            ticket.priority = data.priority

    ticket.version = (ticket.version or 1) + 1
    db.commit()
    db.refresh(ticket)
    invalidate_analytics(user.org_id)
    return ticket


# --- HTML form create (no JavaScript) ---
# The home page form posts here with the cookie token; we create
# the ticket and send the browser back to /.

@router.post("/form")
def create_ticket_form(
    title: str = Form(...),
    description: str = Form(""),
    priority: str = Form("medium"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if priority not in ("low", "medium", "high", "urgent"):
        raise HTTPException(status_code=422, detail="Invalid priority")
    if not title.strip():
        raise HTTPException(status_code=422, detail="Title is required")
    c = classify_ticket(title, description)
    ticket = Ticket(
        org_id=user.org_id,
        created_by=user.id,
        title=title.strip(),
        description=description,
        priority=priority,
        category=c.category,
        sentiment=c.sentiment,
        department=c.department,
        suggested_action=c.suggested_action,
    )
    db.add(ticket)
    db.commit()
    return RedirectResponse(url="/", status_code=303)
