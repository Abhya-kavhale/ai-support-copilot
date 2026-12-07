# RAG evaluation report

Fixed 100-question set (`eval/qa.json`: 50 answerable, 50 unanswerable) run through `POST /copilot/ask` on a throwaway seeded DB. Two retrieval configs, same chunks, same endpoint.

## Definitions

- **precision@3**: of the top-3 citations, the fraction from the expected doc.
- **recall@3**: 1 if the expected doc is cited at all, else 0 (document-level).
- **citation correctness**: the TOP citation is the expected doc.
- **faithfulness**: fraction of the expected answer keywords present in the cited passages (keyword-based, not LLM-judged — see limits).
- **answer relevance**: fraction of the expected answer keywords present in the answer text.
- **refusal correctness**: unanswerable questions refused AND escalated to a ticket.
- **cost**: tokens estimated at ~4 chars/token, priced at $0.002/1k tokens.

## Results

| Metric | Hybrid (shipped) | Keyword-only baseline | Better |
|---|---|---|---|
| retrieval_precision_at_3 | 0.65 | 0.63 | hybrid |
| retrieval_recall_at_3 | 1.0 | 1.0 | tie |
| citation_correctness | 1.0 | 0.92 | hybrid |
| faithfulness | 1.0 | 1.0 | tie |
| answer_relevance | 1.0 | 1.0 | tie |
| refusal_correctness | 1.0 | 1.0 | tie |
| mean_latency_ms | 13.6 | 11.7 | keyword-only |
| p95_latency_ms | 15.8 | 15.8 | tie |

Hybrid cost: $0.000434 per request ($0.043412 for the 100-question run).

## What to improve next

The single biggest improvement is **semantic embeddings (pgvector)**. TF-IDF + keywords can only match words the question shares with the doc, so paraphrases ('money back' vs 'refund', 'close my profile' vs 'delete my account') are the questions most likely to miss or be refused. Real embeddings would match meaning, not words, and are the Phase 3/5 swap behind the existing `EmbeddingsProvider` seam — no route changes. Second: hybrid search with reranking on top of embeddings, and a larger eval set (the 100-question set is the floor, not the ceiling).

## Limits of this eval

- Faithfulness and relevance are **keyword-based**, not LLM-judged: a keyword can appear in a passage without the answer actually being faithful to it.
- The local extractive answer quotes passages, so faithfulness is high by construction; the metric bites only when retrieval picks the wrong doc.
- Latency is measured in-process on a tiny seeded DB (10 docs) — it will grow with a real knowledge base; re-run the eval after any retrieval change.
