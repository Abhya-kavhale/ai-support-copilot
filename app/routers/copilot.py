# Copilot routes — Phase 2 RAG answering (SPEC.md section 3).
#
#   POST /copilot/ask {question, conversation_id?}
#   GET  /copilot/history
#   GET  /audit-logs (admin only)
#   POST /tickets/{id}/draft-reply (agent/admin)
#   GET  /tickets/{id}/comments, POST /tickets/{id}/comments
#   POST /tickets/{id}/classify (agent/admin)
#
# Ask flow: retrieve top-3 chunks from the caller's org ONLY ->
# confidence from the top score -> if >= threshold, answer ONLY
# from the passages (local extractive client) with citations;
# if below, refuse honestly AND auto-create a classified ticket.
# Every ask is audit-logged (question, confidence, citations,
# ticket created, latency, estimated tokens) and grouped by
# conversation_id so a thread can continue.
import json
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from .. import rag
from ..cache import (
    ASK_LIMIT as ASK_LIMIT_PER_MINUTE, RateLimitExceeded, check_rate_limit,
    get_cache, invalidate_analytics, rag_key, reset_rate_limits,
)
from ..classifier import classify_ticket
from ..database import get_db
from ..idempotency import lookup as idem_lookup, store as idem_store
from ..injection import INJECTION_REFUSAL, find_injection
from ..llm import get_llm_client
from ..models import AuditLog, Comment, Ticket, User
from ..schemas import (
    AskIn, AskOut, AuditLogOut, Citation, CommentCreate, CommentOut,
    DraftReplyOut, TicketClassification,
)
from ..security import check_same_org, get_current_user, require_roles
from .tickets import _get_ticket_or_403

router = APIRouter(tags=["copilot"])

LOW_CONFIDENCE = 0.20
# Threshold tuned on the 100-question eval (Phase 4): the lowest
# answerable question scores 0.32, and after the stopword fix the
# highest unanswerable scores ~0.00, so 0.20 sits in the clean gap.
# It was 0.15 in Phase 2, when the set was only 20 questions.
# Phase 4: rate limiting moved to the cache layer (app/cache.py —
# Redis when available, memory fallback). This dict stays as a
# compatibility shim: older code (eval, tests) calls
# copilot._ask_calls.clear() to reset limits, and clear() now
# resets the cache-backed counters too.
ASK_LIMIT_PER_MINUTE = 10


class _AskCallsStore(dict):
    """Dict whose clear() also resets the cache-backed rate
    limiter — keeps eval/run_eval.py and the tests working
    unchanged after the limiter moved to app/cache.py."""

    def clear(self, *args, **kwargs):
        super().clear(*args, **kwargs)
        try:
            reset_rate_limits()
        except Exception:
            pass


_ask_calls: dict[int, list[float]] = _AskCallsStore()


