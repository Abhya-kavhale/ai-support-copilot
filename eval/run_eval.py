# eval/run_eval.py — RAG evaluation, Phase 4 (SPEC.md: RAG evaluation).
#
# On a fixed 100-question set (eval/qa.json: 50 answerable,
# 50 unanswerable), it measures, for TWO retrieval configs:
#   * hybrid  — the shipped TF-IDF (70%) + keyword (30%) retriever
#   * keyword — a keyword-overlap-only baseline (same chunks, no TF-IDF)
#
# Metrics (definitions are in eval/REPORT.md):
#   retrieval precision@3 / recall@3, citation correctness,
#   faithfulness, answer relevance, refusal correctness,
#   mean + p95 latency, estimated tokens, cost per request.
# Run:  python eval/run_eval.py        (uses a throwaway temp DB)
# Writes: eval/results.json and eval/REPORT.md.
#
# Cost model: $0.002 per 1k tokens (a cheap hosted model rate).
# The local model is free — the report prices it as if hosted so
# the number is meaningful once a real provider is plugged in.

import json
import math
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp.close()
os.environ["DATABASE_URL"] = f"sqlite:///{tmp.name}"

from fastapi.testclient import TestClient  # noqa: E402

from app import rag  # noqa: E402
from app.cache import get_cache  # noqa: E402
from app.main import app  # noqa: E402
from app.routers import copilot as copilot_router  # noqa: E402

# Importing seed.py executes it: wipes the temp DB and seeds the
# demo org, users, tickets and the 10 knowledge docs (+ chunks).
import seed  # noqa: E402,F401

client = TestClient(app)

COST_PER_1K_TOKENS_USD = 0.002


def login(email, password):
    r = client.post("/auth/login", data={"username": email, "password": password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


class KeywordOnlyProvider:
    """Baseline: keyword overlap only, no TF-IDF. Same chunks,
    same top-3, so the comparison isolates the retrieval method."""

    def retrieve(self, question, chunks, top_k=3):
        qtokens = set(rag._tokens(question))
        if not qtokens:
            return []
        scored = []
        for c in chunks:
            toks = set(rag._tokens(c["text"]))
            overlap = len(qtokens & toks) / len(qtokens)
            if overlap > 0:
                scored.append({**{k: c[k] for k in
                                  ("doc_id", "doc_title", "chunk_index", "page_ref", "text")},
                               "score": round(float(overlap), 4)})
        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[:top_k]


def _p95(values):
    if not values:
        return 0.0
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(math.ceil(0.95 * len(ordered))) - 1)], 1)


def _keywords_present(keywords, text):
    low = text.lower()
    return [k for k in keywords if k.lower() in low]


