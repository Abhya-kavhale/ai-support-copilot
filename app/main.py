# AI Support Copilot — Phase 1
# A real backend project: multi-tenant support tickets with
# JWT login + role-based access control (RBAC).
#
# What Phase 1 does:
#   - Organisations (tenants): every user and ticket belongs to one org
#   - Users with roles: admin, agent, customer
#   - Tickets with status + priority, scoped to the user's own org
#   - JWT auth (login gives you a token, token proves who you are)
#   - RBAC: customers see only their own tickets, agents see the
#     whole org's tickets, admins also manage users
#   - A plain no-JavaScript HTML page at / (login + ticket list)
#   - Data in SQLite (a real database file, support.db).
#     A later phase moves this to MySQL — one line changes,
#     see app/config.py.
#
# Phase 2 adds: document upload + RAG answering with citations.
# Phase 3 adds: AI draft replies + approvals + audit logs.
#
# How to run (on your MacBook):
#   1. cd ai-support-copilot
#   2. python3 -m venv venv
#   3. source venv/bin/activate
#   4. pip install -r requirements.txt
#   5. python seed.py            (creates demo org + users + tickets)
#   6. uvicorn app.main:app --reload
#   7. Open http://127.0.0.1:8000        (the HTML page)
#      Open http://127.0.0.1:8000/docs   (try the API there)
#
# Demo logins (created by seed.py):
#   admin@acme.test    / admin123     (admin)
#   agent@acme.test    / agent123     (agent)
#   customer@acme.test / customer123  (customer)

import json
import logging
import os
import time

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from jose import jwt
from sqlalchemy.orm import Session

from . import models
from .database import Base, engine, get_db
from .routers import agent, analytics, auth, copilot, documents, jobs, ops, platform, tickets, users
from .security import get_current_user_optional

# Create all tables on startup (SQLite file appears on first run).
# In a bigger project this is done with Alembic migrations — same
# idea, just a tool that tracks schema changes over time.
Base.metadata.create_all(bind=engine)

app = FastAPI(title="AI Support Copilot — Phase 1 + 2 + 3 + 4 + 5", version="0.5.0")

# ---------- CORS — the dashboard must be allowed to call the API ----------
# The dashboard and the API are different origins (different Render
# subdomains live, different ports locally), so browsers block the
# dashboard's calls unless the API answers with
# Access-Control-Allow-Origin. Without this the live login page
# always shows "Login failed" even with correct credentials: the
# browser blocks the response before the JavaScript can read it,
# and the preflight for calls with an Authorization header gets a
# 405. (curl/Postman do not enforce CORS, which is why a direct
# API login test passes while the browser login fails.)
# Origins come from the CORS_ORIGINS env var (comma-separated);
# the default covers the live frontend and local development.
CORS_ORIGINS = [
    o.strip()
    for o in os.environ.get(
        "CORS_ORIGINS",
        "https://ai-support-copilot-frontend-u7xo.onrender.com,"
        "http://localhost:3000,http://127.0.0.1:3000",
    ).split(",")
    if o.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(platform.router)
app.include_router(users.router)
app.include_router(tickets.router)
app.include_router(documents.router)
app.include_router(copilot.router)
app.include_router(agent.router)
app.include_router(analytics.router)
app.include_router(jobs.router)
app.include_router(ops.router)

# ---------- Phase 4: structured JSON logging + security headers ----------
# One middleware does both, for every request:
#   * logs one JSON line: method, path, org, user, status, latency
#     (org/user come from the JWT claims, unverified — logging
#     only; the routes still verify the token properly).
#   * adds security headers (nosniff, DENY framing, referrer
#     policy, a CSP that still allows FastAPI's Swagger UI CDN).
#   * rejects bodies over 5 MB with 413 before any route runs.
MAX_REQUEST_BYTES = 5 * 1024 * 1024

logger = logging.getLogger("copilot")
if not logger.handlers:
    logging.basicConfig(level=logging.INFO, format="%(message)s")


@app.middleware("http")
async def logging_and_security_middleware(request: Request, call_next):
    started = time.time()
    length = request.headers.get("content-length")
    if length and int(length) > MAX_REQUEST_BYTES:
        return JSONResponse(status_code=413, content={"detail": "Request too large — max 5 MB"})
    org_id = user_id = None
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            claims = jwt.get_unverified_claims(auth.split(" ", 1)[1])
            org_id, user_id = claims.get("org_id"), claims.get("sub")
        except Exception:
            pass
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self' https://cdn.jsdelivr.net; "
        "script-src 'self' https://cdn.jsdelivr.net; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
        "img-src 'self' data:"
    )
    logger.info(json.dumps({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "method": request.method, "path": request.url.path,
        "org_id": org_id, "user_id": user_id,
        "status": response.status_code,
        "latency_ms": int((time.time() - started) * 1000),
    }))
    return response


