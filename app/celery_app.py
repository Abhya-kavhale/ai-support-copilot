"""Celery app — Phase 4 production path (stub, import-safe).

In production the ingestion/reindex jobs run on Celery workers
with Redis as the broker (docker-compose.yml already runs Redis),
instead of FastAPI BackgroundTasks in the API process. This
module defines the SAME tasks the Job table describes, so the
API can hand a job to Celery with no other change.

Importing this module NEVER fails: if Celery is not installed,
`celery_app` is None and the task functions are plain functions
(the worker.py poll loop and BackgroundTasks are the fallback).
"""
import os

from .jobs import run_job_by_id

try:
    from celery import Celery

    celery_app = Celery(
        "copilot",
        broker=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
        backend=os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    )
    celery_app.conf.update(task_serializer="json", result_serializer="json",
                           accept_content=["json"], timezone="UTC")

    @celery_app.task(name="copilot.ingest_document")
    def ingest_document_task(job_id: int):
        """Celery task: run the Job row (document_ingest)."""
        return run_job_by_id(job_id)

    @celery_app.task(name="copilot.reindex_org")
    def reindex_org_task(job_id: int):
        """Celery task: run the Job row (reindex)."""
        return run_job_by_id(job_id)

except Exception:  # noqa: BLE001 - Celery is optional
    celery_app = None

    def ingest_document_task(job_id: int):
        """No Celery installed: same work, called directly."""
        return run_job_by_id(job_id)

    def reindex_org_task(job_id: int):
        return run_job_by_id(job_id)
