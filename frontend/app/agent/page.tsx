"use client";
import { useEffect, useState } from "react";
import { ApiError, agentChat, decideApproval, listApprovals, listRefunds, type AgentChatResult, type PendingAction, type Refund } from "../../lib/api";
import { useRequireAuth } from "../../lib/auth";

export default function AgentPage() {
  const { user } = useRequireAuth();
  const [message, setMessage] = useState("What is the status of my order #4821?");
  const [result, setResult] = useState<AgentChatResult | null>(null);
  const [approvals, setApprovals] = useState<PendingAction[]>([]);
  const [refunds, setRefunds] = useState<Refund[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const canDecide = user?.role === "admin" || user?.role === "agent";

  function loadQueues() {
    listApprovals().then(setApprovals).catch(() => {});
    listRefunds().then(setRefunds).catch(() => {});
  }
  useEffect(loadQueues, []);

  async function chat(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setBusy(true);
    try {
      const r = await agentChat(message);
      setResult(r);
      loadQueues();
    } catch (err) { setError(err instanceof ApiError ? err.message : "Agent failed"); }
    finally { setBusy(false); }
  }
  async function decide(id: number, approve: boolean) {
    try { await decideApproval(id, approve); loadQueues(); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Decision failed"); }
  }
  if (!user) return <p>Loading…</p>;
  return (
    <div>
      <h1>Agent</h1>
      <p className="muted">Talk in plain words. Read-only tools run straight away; anything consequential (refunds) waits for a human to approve.</p>
      {error && <p className="error">{error}</p>}
      <div className="card">
        <form onSubmit={chat}>
          <input value={message} onChange={(e) => setMessage(e.target.value)} placeholder="e.g. Please refund $49 for my order #4821" required />
          <button className="primary" disabled={busy}>{busy ? "Thinking…" : "Send"}</button>
        </form>
        {result && (
          <div>
            <p>{result.answer}</p>
            {result.status === "approval_pending" && <p className="notice">Waiting for human approval — no money has moved yet. Approval ids: {result.pending_action_ids.join(", ")}</p>}
            {result.tool_calls.length > 0 && (
              <div>
                <h3>Tool calls</h3>
                {result.tool_calls.map((t, i) => (
                  <p key={i} className="muted">{t.tool} — {t.status}: {t.result_summary}</p>
                ))}
              </div>
            )}
            {result.citations.map((c) => (
              <div key={`${c.doc_id}-${c.chunk_index}`} className="cite"><b>{c.document_title}</b> · {c.page_ref}<br />{c.excerpt}</div>
            ))}
            <p className="muted">Model: {result.model} · {result.latency_ms} ms{result.fallback ? " · local-planner fallback" : ""}</p>
          </div>
        )}
      </div>
      <div className="card">
        <h2>Pending approvals</h2>
        {approvals.filter((a) => a.status === "pending").map((a) => (
          <div key={a.id} className="row">
            <span>#{a.id} · {a.tool_name} · {a.reason} · {JSON.stringify(a.arguments)}</span>
            {canDecide
              ? (<><button onClick={() => void decide(a.id, true)}>Approve</button><button className="danger" onClick={() => void decide(a.id, false)}>Reject</button></>)
              : <span className="muted">Only agents and admins can decide.</span>}
          </div>
        ))}
        {approvals.filter((a) => a.status === "pending").length === 0 && <p className="muted">Nothing waiting for approval.</p>}
        <h3>Decided</h3>
        {approvals.filter((a) => a.status !== "pending").slice(0, 5).map((a) => (
          <p key={a.id} className="muted">#{a.id} · {a.tool_name} · {a.status}</p>
        ))}
      </div>
      <div className="card">
        <h2>Refunds issued</h2>
        {refunds.map((r) => (<p key={r.id}>Order {r.order_number} — ${r.amount} · {r.status}</p>))}
        {refunds.length === 0 && <p className="muted">No refunds issued yet.</p>}
      </div>
    </div>
  );
}
