"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, askCopilot, copilotHistory, type AskResult, type AuditLog } from "../../lib/api";
import { useRequireAuth } from "../../lib/auth";

export default function CopilotPage() {
  const { user } = useRequireAuth();
  const [question, setQuestion] = useState("What is your refund policy?");
  const [result, setResult] = useState<AskResult | null>(null);
  const [history, setHistory] = useState<AuditLog[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  function loadHistory() { copilotHistory().then(setHistory).catch(() => {}); }
  useEffect(loadHistory, []);

  async function ask(e: React.FormEvent) {
    e.preventDefault();
    setError(""); setBusy(true);
    try {
      const r = await askCopilot(question, conversationId);
      setResult(r);
      if (r.conversation_id) setConversationId(r.conversation_id);
      loadHistory();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Ask failed");
    } finally { setBusy(false); }
  }
  if (!user) return <p>Loading…</p>;
  return (
    <div>
      <h1>Copilot</h1>
      <p className="muted">Answers only from your organisation&apos;s own documents, with citations. If it is not confident, it refuses and creates a ticket for a human instead.</p>
      {error && <p className="error">{error}</p>}
      <div className="card">
        <form onSubmit={ask}>
          <input value={question} onChange={(e) => setQuestion(e.target.value)} placeholder="Ask about refunds, pricing, shipping…" required />
          <button className="primary" disabled={busy}>{busy ? "Asking…" : "Ask"}</button>
        </form>
        {result && (
          <div>
            <p><b>Confidence:</b> {(result.confidence * 100).toFixed(0)}%</p>
            <p>{result.answer}</p>
            {result.ticket_created && (
              <p className="notice">No confident answer in the docs — a ticket was created for a human agent{result.ticket_id ? (<> (<Link href={`/tickets/${result.ticket_id}`}>#{result.ticket_id}</Link>)</>) : ""}.</p>
            )}
            {result.citations.map((c) => (
              <div key={`${c.doc_id}-${c.chunk_index}`} className="cite">
                <b>{c.document_title}</b> · {c.page_ref} · score {c.score.toFixed(2)}<br />{c.excerpt}
              </div>
            ))}
            {result.citations.length === 0 && !result.ticket_created && <p className="muted">No citations — the answer came from no document.</p>}
          </div>
        )}
      </div>
      <div className="card">
        <h2>Conversation history</h2>
        {history.slice(0, 10).map((h) => (
          <p key={h.id}><b>Q:</b> {h.question}<br /><span className="muted">confidence {(h.confidence * 100).toFixed(0)}%{h.ticket_id ? ` · escalated to ticket #${h.ticket_id}` : ""}</span></p>
        ))}
        {history.length === 0 && <p className="muted">No questions yet.</p>}
      </div>
    </div>
  );
}