def _check_rate_limit(user_id: int, kind: str = "ask"):
    """Rate limit via the cache layer. Raises 429 with a
    Retry-After header (FastAPI turns the exception into the
    response; the header is set by _rate_limit_response)."""
    try:
        check_rate_limit(user_id, kind=kind)
    except RateLimitExceeded as exc:
        raise HTTPException(
            status_code=429,
            detail=f"Rate limit: {ASK_LIMIT_PER_MINUTE} questions per minute. Please wait.",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc


def _estimate_tokens(text: str) -> int:
    # Rough estimate: ~4 chars per token. Phase 4 logs real
    # prompt/completion tokens from the LLM response.
    return max(1, len(text) // 4)


def _cached_passages(db, user, question: str) -> tuple[list[dict], bool]:
    """RAG retrieval with a 10-minute cache per org+question.
    Returns (passages, was_cache_hit). Only passages are cached
    — the answer, ticket and audit log are built fresh every time,
    so a cached ask never duplicates a ticket."""
    cache = get_cache()
    key = rag_key(user.org_id, question)
    cached = cache.get(key)
    if cached is not None:
        return cached, True
    passages = rag.retrieve(db, user.org_id, question, top_k=3)
    cache.set(key, passages, ttl=600)
    return passages, False


@router.post("/copilot/ask", response_model=AskOut)
def ask(payload: AskIn, request: Request, user: User = Depends(get_current_user),
        db: Session = Depends(get_db)):
    started = time.time()
    # --- Idempotency first: a replay never counts against the
    # rate limit and never creates a second ticket/audit row.
    idem_key = request.headers.get("Idempotency-Key")
    idem_payload = {"question": payload.question,
                    "conversation_id": payload.conversation_id}
    if idem_key:
        replay = idem_lookup(db, user.id, "/copilot/ask", idem_key, idem_payload)
        if replay is not None:
            stored, status_code = replay
            return JSONResponse(status_code=status_code, content=stored)
    _check_rate_limit(user.id)
    conversation_id = payload.conversation_id or uuid.uuid4().hex[:16]
    # --- Prompt-injection denylist (Phase 4): pasted instructions
    # are refused as instructions. The question is still not
    # answered from docs — the user must rephrase in their own
    # words. No ticket is created for an injection attempt.
    injection = find_injection(payload.question)
    if injection:
        answer = INJECTION_REFUSAL
        latency_ms = int((time.time() - started) * 1000)
        log = AuditLog(org_id=user.org_id, user_id=user.id, question=payload.question,
                       answer=answer, confidence=0.0, ticket_id=None,
                       citations_json="[]", latency_ms=latency_ms,
                       tokens_estimated=_estimate_tokens(payload.question + answer),
                       prompt_tokens=_estimate_tokens(payload.question),
                       completion_tokens=_estimate_tokens(answer),
                       conversation_id=conversation_id)
        db.add(log)
        db.commit()
        invalidate_analytics(user.org_id)
        return AskOut(answer=answer, citations=[], confidence=0.0,
                      ticket_created=False, ticket_id=None,
                      conversation_id=conversation_id)
    passages, _cache_hit = _cached_passages(db, user, payload.question)
    confidence = passages[0]["score"] if passages else 0.0
    client = get_llm_client()
    ticket_id = None
    ticket_created = False
    citations = [
        Citation(doc_id=p["doc_id"], document_title=p["doc_title"], page_ref=p["page_ref"],
                 chunk_index=p["chunk_index"], excerpt=p["excerpt"], score=p["score"])
        for p in passages
    ]
    if confidence < LOW_CONFIDENCE:
        # Honest refusal + human escalation. The ticket is
        # classified by the keyword classifier (SPEC.md section 4).
        answer = (
            "I don't have that in your company's docs, so I can't answer it reliably. "
            "I've created a support ticket and a human agent will reply."
        )
        c = classify_ticket(payload.question, "")
        t = Ticket(title=payload.question[:120],
                   description=f"Auto-created by Copilot (low confidence {confidence:.2f}).\nQuestion: {payload.question}",
                   status="open", priority="medium", category=c.category,
                   sentiment=c.sentiment, department=c.department, suggested_action=c.suggested_action,
                   org_id=user.org_id, created_by=user.id)
        db.add(t)
        db.commit()
        db.refresh(t)
        ticket_id, ticket_created = t.id, True
        citations = []
    else:
        answer = client.generate(payload.question, passages)
    latency_ms = int((time.time() - started) * 1000)
    prompt_tokens = _estimate_tokens(payload.question)
    completion_tokens = _estimate_tokens(answer)
    log = AuditLog(org_id=user.org_id, user_id=user.id, question=payload.question,
                   answer=answer, confidence=confidence, ticket_id=ticket_id,
                   citations_json=json.dumps([c.model_dump() for c in citations]),
                   latency_ms=latency_ms,
                   tokens_estimated=prompt_tokens + completion_tokens,
                   prompt_tokens=prompt_tokens,
                   completion_tokens=completion_tokens,
                   conversation_id=conversation_id)
    db.add(log)
    db.commit()
    invalidate_analytics(user.org_id)
    out = AskOut(answer=answer, citations=citations, confidence=confidence,
                 ticket_created=ticket_created, ticket_id=ticket_id,
                 conversation_id=conversation_id)
    if idem_key:
        idem_store(db, user.id, user.org_id, "/copilot/ask", idem_key,
                   idem_payload, out.model_dump(mode="json"), 200)
    return out


def _audit_to_out(row: AuditLog) -> AuditLogOut:
    try:
        cites = [Citation(**c) for c in json.loads(row.citations_json or "[]")]
    except (json.JSONDecodeError, TypeError, ValueError):
        cites = []
    return AuditLogOut(id=row.id, org_id=row.org_id, user_id=row.user_id,
                       question=row.question, answer=row.answer, confidence=row.confidence,
                       ticket_id=row.ticket_id, citations=cites, latency_ms=row.latency_ms,
                       tokens_estimated=row.tokens_estimated,
                       prompt_tokens=row.prompt_tokens or 0,
                       completion_tokens=row.completion_tokens or 0,
                       conversation_id=row.conversation_id, created_at=row.created_at)


@router.get("/copilot/history", response_model=list[AuditLogOut])
def history(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """The caller's past asks in their org, newest first.
    Customers see only their own asks; agents/admins see the org's."""
    q = db.query(AuditLog).filter(AuditLog.org_id == user.org_id)
    if user.role == "customer":
        q = q.filter(AuditLog.user_id == user.id)
    return [_audit_to_out(r) for r in q.order_by(AuditLog.id.desc()).limit(50).all()]


@router.get("/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(user: User = Depends(require_roles("admin")), db: Session = Depends(get_db)):
    return [_audit_to_out(r) for r in
            db.query(AuditLog).filter(AuditLog.org_id == user.org_id)
            .order_by(AuditLog.id.desc()).limit(100).all()]


# ---------- Draft replies + comments + classification ----------

@router.post("/tickets/{ticket_id}/draft-reply", response_model=DraftReplyOut)
def draft_reply(ticket_id: int, user: User = Depends(require_roles("admin", "agent")),
                db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    check_same_org(user, ticket.org_id)
    query = f"{ticket.title} {ticket.description}"
    passages = rag.retrieve(db, user.org_id, query, top_k=3)
    client = get_llm_client()
    body = client.generate(query, passages)
    draft = (f"Hello, thanks for reaching out about \"{ticket.title}\".\n\n"
             f"{body}\n\nBest regards,\nSupport Team")
    comment = Comment(ticket_id=ticket.id, author_id=user.id, content=draft, is_draft=True)
    db.add(comment)
    db.commit()
    db.refresh(comment)
    return DraftReplyOut(
        draft=draft,
        citations=[Citation(doc_id=p["doc_id"], document_title=p["doc_title"], page_ref=p["page_ref"],
                            chunk_index=p["chunk_index"], excerpt=p["excerpt"], score=p["score"])
                   for p in passages],
        comment_id=comment.id)


@router.post("/tickets/{ticket_id}/comments", response_model=CommentOut, status_code=201)
def add_comment(ticket_id: int, payload: CommentCreate, user: User = Depends(get_current_user),
                db: Session = Depends(get_db)):
    ticket = _get_ticket_or_403(ticket_id, user, db)
    c = Comment(ticket_id=ticket.id, author_id=user.id, content=payload.content)
    db.add(c)
    db.commit()
    db.refresh(c)
    return c


@router.get("/tickets/{ticket_id}/comments", response_model=list[CommentOut])
def list_comments(ticket_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    ticket = _get_ticket_or_403(ticket_id, user, db)
    return db.query(Comment).filter(Comment.ticket_id == ticket.id).order_by(Comment.id).all()


@router.post("/tickets/{ticket_id}/classify", response_model=TicketClassification)
def classify(ticket_id: int, user: User = Depends(require_roles("admin", "agent")),
             db: Session = Depends(get_db)):
    """Re-run structured classification on a ticket and save it.
    The classifier is keyword rules in Phase 2, an LLM in Phase 4 —
    same Pydantic model either way."""
    ticket = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not ticket:
        raise HTTPException(status_code=404, detail="Ticket not found")
    check_same_org(user, ticket.org_id)
    c = classify_ticket(ticket.title, ticket.description)
    ticket.category = c.category
    ticket.sentiment = c.sentiment
    ticket.department = c.department
    ticket.suggested_action = c.suggested_action
    db.commit()
    return c
