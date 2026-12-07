# AI Support Copilot — app image (Phase 5).
# Build:  docker compose build app
# Run:    docker compose up   (db + redis + app)
# The container runs Alembic migrations first, then uvicorn —
# the database schema is never left behind the code.
FROM python:3.12-slim

WORKDIR /app

# psycopg2-binary needs libpq at runtime; curl is for the
# healthcheck. Keep the layer small: no build tools.
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpq5 curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

# Migrate, then serve. `alembic upgrade head` is idempotent —
# on a fresh Postgres it creates the whole schema (including
# the pgvector extension); on an existing one it applies only
# what is new.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
