# Document routes — the knowledge base (Phase 2 RAG, Phase 4 jobs).
#
#   POST /documents        JSON {title, content} — quick seeding (201)
#   POST /documents/upload file — .txt, .pdf, .docx (202 + job id)
#   GET  /documents        list (org-scoped, ?q= search)
#   GET  /documents/{id}
#   DELETE /documents/{id} — admin/agent only
#
# Uploads are Admin/Agent only; customers may read their own org's
# docs (they are the ones asking the copilot about them).
# Ingestion is a background JOB (Phase 4): the upload creates a
# Job row (status pending), ingestion runs after the response via
# BackgroundTasks, and the client polls GET /jobs/{job_id}. The
# retriever reads chunks, never raw documents. Any doc change
# invalidates the org's cached RAG answers.

from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session

from .. import rag
from ..cache import invalidate_org_rag
from ..database import SessionLocal, get_db
from ..jobs import create_job, run_job_by_id
from ..models import Document, User
from ..schemas import DocumentCreate, DocumentOut, UploadOut
from ..security import check_same_org, get_current_user, require_roles

router = APIRouter(prefix="/documents", tags=["documents"])

MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB — see also the middleware limit in main.py

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - optional dep
    PdfReader = None

try:
    import docx as python_docx
except ImportError:  # pragma: no cover - optional dep
    python_docx = None


def _ingest_doc(doc_id: int):
    """Background task: chunk the document and store the chunks."""
    db = SessionLocal()
    try:
        doc = db.query(Document).filter(Document.id == doc_id).first()
        if doc:
            rag.ingest_document(db, doc)
    finally:
        db.close()


def _run_job(job_id: int):
    """Background task wrapper: run a Job row to completion."""
    run_job_by_id(job_id)


def _extract_text(filename: str, data: bytes) -> tuple[str, str]:
    """Return (file_type, plain text) or raise 400 for unsupported
    / unreadable files."""
    lower = filename.lower()
    if lower.endswith(".txt"):
        return "txt", data.decode("utf-8", errors="ignore")
    if lower.endswith(".pdf"):
        if PdfReader is None:
            raise HTTPException(status_code=501, detail="PDF support needs pypdf installed (pip install pypdf)")
        try:
            import io

            reader = PdfReader(io.BytesIO(data))
            text = "\n".join((page.extract_text() or "") for page in reader.pages)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read PDF: {exc}")
        if not text.strip():
            raise HTTPException(status_code=400, detail="PDF has no extractable text")
        return "pdf", text
    if lower.endswith(".docx"):
        if python_docx is None:
            raise HTTPException(status_code=501, detail="DOCX support needs python-docx installed (pip install python-docx)")
        try:
            import io

            doc = python_docx.Document(io.BytesIO(data))
            text = "\n".join(p.text for p in doc.paragraphs)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Could not read DOCX: {exc}")
        if not text.strip():
            raise HTTPException(status_code=400, detail="DOCX has no extractable text")
        return "docx", text
    raise HTTPException(status_code=400, detail="Unsupported file type — use .txt, .pdf or .docx")


@router.post("", response_model=DocumentOut, status_code=201)
def create_document(payload: DocumentCreate, background: BackgroundTasks,
                    user: User = Depends(require_roles("admin", "agent")),
                    db: Session = Depends(get_db)):
    doc = Document(title=payload.title, content=payload.content, file_type="txt",
                   org_id=user.org_id, uploaded_by=user.id)
    db.add(doc)
    db.commit()
    db.refresh(doc)
    job = create_job(db, user.org_id, "document_ingest", {"document_id": doc.id},
                     created_by=user.id)
    background.add_task(_run_job, job.id)
    out = DocumentOut.model_validate(doc)
    out.job_id = job.id
    return out


@router.post("/upload", response_model=UploadOut, status_code=202)
async def upload_document(background: BackgroundTasks, file: UploadFile = File(...),
                          user: User = Depends(require_roles("admin", "agent")),
                          db: Session = Depends(get_db)):
    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File too large — max 5 MB")
    file_type, text = _extract_text(file.filename or "upload.txt", data)
    doc = Document(title=file.filename, filename=file.filename, file_type=file_type,
                   content=text, org_id=user.org_id, uploaded_by=user.id)
    db.add(doc)
    db.commit()
    db.refresh(doc)
    job = create_job(db, user.org_id, "document_ingest", {"document_id": doc.id},
                     created_by=user.id)
    background.add_task(_run_job, job.id)
    return UploadOut(job_id=job.id, document_id=doc.id, title=doc.title,
                     file_type=file_type, status="pending")


@router.get("", response_model=list[DocumentOut])
def list_documents(q: str | None = Query(default=None), user: User = Depends(get_current_user),
                   db: Session = Depends(get_db)):
    query = db.query(Document).filter(Document.org_id == user.org_id)
    if q:
        query = query.filter((Document.title.contains(q)) | (Document.content.contains(q)))
    return query.order_by(Document.id).all()


@router.get("/{doc_id}", response_model=DocumentOut)
def get_document(doc_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    check_same_org(user, doc.org_id)
    return doc


@router.delete("/{doc_id}")
def delete_document(doc_id: int, user: User = Depends(require_roles("admin", "agent")),
                    db: Session = Depends(get_db)):
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    check_same_org(user, doc.org_id)
    db.delete(doc)
    db.commit()
    invalidate_org_rag(user.org_id)
    return {"deleted": doc_id}