# ---------- Plain HTML page — no JavaScript ----------
# The browser can't easily hold a JWT token without JavaScript,
# so the HTML page uses a cookie instead: POST /auth/login-form
# checks your password and sets a cookie with the token. Every
# later page load sends that cookie back automatically, and
# get_current_user reads the token from the cookie if there is
# no Authorization header. Same token, two ways to carry it.

@app.get("/", response_class=HTMLResponse)
def home_page(request: Request, db: Session = Depends(get_db)):
    """Home page: login form if logged out, ticket list if logged in."""
    user = get_current_user_optional(request, db)

    if user is None:
        return _login_page()

    # Role-scoped list, same rule as GET /tickets:
    # customers see only their own tickets, agents/admins see the org's.
    query = db.query(models.Ticket).filter(
        models.Ticket.org_id == user.org_id
    )
    if user.role == "customer":
        query = query.filter(models.Ticket.created_by == user.id)
    ticket_list = query.order_by(models.Ticket.id.desc()).all()

    rows = "".join(
        f"<tr><td>{t.id}</td><td>{t.title}</td><td>{t.status}</td>"
        f"<td>{t.priority}</td>"
        f"<td>{'me' if t.created_by == user.id else 'user ' + str(t.created_by)}</td></tr>"
        for t in ticket_list
    ) or "<tr><td colspan='5'>No tickets yet — create your first one below.</td></tr>"

    return f"""<!DOCTYPE html>
<html><head><title>AI Support Copilot</title>
<style>body {{ font-family: sans-serif; max-width: 720px; margin: 40px auto; padding: 0 16px; }}
table {{ border-collapse: collapse; width: 100%; }} td, th {{ border: 1px solid #ccc; padding: 8px; text-align: left; }}
input, select, textarea {{ padding: 8px; margin: 4px 0; width: 100%; box-sizing: border-box; }} button {{ padding: 8px 16px; }}</style>
</head><body>
<h1>AI Support Copilot</h1>
<p>Logged in as <strong>{user.email}</strong> ({user.role}) &nbsp;|&nbsp;
<a href="/docs">API docs</a> &nbsp;|&nbsp; <a href="/auth/logout">Log out</a></p>
<table><tr><th>#</th><th>Title</th><th>Status</th><th>Priority</th><th>Created by</th></tr>{rows}</table>
<h2>New ticket</h2>
<form action="/tickets/form" method="post">
  <input name="title" placeholder="Title — what's wrong?" required><br>
  <textarea name="description" placeholder="Describe the problem..." rows="3"></textarea><br>
  <select name="priority"><option>low</option><option selected>medium</option><option>high</option><option>urgent</option></select><br>
  <button type="submit">Create ticket</button>
</form>
<p>Phase 1 + 2 + 3 + 4 + 5: FastAPI + SQLite + JWT + RBAC + multi-tenancy + local RAG copilot + tool-calling agent with human approval + Redis cache, background jobs, 100-question eval, idempotency, security hardening, Argon2, Super Admin, refresh-token rotation, retry/backoff, optimistic locking and Alembic migrations. Ask the copilot at <a href="/docs">/docs</a> → POST /copilot/ask, or talk to the agent → POST /agent/chat.</p>
</body></html>"""


def _login_page() -> str:
    """Simple login form. Posts to /auth/login-form, which sets a cookie."""
    return """<!DOCTYPE html>
<html><head><title>AI Support Copilot — Login</title>
<style>body { font-family: sans-serif; max-width: 480px; margin: 40px auto; padding: 0 16px; }
input { padding: 8px; margin: 4px 0; width: 100%; box-sizing: border-box; } button { padding: 8px 16px; }</style>
</head><body>
<h1>AI Support Copilot</h1>
<p>Multi-tenant support tickets — JWT auth + role-based access.</p>
<h2>Log in</h2>
<form action="/auth/login-form" method="post">
  <input name="email" type="email" placeholder="Email" required><br>
  <input name="password" type="password" placeholder="Password" required><br>
  <button type="submit">Log in</button>
</form>
<p>Demo accounts (run <code>python seed.py</code> first):<br>
admin@acme.test / admin123 &nbsp;·&nbsp; agent@acme.test / agent123 &nbsp;·&nbsp; customer@acme.test / customer123<br>
super@platform.test / super123 (Super Admin)</p>
<p>Or try the API directly at <a href="/docs">/docs</a> — register a new org there.</p>
</body></html>"""
