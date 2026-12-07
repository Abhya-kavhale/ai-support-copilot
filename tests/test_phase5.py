"""Phase 5 pytest suite. Run:  pytest tests/test_phase5.py -q
Covers every Phase 5 item (SPEC.md): Argon2 hashing + legacy
bcrypt migration, Super Admin + the platform boundary,
refresh-token rotation + reuse detection, retry/backoff around
the LLM seam, optimistic locking on tickets (409), email
verification enforcement, Alembic migrations, and the CI
workflow definition. Runs alongside test_api.py (29),
tests/test_app.py (30) and tests/test_phase4.py (20).
"""
import json
import os
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

TEST_DB = "/tmp/test_copilot.db"
# Same rule as the other suites: respect a Postgres DATABASE_URL
# from the CI postgres job; default to the SHARED local SQLite
# file. Sharing matters: background tasks (doc ingestion, the
# worker) use the app's own SessionLocal, while TestClient calls
# use the get_db override — both must point at the same database,
# or uploads land in one DB and the job looks in the other.
# test_app.py (imported first) owns the clean slate: it deletes
# the file / drops the Postgres schema before recreating it.
TEST_URL = os.environ.get("DATABASE_URL", "")
IS_POSTGRES = TEST_URL.startswith("postgresql")
if not IS_POSTGRES:
    os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"
    TEST_URL = os.environ["DATABASE_URL"]

from app.database import Base, get_db  # noqa: E402
from app.llm import OpenAIClient, TransientLLMError  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Organisation, User  # noqa: E402
from app.retry import retry_with_backoff  # noqa: E402
from app.security import hash_password  # noqa: E402

if IS_POSTGRES:
    engine = create_engine(TEST_URL)
else:
    engine = create_engine(TEST_URL, connect_args={"check_same_thread": False})
TestingSession = sessionmaker(bind=engine)
Base.metadata.create_all(bind=engine)


def _override_db():
    db = TestingSession()
    try:
        yield db
    finally:
        db.close()


app.dependency_overrides[get_db] = _override_db
client = TestClient(app)
ROOT = Path(__file__).parent.parent


def _verify(email):
    r = client.post("/auth/request-verification", json={"email": email})
    assert r.status_code == 200 and r.json().get("dev_verify_token"), r.text
    r = client.post("/auth/verify-email", json={"token": r.json()["dev_verify_token"]})
    assert r.status_code == 200, r.text


def _register(email, password="pass1234", org_name=None, org_id=None):
    body = {"email": email, "password": password}
    if org_name:
        body["org_name"] = org_name
    if org_id:
        body["org_id"] = org_id
    r = client.post("/auth/register", json=body)
    assert r.status_code == 201, r.text
    out = r.json()
    _verify(email)
    return out


