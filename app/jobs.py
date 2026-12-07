"""Background jobs — Phase 4.

A Job row is the contract between the API and the worker:
the API creates it (status pending) and returns the id, the
worker picks it up, runs it, and writes the result. Three ways
to run the worker — same process_job() function in all of them:

* FastAPI BackgroundTasks (dev default): the API process runs
  the job itself, right after responding.
* app/worker.py poll loop: `python -m app.worker` — a separate
  process that claims pending jobs from the DB.
* Celery (production): app/celery_app.py — same task, Redis broker.

Kinds: "document_ingest" {document_id} and "reindex" {org_id}.
"""
import json
from datetime import datetime

from . import rag
from .cache import invalidate_org_rag
from .database import SessionLocal
from .models import Document, Job


def create_job(db, org_id: int, kind: str, payload: dict, created_by: int | None = None) -> Job:
    job = Job(org_id=org_id, kind=kind, status="pending",
              payload_json=json.dumps(payload), created_by=created_by)
    db.add(job)
    db.commit()
    db.refresh(job)
    return job


def _payload(job: Job) -> dict:
    try:
        return json.loads(job.payload_json or "{}")
    except (json.JSONDecodeError, TypeError, ValueError):
        return {}


def _run_document_ingest(db, job: Job, payload: dict) -> dict:
    doc = db.query(Document).filter(Document.id == payload.get("document_id")).first()
    if doc is None:
        raise ValueError(f"Document {payload.get('document_id')} not found")
    if doc.org_id != job.org_id:
        raise ValueError("Document belongs to another organisation")
    n = rag.ingest_document(db, doc)
    invalidate_org_rag(job.org_id)
    return {"document_id": doc.id, "title": doc.title, "chunks": n}


def _run_reindex(db, job: Job, payload: dict) -> dict:
    """Rebuild the retrieval index for an org: re-chunk every
    document and drop the cached RAG answers, so the copilot
    never answers from stale passages."""
    docs = db.query(Document).filter(Document.org_id == job.org_id).all()
    total = 0
    for doc in docs:
        total += rag.ingest_document(db, doc)
    invalidate_org_rag(job.org_id)
    return {"documents": len(docs), "chunks": total}


_HANDLERS = {"document_ingest": _run_document_ingest, "reindex": _run_reindex}


def process_job(db, job: Job) -> Job:
    """Run one job to completion (or failure), writing status,
    result and finished_at back to the row. Never raises — a
    failed job is a failed ROW, not a crashed worker."""
    job.status = "running"
    db.commit()
    try:
        handler = _HANDLERS.get(job.kind)
        if handler is None:
            raise ValueError(f"Unknown job kind: {job.kind}")
        result = handler(db, job, _payload(job))
        job.status = "done"
        job.result_json = json.dumps(result, default=str)
    except Exception as exc:  # noqa: BLE001 - the row must record it
        db.rollback()
        job.status = "failed"
        job.error = str(exc)[:500]
    job.finished_at = datetime.utcnow()
    db.commit()
    db.refresh(job)
    return job


def run_pending_job(db) -> Job | None:
    """Claim the oldest pending job (any org) and run it.
    Returns the job, or None if the queue is empty."""
    job = (db.query(Job).filter(Job.status == "pending")
           .order_by(Job.id).first())
    if job is None:
        return None
    return process_job(db, job)


def run_job_by_id(job_id: int) -> Job | None:
    """Convenience for BackgroundTasks / Celery: fresh session,
    run one job by id."""
    db = SessionLocal()
    try:
        job = db.query(Job).filter(Job.id == job_id).first()
        return process_job(db, job) if job else None
    finally:
        db.close()
