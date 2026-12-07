# AI Support Copilot — Frontend (Phase 6)

Next.js (App Router) + TypeScript dashboard for the FastAPI backend
in `..`. Plain CSS, no UI framework — the backend is the star here.

## Pages

| Page | What it does | Who can use it |
|---|---|---|
| `/login` | Email + password, stores JWT access + refresh tokens | Everyone |
| `/dashboard` | Analytics cards: tickets, resolution time, AI-answered vs escalated, token usage | Admin / Agent |
| `/tickets` | List with status/priority filters, create, detail with comments, assign/status (optimistic locking, version 409) | All roles (customers see only their own) |
| `/copilot` | Ask a question, answer + citations + confidence, refusal + auto-created ticket, history | All roles |
| `/documents` | Upload TXT/PDF/DOCX (202 + job polling), list/search/delete, paste-a-doc, reindex | Upload: Admin / Agent |
| `/agent` | Agent chat with tool-call trace, pending approvals queue (Approve/Reject), refunds issued | All roles (decide: Agent / Admin) |
| `/admin` | Users + role change, background jobs, organisations (Super Admin) | Admin / Super Admin |

## How to run

```bash
# 1. Start the backend first (from the project root):
cd ..
python seed.py
uvicorn app.main:app --reload   # http://127.0.0.1:8000

# 2. In a second terminal, start the frontend:
cd frontend
npm install
npm run dev                     # http://localhost:3000
```

Set `NEXT_PUBLIC_API_URL` in `.env.local` if the backend is not on
`http://127.0.0.1:8000` (see `.env.example`). Production build:
`npm run build && npm run start`.

Demo logins: admin@acme.test / admin123, agent@acme.test / agent123,
customer@acme.test / customer123, super@platform.test / super123.

## How auth works

`lib/api.ts` is the only file that talks to the backend. It stores the
access token (60 min) and refresh token (7 days, one-use, rotating)
in localStorage, sends `Authorization: Bearer <token>` on every call,
and on a 401 it refreshes once and retries. If the refresh fails
(reuse / revoked), the session is cleared and the user is sent to
`/login`. A 403 is shown as a friendly message, a 429 shows the
`Retry-After` wait.

**The UI never trusts itself for authorisation.** Hiding a button is
a convenience only. Every backend route re-checks the role and the
organisation, and answers 403 when the role may not do it — the
dashboard shows that error instead of pretending the action worked.
