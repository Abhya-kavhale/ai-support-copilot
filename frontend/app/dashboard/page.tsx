"use client";
import { useEffect, useState } from "react";
import { ApiError, analyticsSummary, tokenUsage, type AnalyticsSummary, type TokenUsage } from "../../lib/api";
import { useAuth, useRequireAuth } from "../../lib/auth";

export default function DashboardPage() {
  const { user } = useRequireAuth();
  const [data, setData] = useState<AnalyticsSummary | null>(null);
  const [usage, setUsage] = useState<TokenUsage | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!user) return;
    analyticsSummary().then(setData).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load analytics"));
    if (user.role === "admin") tokenUsage().then(setUsage).catch(() => {});
  }, [user]);

  if (!user) return <p>Loading…</p>;
  // Customers never see org-wide numbers — the backend returns 403
  // for them on /analytics/summary, and the UI says so plainly.
  return (
    <div>
      <h1>Dashboard</h1>
      <p className="muted">Organisation {user.org_id} · {user.role}</p>
      {error && <p className="error">{error}</p>}
      {data && (
        <>
          <div className="grid">
            <div className="card stat"><b>{data.total_tickets}</b><span>Total tickets</span></div>
            <div className="card stat"><b>{data.by_status.open ?? 0}</b><span>Open</span></div>
            <div className="card stat"><b>{(data.by_status.resolved ?? 0) + (data.by_status.closed ?? 0)}</b><span>Resolved / closed</span></div>
            <div className="card stat"><b>{data.avg_resolution_hours ?? "—"}</b><span>Avg resolution (hours)</span></div>
            <div className="card stat"><b>{data.ai_answered}</b><span>AI-answered queries</span></div>
            <div className="card stat"><b>{data.ai_escalated}</b><span>Escalated to humans</span></div>
            <div className="card stat"><b>{data.agent_turns}</b><span>Agent turns</span></div>
            <div className="card stat"><b>{data.approvals_pending}</b><span>Approvals pending</span></div>
          </div>
          <div className="card">
            <h2>Tickets by status</h2>
            <p>{Object.entries(data.by_status).map(([k, v]) => `${k}: ${v}`).join(" · ") || "None yet"}</p>
            <h2>Tickets by category</h2>
            <p>{Object.entries(data.by_category).map(([k, v]) => `${k}: ${v}`).join(" · ") || "None yet"}</p>
          </div>
        </>
      )}
      {usage && (
        <div className="card">
          <h2>Token usage (admin only)</h2>
          <p>Total tokens: {usage.total_tokens} · estimated cost: ${usage.estimated_cost_usd.toFixed(4)}</p>
          <p className="muted">Priced at $0.002 / 1k tokens — the local model is free, priced as if hosted.</p>
        </div>
      )}
    </div>
  );
}
