"use client";
import { use, useEffect, useState } from "react";
import { ApiError, addComment, draftReply, getTicket, listComments, updateTicket, type Comment, type Ticket } from "../../../lib/api";
import { useAuth, useRequireAuth } from "../../../lib/auth";

export default function TicketDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { user } = useRequireAuth();
  const [ticket, setTicket] = useState<Ticket | null>(null);
  const [comments, setComments] = useState<Comment[]>([]);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);

  const canManage = user?.role === "admin" || user?.role === "agent";
  const isOwner = user && ticket && ticket.created_by === user.id;

  function load() {
    getTicket(Number(id)).then(setTicket).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load ticket"));
    listComments(Number(id)).then(setComments).catch(() => {});
  }
  useEffect(load, [id]); // eslint-disable-line react-hooks/exhaustive-deps

  async function patch(data: Partial<Ticket>) {
    if (!ticket) return;
    setBusy(true); setError("");
    try {
      // Optimistic locking (Phase 5): send the version we read; a
      // stale version gets 409 instead of overwriting someone else.
      const updated = await updateTicket(ticket.id, { ...data, version: ticket.version });
      setTicket(updated);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Update failed");
    } finally { setBusy(false); }
  }
  async function draft() {
    if (!ticket) return;
    try {
      const d = await draftReply(ticket.id);
      setNote(`Draft reply saved as a comment: ${d.draft}`);
      load();
    } catch (err) { setError(err instanceof ApiError ? err.message : "Draft failed"); }
  }
  async function sendComment(e: React.FormEvent) {
    e.preventDefault();
    if (!ticket) return;
    try { await addComment(ticket.id, comment); setComment(""); load(); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Could not add comment"); }
  }
  if (!user) return <p>Loading…</p>;
  if (!ticket) return <div>{error && <p className="error">{error}</p>}<p>Loading ticket…</p></div>;
  return (
    <div>
      <h1>#{ticket.id} — {ticket.title}</h1>
      {error && <p className="error">{error}</p>}
      {note && <p className="notice">{note}</p>}
      <div className="card">
        <p>{ticket.description || "No description."}</p>
        <p><span className={`pill ${ticket.status}`}>{ticket.status}</span> · {ticket.priority} · {ticket.category}</p>
        {ticket.department && <p className="muted">Department: {ticket.department} · Sentiment: {ticket.sentiment ?? "—"}</p>}
        {ticket.suggested_action && <p className="muted">Suggested action: {ticket.suggested_action}</p>}
        <p className="muted">Version {ticket.version} · created {ticket.created_at ?? "—"}</p>
        <div className="row">
          {canManage && (
            <>
              <select value={ticket.status} disabled={busy} onChange={(e) => void patch({ status: e.target.value as Ticket["status"] })} style={{ width: 170 }}>
                <option value="open">open</option><option value="in_progress">in_progress</option>
                <option value="resolved">resolved</option><option value="closed">closed</option>
              </select>
              <select value={ticket.priority} disabled={busy} onChange={(e) => void patch({ priority: e.target.value as Ticket["priority"] })} style={{ width: 130 }}>
                <option value="low">low</option><option value="medium">medium</option>
                <option value="high">high</option><option value="urgent">urgent</option>
              </select>
              <button onClick={draft}>Draft AI reply</button>
            </>
          )}
          {user.role === "customer" && isOwner && ticket.status !== "closed" && (
            <button disabled={busy} onClick={() => void patch({ status: "closed" })}>Close my ticket</button>
          )}
          {!canManage && user.role === "customer" && <span className="muted">Only agents and admins can change status or assign tickets.</span>}
        </div>
      </div>
      <div className="card">
        <h2>Comments</h2>
        {comments.map((c) => (
          <p key={c.id}><b>user {c.author_id}</b>{c.is_draft ? " (draft)" : ""}: {c.content}</p>
        ))}
        {comments.length === 0 && <p className="muted">No comments yet.</p>}
        <form onSubmit={sendComment}>
          <textarea value={comment} onChange={(e) => setComment(e.target.value)} placeholder="Add a comment…" rows={2} required />
          <button className="primary">Add comment</button>
        </form>
      </div>
    </div>
  );
}