def _register_unverified(email, password="pass1234", org_name=None):
    """Register without verifying — for the enforcement tests."""
    body = {"email": email, "password": password}
    if org_name:
        body["org_name"] = org_name
    r = client.post("/auth/register", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _login(email, password="pass1234"):
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return r.json()


def _h(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="module")
def org5():
    admin = _register("p5admin@test.com", org_name="Phase5 Org")
    admin_tok = _login("p5admin@test.com")
    _register("p5agent@test.com", org_id=admin["org_id"])
    client.patch(f"/users/{_login('p5agent@test.com')['user_id']}/role",
                 json={"role": "agent"}, headers=_h(admin_tok["access_token"]))
    agent_tok = _login("p5agent@test.com")
    _register("p5cust@test.com", org_id=admin["org_id"])
    cust_tok = _login("p5cust@test.com")
    # Super Admin, created directly: registration can never
    # make one (by design — only a Super Admin grants the role).
    db = TestingSession()
    plat = Organisation(name="Platform")
    db.add(plat)
    db.flush()
    db.add(User(org_id=plat.id, email="p5super@test.com",
                hashed_password=hash_password("pass1234"),
                role="super_admin", email_verified=True))
    db.commit()
    db.close()
    super_tok = _login("p5super@test.com")
    return {"admin": admin_tok, "agent": agent_tok, "customer": cust_tok,
            "super": super_tok, "org_id": admin["org_id"]}


# ---------- 1. Argon2 + legacy bcrypt migration ----------

def test_new_passwords_hash_with_argon2(org5):
    db = TestingSession()
    user = db.query(User).filter(User.email == "p5admin@test.com").first()
    assert user.hashed_password.startswith("$argon2id$")
    db.close()


def test_legacy_bcrypt_hash_still_logs_in_and_upgrades(org5):
    # A user from before Phase 5, whose hash is still bcrypt.
    from passlib.context import CryptContext
    legacy = CryptContext(schemes=["bcrypt"]).hash("legacy123")
    assert legacy.startswith("$2b$")
    db = TestingSession()
    db.add(User(org_id=org5["org_id"], email="p5legacy@test.com",
                hashed_password=legacy, role="customer",
                email_verified=True))
    db.commit()
    db.close()
    # Old password still works...
    tok = _login("p5legacy@test.com", "legacy123")
    assert tok["access_token"]
    # ...and the hash is now Argon2 (transparent migration).
    db = TestingSession()
    user = db.query(User).filter(User.email == "p5legacy@test.com").first()
    assert user.hashed_password.startswith("$argon2id$")
    db.close()
    # And the upgraded hash keeps working on the next login.
    assert _login("p5legacy@test.com", "legacy123")["access_token"]


# ---------- 2. Email verification enforcement ----------

def test_unverified_user_cannot_log_in_until_verified():
    _register_unverified("p5unverified@test.com", org_name="Phase5 Unverified Org")
    r = client.post("/auth/login",
                    data={"username": "p5unverified@test.com", "password": "pass1234"})
    assert r.status_code == 403, r.text
    assert "not verified" in r.json()["detail"]
    _verify("p5unverified@test.com")
    assert _login("p5unverified@test.com")["access_token"]


def test_verification_flag_can_be_turned_off(monkeypatch):
    import app.routers.auth as auth_router
    monkeypatch.setattr(auth_router, "REQUIRE_EMAIL_VERIFICATION", False)
    _register_unverified("p5flagoff@test.com", org_name="Phase5 Flag Org")
    assert _login("p5flagoff@test.com")["access_token"]


# ---------- 3. Refresh-token rotation + reuse detection ----------

def test_refresh_rotates_and_old_token_dies(org5):
    tok = _login("p5cust@test.com")
    old_refresh = tok["refresh_token"]
    r = client.post("/auth/refresh", json={"refresh_token": old_refresh})
    assert r.status_code == 200, r.text
    new_refresh = r.json()["refresh_token"]
    assert new_refresh and new_refresh != old_refresh
    # The old token is consumed: using it again is reuse, not a
    # refresh — 401, and the NEW token is burned too.
    r = client.post("/auth/refresh", json={"refresh_token": old_refresh})
    assert r.status_code == 401, r.text
    assert "reuse" in r.json()["detail"]
    r = client.post("/auth/refresh", json={"refresh_token": new_refresh})
    assert r.status_code == 401
    # The user can still log in fresh afterwards.
    assert _login("p5cust@test.com")["access_token"]


def test_logout_revoked_token_is_invalid_not_reuse(org5):
    tok = _login("p5agent@test.com")
    assert client.post("/auth/logout",
                       json={"refresh_token": tok["refresh_token"]}).status_code == 200
    r = client.post("/auth/refresh", json={"refresh_token": tok["refresh_token"]})
    assert r.status_code == 401
    assert "reuse" not in r.json()["detail"]


def test_password_reset_revokes_all_sessions(org5):
    # Dedicated user: resetting the shared customer's password
    # here would break later tests that log in as them.
    _register("p5reset@test.com", org_id=org5["org_id"])
    tok = _login("p5reset@test.com")
    refresh = tok["refresh_token"]
    r = client.post("/auth/forgot-password", json={"email": "p5reset@test.com"})
    token = r.json()["dev_reset_token"]
    r = client.post("/auth/reset-password",
                    json={"token": token, "new_password": "brandnew123"})
    assert r.status_code == 200, r.text
    # The pre-reset refresh token no longer works.
    assert client.post("/auth/refresh",
                       json={"refresh_token": refresh}).status_code == 401
    # New password works, old one does not.
    assert _login("p5reset@test.com", "brandnew123")["access_token"]
    r = client.post("/auth/login",
                    data={"username": "p5reset@test.com", "password": "pass1234"})
    assert r.status_code == 401


# ---------- 4. Super Admin + the platform boundary ----------

def test_super_admin_lists_and_creates_orgs(org5):
    r = client.get("/platform/orgs", headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 200, r.text
    names = [o["name"] for o in r.json()]
    assert "Phase5 Org" in names and "Platform" in names
    r = client.post("/platform/orgs", json={"name": "Beta Corp"},
                    headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 201 and r.json()["name"] == "Beta Corp", r.text
    r = client.post("/platform/orgs", json={"name": "Beta Corp"},
                    headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 400  # duplicate org name


def test_company_admin_cannot_touch_platform(org5):
    for method, url, body in [
        ("GET", "/platform/orgs", None),
        ("POST", "/platform/orgs", {"name": "Sneaky Corp"}),
        ("GET", "/platform/users", None),
    ]:
        r = client.request(method, url, json=body,
                           headers=_h(org5["admin"]["access_token"]))
        assert r.status_code == 403, (method, url, r.text)
    r = client.get("/platform/orgs", headers=_h(org5["agent"]["access_token"]))
    assert r.status_code == 403
    r = client.get("/platform/orgs", headers=_h(org5["customer"]["access_token"]))
    assert r.status_code == 403


def test_company_admin_cannot_grant_super_admin(org5):
    cust_id = _login("p5cust@test.com")["user_id"]
    r = client.patch(f"/users/{cust_id}/role", json={"role": "super_admin"},
                     headers=_h(org5["admin"]["access_token"]))
    assert r.status_code == 403, r.text
    # ...but a Super Admin can, via the platform route.
    r = client.patch(f"/platform/users/{cust_id}/role",
                     json={"role": "super_admin"},
                     headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 200 and r.json()["role"] == "super_admin", r.text
    # The newly promoted user can now list orgs.
    tok = _login("p5cust@test.com")
    r = client.get("/platform/orgs", headers=_h(tok["access_token"]))
    assert r.status_code == 200
    # Demote them back so later tests see a plain customer.
    r = client.patch(f"/platform/users/{cust_id}/role", json={"role": "customer"},
                     headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 200


def test_super_admin_lists_all_users_and_org_users(org5):
    r = client.get("/platform/users", headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 200, r.text
    emails = [u["email"] for u in r.json()]
    assert "p5admin@test.com" in emails and "p5super@test.com" in emails
    r = client.get(f"/platform/orgs/{org5['org_id']}/users",
                   headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 200
    assert {u["email"] for u in r.json()} >= {
        "p5admin@test.com", "p5agent@test.com", "p5cust@test.com"}
    r = client.get("/platform/orgs/99999/users",
                   headers=_h(org5["super"]["access_token"]))
    assert r.status_code == 404


# ---------- 5. Optimistic locking on tickets ----------

def test_ticket_version_conflict_returns_409(org5):
    r = client.post("/tickets", json={"title": "Versioned ticket",
                                      "description": "two agents, one ticket"},
                    headers=_h(org5["admin"]["access_token"]))
    assert r.status_code == 201, r.text
    ticket = r.json()
    assert ticket["version"] == 1
    tid = ticket["id"]
    # Agent A resolves it with the version they read: OK.
    r = client.patch(f"/tickets/{tid}",
                     json={"status": "resolved", "version": 1},
                     headers=_h(org5["agent"]["access_token"]))
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 2
    # Agent B, still holding version 1, tries to resolve it too:
    # 409 — their view is stale, nothing is overwritten.
    r = client.patch(f"/tickets/{tid}",
                     json={"status": "in_progress", "version": 1},
                     headers=_h(org5["agent"]["access_token"]))
    assert r.status_code == 409, r.text
    assert "version 2" in r.json()["detail"]
    # ...and the ticket is still resolved.
    r = client.get(f"/tickets/{tid}", headers=_h(org5["admin"]["access_token"]))
    assert r.json()["status"] == "resolved"
    # Omitting version keeps the old unconditional behaviour.
    r = client.patch(f"/tickets/{tid}", json={"status": "closed"},
                     headers=_h(org5["admin"]["access_token"]))
    assert r.status_code == 200 and r.json()["version"] == 3


def test_customer_close_with_version_still_works(org5):
    """Regression: the `version` field is a concurrency field,
    not a change — a customer closing their own ticket WITH a
    version must not trip the strict "only status=closed" rule."""
    r = client.post("/tickets", json={"title": "My ticket",
                                      "description": "please close"},
                    headers=_h(org5["customer"]["access_token"]))
    tid, version = r.json()["id"], r.json()["version"]
    r = client.patch(f"/tickets/{tid}",
                     json={"status": "closed", "version": version},
                     headers=_h(org5["customer"]["access_token"]))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "closed"
    assert r.json()["version"] == version + 1


# ---------- 6. Retry / backoff ----------

def test_retry_backoff_retries_then_succeeds():
    attempts = []
    delays = []

    def flaky():
        attempts.append(1)
        if len(attempts) < 3:
            raise TransientLLMError("blip")
        return "ok"

    out = retry_with_backoff(flaky, max_attempts=3, base_delay=0.1,
                             retryable=lambda e: isinstance(e, TransientLLMError),
                             sleep_fn=delays.append)
    assert out == "ok" and len(attempts) == 3
    assert len(delays) == 2 and delays[1] > delays[0]  # exponential


def test_retry_backoff_gives_up_after_max_attempts():
    attempts = []

    def always_fails():
        attempts.append(1)
        raise TransientLLMError("down")

    with pytest.raises(TransientLLMError):
        retry_with_backoff(always_fails, max_attempts=3, base_delay=0.01,
                           sleep_fn=lambda s: None)
    assert len(attempts) == 3


def test_retry_backoff_does_not_retry_permanent_errors():
    attempts = []

    def bad_request():
        attempts.append(1)
        raise ValueError("bad key")

    with pytest.raises(ValueError):
        retry_with_backoff(bad_request, max_attempts=3, base_delay=0.01,
                           retryable=lambda e: isinstance(e, TransientLLMError),
                           sleep_fn=lambda s: None)
    assert len(attempts) == 1


class _FakeResp:
    """Minimal urlopen response: context manager + .read()."""
    def __init__(self, payload):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self._payload).encode()


def _llm_success_payload():
    return {"choices": [{"message": {"content": "hello from llm"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 7}}


def test_llm_retries_transient_failure_then_succeeds(monkeypatch):
    import app.llm as llm_mod
    monkeypatch.setattr(llm_mod, "_sleep", lambda s: None)
    calls = {"n": 0}

    def flaky(req, timeout=30):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.URLError("connection reset")
        return _FakeResp(_llm_success_payload())

    monkeypatch.setattr(urllib.request, "urlopen", flaky)
    c = OpenAIClient()
    c.api_key = "test-key"
    text, usage = c.generate_with_usage(
        "q", [{"doc_title": "D", "page_ref": "p.1", "excerpt": "x"}])
    assert text == "hello from llm" and usage["prompt_tokens"] == 5
    assert calls["n"] == 3


def test_llm_persistent_failure_falls_back_to_local(monkeypatch):
    import app.llm as llm_mod
    monkeypatch.setattr(llm_mod, "_sleep", lambda s: None)
    calls = {"n": 0}

    def always_down(req, timeout=30):
        calls["n"] += 1
        raise urllib.error.URLError("provider down")

    monkeypatch.setattr(urllib.request, "urlopen", always_down)
    c = OpenAIClient()
    c.api_key = "test-key"
    text, _ = c.generate_with_usage(
        "What is the refund policy?",
        [{"doc_title": "Refund Policy", "page_ref": "p.1",
          "excerpt": "Full refund within 30 days."}])
    assert calls["n"] == 3  # retried to the cap, then gave up
    assert "Full refund within 30 days" in text  # local fallback


def test_llm_401_is_not_retried(monkeypatch):
    import app.llm as llm_mod
    monkeypatch.setattr(llm_mod, "_sleep", lambda s: None)
    calls = {"n": 0}

    def bad_key(req, timeout=30):
        calls["n"] += 1
        raise urllib.error.HTTPError(req.full_url, 401, "bad key", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", bad_key)
    c = OpenAIClient()
    c.api_key = "bad-key"
    text, _ = c.generate_with_usage(
        "q", [{"doc_title": "D", "page_ref": "p.1", "excerpt": "x"}])
    assert calls["n"] == 1  # permanent: no retry
    assert "x" in text  # local fallback still answers


# ---------- 7. Alembic migration + CI workflow ----------

def test_alembic_upgrade_head_on_fresh_sqlite():
    tmp_db = "/tmp/test_p5_alembic.db"
    if os.path.exists(tmp_db):
        os.remove(tmp_db)
    env = dict(os.environ, DATABASE_URL=f"sqlite:///{tmp_db}")
    r = subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    con = sqlite3.connect(tmp_db)
    tables = {row[0] for row in
              con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"organisations", "users", "tickets", "refresh_tokens",
            "document_chunks", "alembic_version"} <= tables
    cols = [row[1] for row in con.execute("PRAGMA table_info(tickets)")]
    assert "version" in cols
    assert "rotated" in [row[1] for row in
                         con.execute("PRAGMA table_info(refresh_tokens)")]
    assert "embedding_json" in [row[1] for row in
                                con.execute("PRAGMA table_info(document_chunks)")]
    con.close()
    # One linear head, no branches.
    r = subprocess.run([sys.executable, "-m", "alembic", "heads"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert r.returncode == 0 and len(r.stdout.strip().splitlines()) == 1


def test_migration_enables_pgvector_on_postgres():
    mig = next((ROOT / "alembic" / "versions").glob("*.py"))
    text = mig.read_text()
    assert "CREATE EXTENSION IF NOT EXISTS vector" in text
    assert 'dialect.name == "postgresql"' in text


def test_ci_workflow_is_valid_and_covers_postgres():
    import yaml
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert set(wf["jobs"]) >= {"test-sqlite", "test-postgres"}
    pg = wf["jobs"]["test-postgres"]
    assert pg["services"]["postgres"]["image"] == "pgvector/pgvector:pg16"
    steps = " ".join(str(s.get("run", "")) for s in pg["steps"])
    assert "alembic upgrade head" in steps
    assert "pytest" in steps and "test_api.py" in steps
    assert "DATABASE_URL" in pg["env"]
    assert "postgresql+psycopg2" in pg["env"]["DATABASE_URL"]


# ---------- 8. Version + pages still work ----------

def test_health_reports_phase5_version():
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["version"] == "0.5.0"


def test_html_home_and_docs_still_work():
    r = client.get("/")
    assert r.status_code == 200 and "AI Support Copilot" in r.text
    assert "super@platform.test" in r.text
    r = client.get("/docs")
    assert r.status_code == 200
