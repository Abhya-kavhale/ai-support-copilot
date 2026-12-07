# Jobs — Phase 4 background work.
#
#   GET  /jobs            list own-org jobs (admin/agent), ?status= ?kind=
#   GET  /jobs/{id}       one job, own org only (403 cross-org)
#   POST /jobs/reindex    admin: rebuild the org's retrieval index
#                         (re-chunk every doc + drop cached RAG answers)
#
# Jobs are created by the API (doc upload, reindex) and executed
# by a worker — BackgroundTasks in dev, app/worker.py, or Celery
# in production (app/celery_app.py). Same Job row either way.
import json

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.orm import Session

from ..database import get_db
from ..jobs import create_job, run_job_by_id
from ..models import Job, User
from ..schemas import JobOut
from ..security import get_current_user, require_roles

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _to_out(job: Job) -> JobOut:
    try:
        payload = json.loads(job.payload_json or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        payload = {}
    try:
        result = json.loads(job.result_json) if job.result_json else None
    except (json.JSONDecodeError, TypeError, ValueError):
        result = None
    return JobOut(id=job.id, org_id=job.org_id, kind=job.kind, status=job.status,
                  payload=payload, result=result, error=job.error,
                  created_by=job.created_by, created_at=job.created_at,
                  finished_at=job.finished_at)


@router.get("", response_model=list[JobOut])
def list_jobs(status: str | None = None, kind: str | None = None,
              user: User = Depends(require_roles("admin", "agent")),
              db: Session = Depends(get_db)):
    q = db.query(Job).filter(Job.org_id == user.org_id)
    if status:
        q = q.filter(Job.status == status)
    if kind:
        q = q.filter(Job.kind == kind)
    return [_to_out(j) for j in q.order_by(Job.id.desc()).limit(100).all()]


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: int, user: User = Depends(require_roles("admin", "agent")),
            db: Session = Depends(get_db)):
    from fastapi import HTTPException

    job = db.query(Job).filter(Job.id == job_id).first()
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.org_id != user.org_id:
        raise HTTPException(status_code=403, detail="Forbidden: that belongs to another organisation")
    return _to_out(job)


@router.post("/reindex", response_model=JobOut, status_code=202)
def reindex_org(background: BackgroundTasks,
                user: User = Depends(require_roles("admin")),
                db: Session = Depends(get_db)):
    """Rebuild the retrieval index for the org: re-chunk every
    document and invalidate the cached RAG answers. Returns 202
    with the job — poll GET /jobs/{id} until status is done."""
    job = create_job(db, user.org_id, "reindex", {"org_id": user.org_id},
                     created_by=user.id)
    background.add_task(run_job_by_id, job.id)
    return _to_out(job)
