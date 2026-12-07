"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, createTicket, listTickets, type Ticket } from "../../lib/api";
import { useRequireAuth } from "../../lib/auth";

export default function TicketsPage() {
  const { user } = useRequireAuth();
  const [tickets, setTickets] = useState<Ticket[]>([]);
  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [error, setError] = useState("");
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [newPriority, setNewPriority] = useState("medium");

  function load() {
    listTickets({ status: status || undefined, priority: priority || undefined })
      .then(setTickets)
      .catch((e) => setError(e instanceof ApiError ? e.message : "Could not load tickets"));
  }
  useEffect(load, [status, priority]); // eslint-disable-line react-hooks/exhaustive-deps

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    try {
      await createTicket({ title, description, priority: newPriority });
      setTitle(""); setDescription("");
      load();
    } catch (err) { setError(err instanceof ApiError ? err.message : "Could not create ticket"); }
  }
  if (!user) return <p>Loading…</p>;
  return (
    <div>
      <h1>Tickets</h1>
      {error && <p className="error">{error}</p>}
      <div className="row">
        <select value={status} onChange={(e) => setStatus(e.target.value)} style={{ width: 160 }}>
          <option value="">All statuses</option>
          <option value="open">Open</option><option value="in_progress">In progress</option>
          <option value="resolved">Resolved</option><option value="closed">Closed</option>
        </select>
        <select value={priority} onChange={(e) => setPriority(e.target.value)} style={{ width: 160 }}>
          <option value="">All priorities</option>
          <option value="low">Low</option><option value="medium">Medium</option>
          <option value="high">High</option><option value="urgent">Urgent</option>
        </select>
      </div>
      <div className="card">
        <table>
          <thead><tr><th>#</th><th>Title</th><th>Status</th><th>Priority</th><th>Category</th></tr></thead>
          <tbody>
            {tickets.map((t) => (
              <tr key={t.id}>
                <td>{t.id}</td>
                <td><Link href={`/tickets/${t.id}`}>{t.title}</Link></td>
                <td><span className={`pill ${t.status}`}>{t.status}</span></td>
                <td>{t.priority}</td><td>{t.category}</td>
              </tr>
            ))}
            {tickets.length === 0 && <tr><td colSpan={5}>No tickets yet.</td></tr>}
          </tbody>
        </table>
      </div>
      <div className="card">
        <h2>New ticket</h2>
        <form onSubmit={submit}>
          <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title — what's wrong?" required />
          <textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Describe the problem…" rows={3} />
          <select value={newPriority} onChange={(e) => setNewPriority(e.target.value)}>
            <option value="low">low</option><option value="medium">medium</option>
            <option value="high">high</option><option value="urgent">urgent</option>
          </select>
          <button className="primary">Create ticket</button>
        </form>
        <p className="muted">Tickets are auto-classified on creation (category, priority, sentiment, department).</p>
      </div>
    </div>
  );
}
