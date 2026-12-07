"use client";
import { useEffect, useRef, useState } from "react";
import { ApiError, createDocument, deleteDocument, getJob, listDocuments, reindex, uploadDocument, type Doc, type Job } from "../../lib/api";
import { useAuth, useRequireAuth } from "../../lib/auth";

export default function DocumentsPage() {
  const { user } = useRequireAuth();
  const [docs, setDocs] = useState<Doc[]>([]);
  const [q, setQ] = useState("");
  const [error, setError] = useState("");
  const [job, setJob] = useState<Job | null>(null);
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const fileRef = useRef<HTMLInputElement>(null);
  const canManage = user?.role === "admin" || user?.role === "agent";

  function load() { listDocuments(q || undefined).then(setDocs).catch((e) => setError(e instanceof ApiError ? e.message : "Could not load documents")); }
  useEffect(load, [q]); // eslint-disable-line react-hooks/exhaustive-deps

  async function pollJob(jobId: number) {
    // Uploads are async (Phase 4): the API returns 202 + a job id.
    // Poll until the ingestion job finishes, then reload the list.
    for (let i = 0; i < 20; i++) {
      await new Promise((r) => setTimeout(r, 500));
      try {
        const j = await getJob(jobId);
        setJob(j);
        if (j.status === "done" || j.status === "failed") { load(); return; }
      } catch { return; }
    }
  }
  async function upload(e: React.FormEvent) {
    e.preventDefault();
    const file = fileRef.current?.files?.[0];
    if (!file) return;
    try {
      const out = await uploadDocument(file);
      setJob({ id: out.job_id, org_id: user!.org_id, kind: "document_ingest", status: "pending", payload: {} });
      void pollJob(out.job_id);
    } catch (err) { setError(err instanceof ApiError ? err.message : "Upload failed"); }
  }
  async function addDoc(e: React.FormEvent) {
    e.preventDefault();
    try {
      const d = await createDocument(title, content);
      setTitle(""); setContent("");
      if (d.job_id) void pollJob(d.job_id);
      load();
    } catch (err) { setError(err instanceof ApiError ? err.message : "Could not create document"); }
  }
  async function remove(id: number) {
    try { await deleteDocument(id); load(); }
    catch (err) { setError(err instanceof ApiError ? err.message : "Delete failed"); }
  }
  if (!user) return <p>Loading…</p>;
  return (
    <div>
      <h1>Documents</h1>
      <p className="muted">The copilot answers only from these documents. Uploading runs as a background job.</p>
      {error && <p className="error">{error}</p>}
      {job && <p className="notice">Ingestion job #{job.id}: <b>{job.status}</b>{job.error ? ` — ${job.error}` : ""}</p>}
      <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search documents…" />
      <div className="card">
        <table>
          <thead><tr><th>#</th><th>Title</th><th>Type</th><th></th></tr></thead>
          <tbody>
            {docs.map((d) => (
              <tr key={d.id}><td>{d.id}</td><td>{d.title}</td><td>{d.file_type}</td>
                <td>{canManage && <button className="danger" onClick={() => void remove(d.id)}>Delete</button>}</td></tr>
            ))}
            {docs.length === 0 && <tr><td colSpan={4}>No documents yet.</td></tr>}
          </tbody>
        </table>
      </div>
      {canManage ? (
        <>
          <div className="card">
            <h2>Upload a file (.txt / .pdf / .docx, max 5 MB)</h2>
            <form onSubmit={upload}>
              <input type="file" ref={fileRef} accept=".txt,.pdf,.docx" required />
              <button className="primary">Upload</button>
            </form>
          </div>
          <div className="card">
            <h2>Or paste a document</h2>
            <form onSubmit={addDoc}>
              <input value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Title" required />
              <textarea value={content} onChange={(e) => setContent(e.target.value)} placeholder="Content…" rows={4} required />
              <button className="primary">Add document</button>
            </form>
            <button onClick={() => void reindex().then(setJob).catch((e) => setError(e instanceof ApiError ? e.message : "Reindex failed"))}>Rebuild search index</button>
          </div>
        </>
      ) : (
        <p className="muted">Only agents and admins can upload or delete documents.</p>
      )}
    </div>
  );
}
