# Settings — one place for every "knob" the app needs.
# Values come from environment variables, with safe defaults
# for local development. In production you MUST set SECRET_KEY
# to a long random string (never commit a real one).

import os

# Used to sign JWTs. Anyone who knows this can forge tokens,
# so keep it secret and change it before deploying anywhere.
SECRET_KEY = os.environ.get(
    "SECRET_KEY", "dev-only-change-me-before-deploying"
)
ALGORITHM = "HS256"          # HMAC + SHA-256: the standard JWT signing method
ACCESS_TOKEN_EXPIRE_MINUTES = 60  # access tokens stop working after 1 hour
REFRESH_TOKEN_EXPIRE_DAYS = 7     # refresh tokens live 7 days (stored hashed, revocable)

# Database connection. SQLite by default: a single file (support.db)
# in the project folder — zero setup, perfect for learning and demos.
# Target is PostgreSQL + pgvector (see docker-compose.yml):
#   DATABASE_URL="postgresql+psycopg2://copilot:copilot@localhost:5432/support_copilot"
# Nothing else changes — SQLAlchemy speaks the same language to
# SQLite and Postgres. That is the whole point of using an ORM.
DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./support.db")

# Redis (Phase 4: cache + rate limiting + Celery broker).
# app/cache.py uses it when REDIS_URL answers a ping, and falls
# back to an in-memory cache otherwise — the app runs with no
# Redis installed and no server running.
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

# LLM provider (Phase 4). Leave unset for the free local
# extractive client (app/llm.py). Set it and OpenAIClient takes over
# behind the same interface.
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-4o-mini")

# Dev-only: when "1", the forgot-password / email-verification stubs
# return the token in the API response so the flow can be tested
# without an email service. Set to "0" in any shared environment.
DEV_MODE = os.environ.get("DEV_MODE", "1") == "1"

# Phase 5: email-verification enforcement. Default ON: login
# (and the HTML login form) refuse accounts whose email is not
# verified, with a 403 telling the user to verify. Set to "0" to
# run open (e.g. a throwaway demo where you don't want the extra
# step) — not recommended for anything shared. Seed users are
# created verified, so the demo logins are unaffected.
REQUIRE_EMAIL_VERIFICATION = os.environ.get("REQUIRE_EMAIL_VERIFICATION", "1") == "1"

# Phase 5: LLM retry policy (app/retry.py). How many times the
# LLM seam retries a transient provider failure, and the first
# backoff delay in seconds (doubles each attempt, capped at 8 s).
LLM_RETRY_MAX_ATTEMPTS = int(os.environ.get("LLM_RETRY_MAX_ATTEMPTS", "3"))
LLM_RETRY_BASE_DELAY = float(os.environ.get("LLM_RETRY_BASE_DELAY", "0.5"))
