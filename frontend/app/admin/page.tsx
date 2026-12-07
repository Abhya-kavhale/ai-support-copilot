"use client";
import { useEffect, useState } from "react";
import { ApiError, changeRole, createOrg, listJobs, listOrgs, listUsers, type Job, type Org, type User } from "../../lib/api";
import { useAuth, useRequireAuth } from "../../lib/auth";

export default function AdminPage() {
  const { user } = useRequireAuth();
  const [users, setUsers] = useState<User[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [orgs, setOrgs] = useState<Org[]>([]);
  const [error, setError] = useState("");
  const [orgName, setOrgName] = useState("");
  const isSuper = user?.role === "super_admin";
  const isAdmin = user?.role === "admin";

  useEffect(() => {
    if (!user) return;
    if (isAdmin) listUsers().then(setUsers).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load users"));
    if (isAdmin || user.role === "agent") listJobs().then(setJobs).catch(() => {});
    if (isSuper) listOrgs().then(setOrgs).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load organisations"));
  }, [user, isAdmin, isSuper]);

  async function setRole(id: number, role: string) {
    try { const u = await changeRole(id, role); setUsers((xs) => xs.map((x) => (x.id === id ? u : x))); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Role change failed"); }
  }
  async function addOrg(e: React.FormEvent) {
    e.preventDefault();
    try { const o = await createOrg(orgName); setOrgs((xs) => [...xs, o]); setOrgName(""); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Could not create organisation"); }
  }
  if (!user) return <p>Loading…</p>;
  if (!isAdmin && !isSuper) return <p className="error">Admins only — the backend returns 403 for other roles.</p>;
  return (
    <div>
      <h1>Admin</h1>
      {error && <p className="error">{error}</p>}
      {isAdmin && (
        <div className="card">
          <h2>Users in your organisation</h2>
          <table>
            <thead><tr><th>#</th><th>Email</th><th>Role</th><th>Verified</th><th></th></tr></thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.id}><td>{u.id}</td><td>{u.email}</td><td>{u.role}</td><td>{u.email_verified ? "yes" : "no"}</td>
                  <td>
                    <select value={u.role} disabled={u.id === user.id} onChange={(e) => void setRole(u.id, e.target.value)}>
                      <option value="customer">customer</option><option value="agent">agent</option><option value="admin">admin</option>
                    </select>
                  </td></tr>
              ))}
            </tbody>
          </table>
          <p className="muted">You cannot change your own role (the backend forbids it), and a Company Admin can never grant super_admin.</p>
        </div>
      )}
      <div className="card">
        <h2>Background jobs</h2>
        {jobs.map((j) => (<p key={j.id}>#{j.id} · {j.kind} · <b>{j.status}</b>{j.error ? ` — ${j.error}` : ""}</p>))}
        {jobs.length === 0 && <p className="muted">No jobs yet — upload a document to create one.</p>}
      </div>
      {isSuper && (
        <div className="card">
          <h2>Organisations (Super Admin)</h2>
          {orgs.map((o) => (<p key={o.id}>#{o.id} · {o.name} · {o.user_count} users · {o.ticket_count} tickets</p>))}
          <form onSubmit={addOrg}>
            <input value={orgName} onChange={(e) => setOrgName(e.target.value)} placeholder="New organisation name" required />
            <button className="primary">Create organisation</button>
          </form>
        </div>
      )}
    </div>
  );
}
