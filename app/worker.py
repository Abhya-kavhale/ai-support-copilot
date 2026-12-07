"""Standalone background worker — Phase 4.

Run it in its own process (it shares only the database with the
API, which is the whole point of the Job table):

    python -m app.worker           # poll forever, every 2 seconds
    python -m app.worker --once    # run pending jobs once, then exit

Each loop claims the oldest pending job, runs it via
jobs.process_job(), and writes the result back to the row.
It never crashes on a bad job: a failure is recorded on the row
(status "failed" + error) and the loop carries on.
"""
import argparse
import sys
import time

from .database import SessionLocal
from .jobs import run_pending_job


def run_once() -> int:
    db = SessionLocal()
    try:
        done = 0
        while True:
            job = run_pending_job(db)
            if job is None:
                return done
            print(f"[worker] job {job.id} ({job.kind}) -> {job.status}", flush=True)
            done += 1
    finally:
        db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Support Copilot background worker")
    parser.add_argument("--once", action="store_true", help="process pending jobs once, then exit")
    parser.add_argument("--interval", type=float, default=2.0, help="poll interval in seconds")
    args = parser.parse_args()
    if args.once:
        print(f"[worker] ran {run_once()} pending job(s)", flush=True)
        return
    print("[worker] polling for jobs — Ctrl-C to stop", flush=True)
    try:
        while True:
            run_once()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n[worker] stopped", flush=True)


if __name__ == "__main__":
    sys.exit(main())
