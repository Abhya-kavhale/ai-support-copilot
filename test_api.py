# test_api.py — end-to-end checks against a LIVE server.
# This is the verification script: it starts the app in-process
# (TestClient, no server needed) on a throwaway SQLite file and
# asserts every security rule Phase 1 promises.
#
# Run:  python test_api.py        (or: pytest test_api.py -v)

import os
import tempfile

# Point the app at a temp DB BEFORE importing it, so the real
# support.db is never touched by tests. The CI postgres job sets
# DATABASE_URL to real Postgres: respect it and use that database
# as-is (fresh per CI run) instead of a temp SQLite file.
if os.environ.get("DATABASE_URL", "").startswith("postgresql"):
    tmp = None
else:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp.name}"

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

passed = failed = 0


def check(name, condition, extra=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {extra}")


def login(email, password):
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, f"login failed for {email}: {r.text}"
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def register(email, password, org_name=None, org_id=None):
    body = {"email": email, "password": password}
    if org_name:
        body["org_name"] = org_name
    if org_id:
        body["org_id"] = org_id
    r = client.post("/auth/register", json=body)
    if r.status_code == 201:
        # Phase 5: login enforces email verification — verify the
        # account right after registering (dev token from the stub).
        v = client.post("/auth/request-verification", json={"email": email})
        assert v.status_code == 200 and v.json().get("dev_verify_token"), v.text
        v = client.post("/auth/verify-email",
                        json={"token": v.json()["dev_verify_token"]})
        assert v.status_code == 200, v.text
    return r


print("== register + login ==")
r = register("boss@globex.test", "secret123", org_name="Globex Corp")
check("register new org returns 201 + admin role",
      r.status_code == 201 and r.json()["role"] == "admin", r.text)
globex_org = r.json()["org_id"]

r = client.post("/auth/login",
                data={"username": "boss@globex.test", "password": "wrongpass"})
check("wrong password rejected (401)", r.status_code == 401, r.text)

r = client.post("/auth/login",
                data={"username": "nobody@globex.test", "password": "secret123"})
check("unknown email rejected (401)", r.status_code == 401, r.text)

r = client.get("/auth/me")
check("no token -> 401", r.status_code == 401, r.text)

admin_h = login("boss@globex.test", "secret123")
r = client.get("/auth/me", headers=admin_h)
check("GET /auth/me works", r.status_code == 200 and r.json()["email"] == "boss@globex.test", r.text)

print("== second org + users ==")
r = register("cust2@globex.test", "secret123", org_id=globex_org)
check("join existing org as customer", r.status_code == 201 and r.json()["role"] == "customer", r.text)
cust2_id = r.json()["id"]
cust2_h = login("cust2@globex.test", "secret123")

r = register("outsider@other.test", "secret123", org_name="Other Inc")
check("second org registers its own admin", r.status_code == 201, r.text)
other_h = login("outsider@other.test", "secret123")

r = register("boss@globex.test", "secret123", org_name="Dup Org")
check("duplicate email rejected (400)", r.status_code == 400, r.text)

r = register("x@y.test", "secret123")
check("register with neither org_name nor org_id -> 422", r.status_code == 422, r.text)

print("== tickets: create + role-scoped list ==")
r = client.post("/tickets", headers=cust2_h,
                json={"title": "Printer jam", "description": "3rd floor", "priority": "high"})
check("customer creates ticket (201)", r.status_code == 201, r.text)
t1 = r.json()["id"]

r = client.post("/tickets", headers=cust2_h,
                json={"title": "VPN down", "description": "", "priority": "urgent"})
t2 = r.json()["id"]

r = client.post("/tickets", headers=admin_h,
                json={"title": "Admin ticket", "description": "from admin"})
t3 = r.json()["id"]

r = client.get("/tickets", headers=cust2_h)
ids = [t["id"] for t in r.json()]
check("customer list shows ONLY own tickets",
      r.status_code == 200 and set(ids) == {t1, t2}, str(ids))

r = client.get("/tickets", headers=admin_h)
ids = [t["id"] for t in r.json()]
check("admin lists ALL org tickets",
      r.status_code == 200 and set(ids) == {t1, t2, t3}, str(ids))

r = client.get("/tickets?status=open", headers=admin_h)
check("?status= filter works",
      all(t["status"] == "open" for t in r.json()) and len(r.json()) == 3, r.text)
r = client.get("/tickets?priority=urgent", headers=admin_h)
check("?priority= filter works",
      len(r.json()) == 1 and r.json()[0]["id"] == t2, r.text)

print("== tickets: view / update permissions ==")
r = client.get(f"/tickets/{t3}", headers=cust2_h)
check("customer cannot view another's ticket (403)", r.status_code == 403, r.text)

r = client.get(f"/tickets/{t1}", headers=other_h)
check("other org cannot view ticket (403)", r.status_code == 403, r.text)

r = client.patch(f"/tickets/{t1}", headers=cust2_h, json={"status": "in_progress"})
check("customer cannot set in_progress (403)", r.status_code == 403, r.text)

r = client.patch(f"/tickets/{t1}", headers=cust2_h, json={"status": "closed"})
check("customer CAN close own ticket", r.status_code == 200 and r.json()["status"] == "closed", r.text)

r = client.patch(f"/tickets/{t2}", headers=admin_h,
                 json={"status": "in_progress", "assigned_to": cust2_id})
check("admin assigns + changes status",
      r.status_code == 200 and r.json()["status"] == "in_progress"
      and r.json()["assigned_to"] == cust2_id, r.text)

r = client.patch(f"/tickets/{t2}", headers=admin_h, json={"assigned_to": 99999})
check("assign to non-existent user -> 400", r.status_code == 400, r.text)

r = client.patch(f"/tickets/{t2}", headers=other_h, json={"status": "closed"})
check("other org cannot update ticket (403)", r.status_code == 403, r.text)

print("== admin user management ==")
r = client.get("/users", headers=cust2_h)
check("customer listing users -> 403", r.status_code == 403, r.text)

r = client.get("/users", headers=admin_h)
check("admin lists org users (2)",
      r.status_code == 200 and len(r.json()) == 2, r.text)

r = client.patch(f"/users/{cust2_id}/role", headers=admin_h, json={"role": "agent"})
check("admin promotes customer -> agent",
      r.status_code == 200 and r.json()["role"] == "agent", r.text)

r = client.patch(f"/users/{cust2_id}/role", headers=cust2_h, json={"role": "admin"})
check("non-admin role change -> 403", r.status_code == 403, r.text)

# cust2 is now an agent: verify the promotion actually changed
# what they can see (the role in the DB, not just the token).
r = client.get("/tickets", headers=cust2_h)
check("promoted agent now sees all org tickets",
      len(r.json()) == 3, str([t["id"] for t in r.json()]))

print("== validation ==")
r = client.post("/tickets", headers=admin_h, json={"description": "no title"})
check("missing title -> 422", r.status_code == 422, r.text)

r = client.post("/tickets", headers=admin_h,
                json={"title": "x", "priority": "critical"})
check("bad priority -> 422", r.status_code == 422, r.text)

r = client.patch(f"/tickets/{t2}", headers=admin_h, json={"status": "done"})
check("bad status -> 422", r.status_code == 422, r.text)

print(f"\n{passed} passed, {failed} failed")
if tmp is not None:
    os.unlink(tmp.name)
raise SystemExit(1 if failed else 0)
