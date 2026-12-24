"""In-memory semantic search over a FAISS index and chunk metadata.

Fixes from the audit: FAISS returns ``-1`` as the index for missing results
(e.g. when ``top_k`` exceeds the index size). The old check
``idx < len(chunks)`` accepted ``-1`` and then silently indexed the *last*
chunk via Python negative indexing. The guard now requires
``0 <= idx < len(chunks)``.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Dict, List

from utils.embedder import get_embedding

if TYPE_CHECKING:  # pragma: no cover - typing only; faiss is optional at import
    import faiss

try:
    from sentence_transformers import CrossEncoder
except Exception:  # optional dependency (pulls PyTorch); ordering fallback below
    CrossEncoder = None

_RERANKER = None
_RERANKER_LOAD_FAILED = False
RERANK_TOP_K = 3


def _chunk_text(chunk) -> str:
    if isinstance(chunk, dict):
        return chunk.get("text") or chunk.get("content") or chunk.get("chunk") or ""
    return str(chunk)


def rerank_results(query: str, results: List[Dict], top_k: int = RERANK_TOP_K) -> List[Dict]:
    """Rerank search results, falling back to their original order if unavailable."""
    global _RERANKER, _RERANKER_LOAD_FAILED

    if not results or top_k <= 0:
        return []
    if CrossEncoder is None or _RERANKER_LOAD_FAILED:
        return results[:top_k]

    try:
        if _RERANKER is None:
            _RERANKER = CrossEncoder("cross-encoder/ms-marco-MiniLM-L-6-v2")
        pairs = [(query, _chunk_text(result["chunk"])) for result in results]
        scores = _RERANKER.predict(pairs)
        reranked = sorted(zip(results, scores), key=lambda item: float(item[1]), reverse=True)
        return [result for result, _ in reranked[:top_k]]
    except Exception:
        _RERANKER_LOAD_FAILED = True
        return results[:top_k]


def select_results(distances, indices, chunks: List, top_k: int) -> List[Dict]:
    """Pure selection helper: pair scores with chunks, skipping invalid ids."""
    results = []
    for score, idx in zip(distances, indices):
        idx_int = int(idx)
        if 0 <= idx_int < len(chunks):
            results.append({"chunk": chunks[idx_int], "score": float(score)})
    return results[: max(top_k, 0)]


def semantic_search_in_memory(query: str, index: "faiss.Index", chunks: List, top_k: int = 5) -> List[Dict]:
    """Search ``index`` for ``query`` and return up to ``RERANK_TOP_K`` chunks."""
    if not chunks or top_k <= 0:
        return []

    query_embedding = get_embedding(query).reshape(1, -1).astype("float32")
    distances, indices = index.search(query_embedding, top_k)
    results = select_results(distances[0], indices[0], chunks, top_k)
    return rerank_results(query, results, top_k=min(RERANK_TOP_K, len(results)))