def run_config(headers, qa, name):
    """Run the whole question set through /copilot/ask once and
    return the metric dict for this retrieval config."""
    answerable = qa["answerable"]
    unanswerable = qa["unanswerable"]
    precisions, recalls, faithfulness, relevance = [], [], [], []
    citation_correct = 0
    hits = cited = 0
    refusals_ok = 0
    latencies, tokens = [], []

    for item in answerable:
        copilot_router._ask_calls.clear()  # eval measures retrieval, not rate limiting
        t0 = time.time()
        r = client.post("/copilot/ask", json={"question": item["question"]}, headers=headers)
        latencies.append((time.time() - t0) * 1000)
        assert r.status_code == 200, r.text
        data = r.json()
        tokens.append(max(1, len(item["question"] + data["answer"]) // 4))
        cites = data["citations"]
        titles = [c["document_title"] for c in cites]
        if item["expected_doc"] in titles:
            hits += 1
            recalls.append(1.0)
        else:
            recalls.append(0.0)
            print(f"  MISS [{name}] {item['question']!r} -> cited {titles}")
        precisions.append(
            sum(1 for t in titles if t == item["expected_doc"]) / len(titles) if titles else 0.0)
        if cites:
            cited += 1
            if titles[0] == item["expected_doc"]:
                citation_correct += 1
        excerpts = " ".join(c["excerpt"] for c in cites)
        kws_in_cites = _keywords_present(item["keywords"], excerpts)
        faithfulness.append(len(kws_in_cites) / len(item["keywords"]))
        kws_in_answer = _keywords_present(item["keywords"], data["answer"])
        relevance.append(len(kws_in_answer) / len(item["keywords"]))
        if len(kws_in_answer) != len(item["keywords"]):
            print(f"  KEYWORDS MISSING [{name}] {item['question']!r}: "
                  f"{[k for k in item['keywords'] if k.lower() not in data['answer'].lower()]}")

    for item in unanswerable:
        copilot_router._ask_calls.clear()
        t0 = time.time()
        r = client.post("/copilot/ask", json={"question": item["question"]}, headers=headers)
        latencies.append((time.time() - t0) * 1000)
        assert r.status_code == 200, r.text
        data = r.json()
        tokens.append(max(1, len(item["question"] + data["answer"]) // 4))
        refused = data["ticket_created"] and "don't have" in data["answer"]
        if refused:
            refusals_ok += 1
        else:
            print(f"  REFUSAL FAIL [{name}] {item['question']!r} "
                  f"-> confidence={data['confidence']:.2f} ticket={data['ticket_created']}")

    mean_tokens = round(sum(tokens) / len(tokens), 1) if tokens else 0.0
    return {
        "questions": len(answerable) + len(unanswerable),
        "answerable": len(answerable),
        "unanswerable": len(unanswerable),
        "retrieval_precision_at_3": round(sum(precisions) / len(precisions), 2),
        "retrieval_recall_at_3": round(sum(recalls) / len(recalls), 2),
        "retrieval_hit_rate": round(hits / len(answerable), 2),
        "citation_correctness": round(citation_correct / len(answerable), 2),
        "citation_presence": round(cited / len(answerable), 2),
        "faithfulness": round(sum(faithfulness) / len(faithfulness), 2),
        "answer_relevance": round(sum(relevance) / len(relevance), 2),
        "refusal_correctness": round(refusals_ok / len(unanswerable), 2),
        "mean_latency_ms": round(sum(latencies) / len(latencies), 1),
        "p95_latency_ms": _p95(latencies),
        "mean_tokens_per_request": mean_tokens,
        "estimated_cost_usd_per_request": round(mean_tokens * COST_PER_1K_TOKENS_USD / 1000, 6),
        "estimated_cost_usd_total": round(sum(tokens) * COST_PER_1K_TOKENS_USD / 1000, 6),
    }


def main():
    qa = json.loads((ROOT / "eval" / "qa.json").read_text())
    headers = login("customer@acme.test", "customer123")

    # Config 1: the shipped hybrid retriever.
    get_cache().reset_all()
    hybrid = run_config(headers, qa, "hybrid")

    # Config 2: keyword-only baseline (same chunks, same endpoint).
    get_cache().reset_all()
    original_provider = rag.get_provider
    rag.get_provider = lambda: KeywordOnlyProvider()  # noqa: E731
    try:
        keyword = run_config(headers, qa, "keyword-only")
    finally:
        rag.get_provider = original_provider
        get_cache().reset_all()

    report = {"hybrid": hybrid, "keyword_only_baseline": keyword,
              "cost_per_1k_tokens_usd": COST_PER_1K_TOKENS_USD}
    (ROOT / "eval" / "results.json").write_text(json.dumps(report, indent=2))

    print("\n== RAG eval report (100 questions) ==")
    for name, metrics in (("hybrid (shipped)", hybrid), ("keyword-only baseline", keyword)):
        print(f"\n-- {name} --")
        for k, v in metrics.items():
            print(f"  {k}: {v}")

    # Short comparison write-up.
    def _better(a, b):
        return "hybrid" if a > b else ("keyword-only" if b > a else "tie")

    comparison = (
        "# RAG evaluation report\n\n"
        "Fixed 100-question set (`eval/qa.json`: 50 answerable, 50 unanswerable) "
        "run through `POST /copilot/ask` on a throwaway seeded DB. "
        "Two retrieval configs, same chunks, same endpoint.\n\n"
        "## Definitions\n\n"
        "- **precision@3**: of the top-3 citations, the fraction from the expected doc.\n"
        "- **recall@3**: 1 if the expected doc is cited at all, else 0 (document-level).\n"
        "- **citation correctness**: the TOP citation is the expected doc.\n"
        "- **faithfulness**: fraction of the expected answer keywords present in the "
        "cited passages (keyword-based, not LLM-judged — see limits).\n"
        "- **answer relevance**: fraction of the expected answer keywords present in "
        "the answer text.\n"
        "- **refusal correctness**: unanswerable questions refused AND escalated to a ticket.\n"
        "- **cost**: tokens estimated at ~4 chars/token, priced at $0.002/1k tokens.\n\n"
        "## Results\n\n"
        "| Metric | Hybrid (shipped) | Keyword-only baseline | Better |\n"
        "|---|---|---|---|\n"
    )
    for key in ("retrieval_precision_at_3", "retrieval_recall_at_3", "citation_correctness",
                "faithfulness", "answer_relevance", "refusal_correctness",
                "mean_latency_ms", "p95_latency_ms"):
        h, k = hybrid[key], keyword[key]
        better = _better(h, k) if "latency" not in key else ("hybrid" if h < k else ("keyword-only" if k < h else "tie"))
        comparison += f"| {key} | {h} | {k} | {better} |\n"
    comparison += (
        f"\nHybrid cost: ${hybrid['estimated_cost_usd_per_request']} per request "
        f"(${hybrid['estimated_cost_usd_total']} for the 100-question run).\n\n"
        "## What to improve next\n\n"
        "The single biggest improvement is **semantic embeddings (pgvector)**. "
        "TF-IDF + keywords can only match words the question shares with the doc, "
        "so paraphrases ('money back' vs 'refund', 'close my profile' vs 'delete my account') "
        "are the questions most likely to miss or be refused. Real embeddings would "
        "match meaning, not words, and are the Phase 3/5 swap behind the existing "
        "`EmbeddingsProvider` seam — no route changes. Second: hybrid search with "
        "reranking on top of embeddings, and a larger eval set (the 100-question set "
        "is the floor, not the ceiling).\n\n"
        "## Limits of this eval\n\n"
        "- Faithfulness and relevance are **keyword-based**, not LLM-judged: a keyword "
        "can appear in a passage without the answer actually being faithful to it.\n"
        "- The local extractive answer quotes passages, so faithfulness is high by "
        "construction; the metric bites only when retrieval picks the wrong doc.\n"
        "- Latency is measured in-process on a tiny seeded DB (10 docs) — it will "
        "grow with a real knowledge base; re-run the eval after any retrieval change.\n"
    )
    (ROOT / "eval" / "REPORT.md").write_text(comparison)
    print("\nWrote eval/results.json and eval/REPORT.md")
    os.unlink(tmp.name)


if __name__ == "__main__":
    main()
