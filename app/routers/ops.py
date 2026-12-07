# Ops — Phase 4 health, cache and metrics.
#
#   GET /health        public: status, db, cache backend, uptime
#   GET /health/cache  public: which cache backend, hit/miss counts
#   GET /metrics       admin/agent: ask/ticket/agent-turn totals,
#                      cache hit rate, jobs by status
#
# /health is public on purpose: load balancers and uptime checks
# must reach it without a token. /metrics is org-scoped and
# admin/agent only — it is not a way to read another org's numbers.
import time
from collections import Counter

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.orm import Session

from ..cache import get_cache
from ..database import SessionLocal, get_db
from ..models import AgentTurn, AuditLog, Job, Ticket, User
from ..schemas import CacheHealthOut, HealthOut, MetricsOut
from ..security import require_roles

router = APIRouter(tags=["ops"])

STARTED_AT = time.time()
VERSION = "0.5.0"


def _uptime() -> int:
    return int(time.time() - STARTED_AT)


@router.get("/health", response_model=HealthOut)
def health():
    db_status = "ok"
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
    except Exception:
        db_status = "error"
    return HealthOut(status="ok" if db_status == "ok" else "degraded",
                     db=db_status, cache_backend=get_cache().backend,
                     uptime_seconds=_uptime(), version=VERSION)


@router.get("/health/cache", response_model=CacheHealthOut)
def cache_health():
    cache = get_cache()
    total = cache.hits + cache.misses
    return CacheHealthOut(backend=cache.backend, hits=cache.hits,
                          misses=cache.misses,
                          hit_rate=round(cache.hits / total, 2) if total else 0.0)


@router.get("/metrics", response_model=MetricsOut)
def metrics(user: User = Depends(require_roles("admin", "agent")),
            db: Session = Depends(get_db)):
    cache = get_cache()
    total = cache.hits + cache.misses
    jobs = db.query(Job).filter(Job.org_id == user.org_id).all()
    return MetricsOut(
        total_asks=db.query(AuditLog).filter(AuditLog.org_id == user.org_id).count(),
        total_tickets=db.query(Ticket).filter(Ticket.org_id == user.org_id).count(),
        total_agent_turns=db.query(AgentTurn).filter(AgentTurn.org_id == user.org_id).count(),
        cache_hits=cache.hits,
        cache_misses=cache.misses,
        cache_hit_rate=round(cache.hits / total, 2) if total else 0.0,
        jobs_by_status=dict(Counter(j.status for j in jobs)),
        uptime_seconds=_uptime(),
    )
