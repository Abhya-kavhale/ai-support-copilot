"""Local RAG retrieval — stdlib-only TF-IDF + keyword hybrid.

No API key, no Postgres, no vector DB needed for Phase 2.
Documents are chunked (~500 chars, 100 overlap) into the
DocumentChunk table; a question is scored against the caller's
org chunks ONLY, reranked, and the top-3 come back with citations.

The seam (SPEC.md section 3): retrieval goes through an
EmbeddingsProvider. LocalTfidfProvider is the Phase 2
implementation. PgVectorProvider is the Phase 3 stub — same
interface, real embeddings + pgvector when a key and Postgres
exist. No route knows which provider is behind retrieve().
"""
import math
import re
from abc import ABC, abstractmethod
from collections import Counter

STOPWORDS = set(
    "a an the and or but is are was were be been to of in on for with by at from as it its this that what how do does did can could should would i you we they he she my your our their me him her us them when where which who whom whose time today tomorrow if next".split()
)
# "time / today / tomorrow" are stopwords here on purpose: they are
# temporal filler in questions ("what time is...?"), not content —
# without this, "what time is the cricket match today?" matches
# every doc that mentions "time" and looks confident.
# "if" and "next" joined them in Phase 4 (eval found it): "if"
# appears in half the docs ("If you do not receive..."), and
# "next" matches one phrase ("the next working day") — both made
# off-topic questions ("if my car tyre bursts", "read next")
# score 0.17–0.25 and slip past refusal. No answerable question
# needs either word as a discriminating term.

CHUNK_SIZE = 500
CHUNK_OVERLAP = 100
# Roughly one "page" per 1500 characters of extracted text.
# Real page numbers arrive with PDF parsing in Phase 3.
CHARS_PER_PAGE = 1500


def _stem(word: str) -> str:
    """Light stemming: costs->cost, refunds->refund, plans->plan.
    Just enough that a question word matches the doc's plural."""
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return [_stem(w) for w in words if w not in STOPWORDS]


