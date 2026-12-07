# DEPLOY.md — Deployment preparation (Phase 6)

**Status: prepared, NOT executed.** There is no live URL yet. Deploying
needs two things only Soham can do: (1) pick a host, (2) connect it
(create the account / set the secrets). Nothing in this repo deploys
itself, and no credentials are stored here.

## What gets deployed

| Service | Image / source | Port |
|---|---|---|
| `db` | `pgvector/pgvector:pg16` (Postgres 16 + pgvector) | 5432 (internal) |
| `redis` | `redis:7-alpine` | 6379 (internal) |
| `app` | `Dockerfile` (FastAPI, runs `alembic upgrade head` first) | 8000 |
| `frontend` | `frontend/Dockerfile` (Next.js standalone build) | 3000 |

## Environment variables (every host needs these)

| Variable | Example | Notes |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg2://copilot:<password>@<host>:5432/support_copilot` | Managed Postgres on Render/Railway, or the `db` service in Compose. Never SQLite in production. |
| `REDIS_URL` | `redis://<host>:6379/0` | Managed Redis, or the `redis` service in Compose. The app also runs without it (memory fallback) — but then two workers don't share cache/rate limits. |
| `SECRET_KEY` | long random string (e.g. `openssl rand -hex 32`) | Signs JWTs. **Never ship the default `change-me-in-production`.** Rotate it and every session is invalidated. |
| `DEV_MODE` | `0` | `1` returns forgot-password / email-verification tokens in API responses — dev only. |
| `REQUIRE_EMAIL_VERIFICATION` | `1` | Keep on. `0` lets unverified accounts log in (throwaway demos only). |
| `OPENAI_API_KEY` | (optional) | Only if you want real LLM generation/planning. Without it the local extractive client + local planner run — free, no key. |
| `OPENAI_MODEL` | `gpt-4o-mini` | Only used when a key is set. |
| `NEXT_PUBLIC_API_URL` | `https://<your-backend-host>` | **Build-time** variable for the frontend: it is baked into the client bundle, so it must be the public backend URL a browser can reach. Rebuild the frontend if the backend URL changes. |

## Option A — Render / Railway (easiest, recommended first)

No AWS account needed; free tiers exist for all four services.

1. Push this repo to GitHub.
2. **Database:** create a managed Postgres service (Render: "PostgreSQL";
   Railway: add Postgres). Copy its internal `DATABASE_URL`. Enable the
   `vector` extension once: `CREATE EXTENSION IF NOT EXISTS vector;`
   (the Alembic migration does this automatically on first deploy).
3. **Cache:** create a managed Redis service (Render: "Key Value" /
   Redis; Railway: add Redis). Copy its `REDIS_URL`.
4. **Backend (`app`):** create a Web Service from this repo, root
   directory `.`, Docker build (`Dockerfile`). Set the env vars above
   (`DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `DEV_MODE=0`). The
   container runs `alembic upgrade head && uvicorn ...` on start, so
   the schema is created automatically. Health check path: `/health`.
5. **Frontend:** create a second Web Service from this repo, root
   directory `frontend`, Docker build (`frontend/Dockerfile`), build
   arg / env `NEXT_PUBLIC_API_URL=https://<backend-service-url>`.
   Health check path: `/login`.
6. Verify: open the frontend URL, log in with a seeded account
   (run `python seed.py` once against the deployed database, or
   register a new org in the UI), ask the copilot a question, create
   a ticket.

## Option B — AWS (EC2 / ECS outline)

For when you want the AWS line on your resume; more moving parts.

1. **Database:** RDS Postgres 16 (enable the `pgvector` extension in the
   parameter group / `CREATE EXTENSION vector`). Security group: only
   the app servers may reach port 5432.
2. **Cache:** ElastiCache Redis, same VPC, only the app servers may
   reach it.
3. **Backend:** ECS Fargate service (task definition: image from ECR,
   built from `Dockerfile`; env vars from Secrets Manager / SSM, never
   in the task definition). Or a single EC2 instance running
   `docker compose up` for a first deploy. ALB in front, health check
   `/health`, target port 8000.
4. **Frontend:** ECS Fargate service from `frontend/Dockerfile`, or
   Amplify Hosting (build command `npm run build`, env
   `NEXT_PUBLIC_API_URL=<ALB/backend URL>`). ALB health check `/login`.
5. **Secrets:** `SECRET_KEY`, `DATABASE_URL`, `OPENAI_API_KEY` in
   Secrets Manager; the task role reads them, no secret ever lands in
   git or in an env file on disk.
6. **CI/CD:** the GitHub Actions workflow (`.github/workflows/`) runs
   tests on every push; the `deploy` job is disabled until the AWS
   secrets (`AWS_ROLE_TO_ASSUME`, `ECR_REPOSITORY`, `ECS_CLUSTER`,
   `ECS_SERVICE`) are set in the repo — see `deploy.yml`.

## Option C — one machine with Docker Compose

```bash
docker compose up --build -d   # db + redis + app + frontend
# Backend: http://localhost:8000   Frontend: http://localhost:3000
# First run: docker compose exec app python seed.py
```

This is the fastest way to see the whole stack together, and it is
how the Compose file was designed — but it is not a production
setup (single host, passwords in the Compose file, no TLS).

## Pre-deploy checklist

- [ ] `SECRET_KEY` is a fresh random value (not the default).
- [ ] `DEV_MODE=0` and `REQUIRE_EMAIL_VERIFICATION=1`.
- [ ] `DATABASE_URL` points at Postgres, not SQLite.
- [ ] `NEXT_PUBLIC_API_URL` is the public backend URL; frontend rebuilt after any change.
- [ ] `alembic upgrade head` runs cleanly against the deployed database.
- [ ] `python test_api.py && pytest tests/ -q` green in CI (103 checks).
- [ ] Seed data created once (or first org registered in the UI).
- [ ] No `.env` file with real secrets committed to git.