def chunk_text(content: str, title: str = "") -> list[dict]:
    """Split text into ~500-char overlapping chunks.
    Returns [{chunk_index, page_ref, text}]. The title is
    prepended to the first chunk so the doc topic contributes
    to retrieval (e.g. a chunk starting 'Refund Policy: ...')."""
    text = re.sub(r"\s+", " ", content.strip())
    if not text:
        return []
    chunks = []
    start, index = 0, 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        if end < len(text):
            # Snap to a word boundary so excerpts never end mid-word.
            space = text.rfind(" ", start, end)
            if space > start + 100:
                end = space
        piece = text[start:end]
        if index == 0 and title:
            piece = f"{title}: {piece}"
        page = (start // CHARS_PER_PAGE) + 1
        chunks.append({"chunk_index": index, "page_ref": f"p.{page}", "text": piece})
        if end >= len(text):
            break
        start = end - CHUNK_OVERLAP
        index += 1
    return chunks


class EmbeddingsProvider(ABC):
    """The retrieval seam. Phase 3 replaces the implementation,
    not the callers."""

    @abstractmethod
    def retrieve(self, question: str, chunks: list[dict], top_k: int = 3) -> list[dict]:
        """chunks: [{doc_id, doc_title, chunk_index, page_ref, text}].
        Returns the same list, each with a 'score' (0..1), top_k, best first."""


class LocalTfidfProvider(EmbeddingsProvider):
    """TF-IDF cosine similarity (70%) + keyword overlap (30%).
    The keyword half is what saves short questions like
    'refund policy?' where TF-IDF alone is thin."""

    def retrieve(self, question: str, chunks: list[dict], top_k: int = 3) -> list[dict]:
        if not chunks:
            return []
        qtokens = _tokens(question)
        if not qtokens:
            return []
        tokenised = []
        for c in chunks:
            toks = _tokens(c["text"])
            tokenised.append({**c, "tokens": toks})
        n = len(tokenised) or 1
        df: Counter = Counter()
        for c in tokenised:
            for term in set(c["tokens"]):
                df[term] += 1
        idf = {t: math.log((n + 1) / (cnt + 1)) + 1.0 for t, cnt in df.items()}
        qtf = Counter(qtokens)
        qvec = {t: (cnt / len(qtokens)) * idf.get(t, 1.0) for t, cnt in qtf.items()}
        qnorm = math.sqrt(sum(v * v for v in qvec.values())) or 1.0
        qvec = {t: v / qnorm for t, v in qvec.items()}
        qset = set(qtokens)
        scored = []
        for c in tokenised:
            tf = Counter(c["tokens"])
            vec = {t: (cnt / len(c["tokens"])) * idf.get(t, 1.0) for t, cnt in tf.items()}
            norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
            vec = {t: v / norm for t, v in vec.items()}
            cosine = sum(qvec.get(t, 0.0) * vec.get(t, 0.0) for t in qvec)
            overlap = len(qset & set(c["tokens"])) / len(qset) if qset else 0.0
            score = 0.7 * cosine + 0.3 * overlap
            if score > 0:
                scored.append({**{k: c[k] for k in ("doc_id", "doc_title", "chunk_index", "page_ref", "text")},
                               "score": round(float(score), 4)})
        scored.sort(key=lambda x: x["score"], reverse=True)
        # Rerank = plain top-k by score. Deliberately NOT de-duplicated
        # by document: a question is often answered by two chunks of
        # the SAME doc (e.g. "Growth plan cost" needs the chunk with
        # the price AND the chunk with the word "cost"), and dropping
        # the second chunk drops the answer. Citations still show
        # which doc and page each chunk came from.
        return scored[:top_k]


class PgVectorProvider(EmbeddingsProvider):
    """Phase 3 stub — NOT implemented in Phase 2.

    When it lands: chunks get a real embedding vector (OpenAI /
    Gemini) stored in a pgvector column on DocumentChunk, and
    retrieve() runs hybrid search (vector similarity + full-text)
    in Postgres with reranking. Same interface, same return shape,
    so no route changes. Requires DATABASE_URL pointing at
    Postgres + pgvector and an embeddings API key."""

    def retrieve(self, question: str, chunks: list[dict], top_k: int = 3) -> list[dict]:
        raise NotImplementedError(
            "PgVectorProvider is a Phase 3 stub: needs PostgreSQL + pgvector "
            "and an embeddings API key. Phase 2 uses LocalTfidfProvider."
        )


def get_provider() -> EmbeddingsProvider:
    import os

    if os.getenv("EMBEDDINGS_PROVIDER", "local").lower() == "pgvector":
        return PgVectorProvider()
    return LocalTfidfProvider()


def retrieve(db, org_id: int, question: str, top_k: int = 3) -> list[dict]:
    """Retrieve top-k passages from ONLY this org's chunks.
    Returns [{doc_id, doc_title, chunk_index, page_ref, excerpt, score}].
    Safety net: if docs exist but no chunks do (e.g. a background
    ingestion task has not run yet), ingest synchronously first —
    a missing background task must never make the copilot blind."""
    from .models import Document, DocumentChunk

    chunk_count = db.query(DocumentChunk).filter(DocumentChunk.org_id == org_id).count()
    if chunk_count == 0:
        docs = db.query(Document).filter(Document.org_id == org_id).all()
        for doc in docs:
            ingest_document(db, doc)

    rows = (
        db.query(DocumentChunk, Document.title)
        .join(Document, Document.id == DocumentChunk.document_id)
        .filter(DocumentChunk.org_id == org_id)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_index)
        .all()
    )
    chunks = [
        {"doc_id": ch.document_id, "doc_title": title, "chunk_index": ch.chunk_index,
         "page_ref": ch.page_ref, "text": ch.text}
        for ch, title in rows
    ]
    results = get_provider().retrieve(question, chunks, top_k=top_k)
    return [
        {"doc_id": r["doc_id"], "doc_title": r["doc_title"], "chunk_index": r["chunk_index"],
         "page_ref": r["page_ref"], "excerpt": r["text"], "score": r["score"]}
        for r in results
    ]


def ingest_document(db, document) -> int:
    """Chunk a Document's content and store the chunks, replacing
    any previous chunks for that document. Returns chunk count.
    Called from the background ingestion task."""
    from .models import DocumentChunk

    db.query(DocumentChunk).filter(DocumentChunk.document_id == document.id).delete()
    made = chunk_text(document.content, title=document.title)
    for c in made:
        db.add(DocumentChunk(
            document_id=document.id, org_id=document.org_id,
            chunk_index=c["chunk_index"], page_ref=c["page_ref"], text=c["text"],
        ))
    db.commit()
    return len(made)
