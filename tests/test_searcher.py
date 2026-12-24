"""Tests for FAISS sentinel handling and reranking in semantic search."""
import numpy as np
import pytest

from utils import searcher


class FakeIndex:
    def __init__(self, distances, indices):
        self._distances = distances
        self._indices = indices
        self.searches = []

    def search(self, query_embedding, top_k):
        self.searches.append((query_embedding, top_k))
        return self._distances, self._indices


@pytest.fixture(autouse=True)
def _fake_embedding(monkeypatch):
    monkeypatch.setattr(
        searcher, "get_embedding", lambda query: np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    )


def test_select_results_skips_negative_and_out_of_range_indices():
    results = searcher.select_results(
        distances=[0.1, 0.2, 0.3, 0.4],
        indices=[0, -1, 1, 5],
        chunks=["zero", "one"],
        top_k=5,
    )
    assert results == [
        {"chunk": "zero", "score": 0.1},
        {"chunk": "one", "score": 0.3},
    ]


def test_faiss_missing_result_sentinel_never_selects_last_chunk(monkeypatch):
    # Regression: old `if idx < len(chunks)` accepted -1 and returned chunks[-1].
    index = FakeIndex(
        distances=np.array([[0.0, 0.25]], dtype=np.float32),
        indices=np.array([[-1, 0]], dtype=np.int64),
    )
    results = searcher.semantic_search_in_memory("query", index, ["only chunk"], top_k=5)
    assert results == [{"chunk": "only chunk", "score": 0.25}]


def test_all_sentinel_results_return_empty_list():
    index = FakeIndex(
        distances=np.array([[0.0, 0.0]], dtype=np.float32),
        indices=np.array([[-1, -1]], dtype=np.int64),
    )
    assert searcher.semantic_search_in_memory("query", index, ["chunk"], top_k=5) == []


def test_semantic_search_with_real_faiss_index_ignores_sentinels(monkeypatch):
    import faiss

    vectors = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0]], dtype=np.float32)
    index = faiss.IndexFlatL2(4)
    index.add(vectors)
    chunks = ["x-axis", "y-axis", "z-axis"]

    # Query along x; ask for 10 neighbours although only 3 exist.
    monkeypatch.setattr(
        searcher, "get_embedding", lambda query: np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)
    )
    results = searcher.semantic_search_in_memory("query", index, chunks, top_k=10)
    assert [r["chunk"] for r in results] == ["x-axis", "y-axis", "z-axis"]
    assert len(results) == 3  # never padded with duplicate sentinel chunks


def test_semantic_search_empty_inputs_do_not_embed(monkeypatch):
    def fail(query):
        raise AssertionError("embedding should not be called")

    monkeypatch.setattr(searcher, "get_embedding", fail)
    index = FakeIndex(np.array([[0.0]]), np.array([[0]]))
    assert searcher.semantic_search_in_memory("q", index, [], top_k=5) == []
    assert searcher.semantic_search_in_memory("q", index, ["chunk"], top_k=0) == []


def test_rerank_reorders_with_cross_encoder(monkeypatch):
    class FakeCrossEncoder:
        def __init__(self, model_name):
            self.model_name = model_name

        def predict(self, pairs):
            return [0.1, 0.9, 0.5]

    monkeypatch.setattr(searcher, "CrossEncoder", FakeCrossEncoder)
    monkeypatch.setattr(searcher, "_RERANKER", None)
    monkeypatch.setattr(searcher, "_RERANKER_LOAD_FAILED", False)
    results = [
        {"chunk": {"text": "a"}, "score": 1.0},
        {"chunk": "b", "score": 1.0},
        {"chunk": {"content": "c"}, "score": 1.0},
    ]
    reranked = searcher.rerank_results("query", results, top_k=2)
    assert [r["chunk"] if isinstance(r["chunk"], str) else r["chunk"].get("text") or r["chunk"].get("content") for r in reranked] == ["b", "c"]


def test_rerank_falls_back_to_original_order_on_failure(monkeypatch):
    class BrokenCrossEncoder:
        def __init__(self, model_name):
            raise RuntimeError("download failed")

    monkeypatch.setattr(searcher, "CrossEncoder", BrokenCrossEncoder)
    monkeypatch.setattr(searcher, "_RERANKER", None)
    monkeypatch.setattr(searcher, "_RERANKER_LOAD_FAILED", False)
    results = [{"chunk": "a", "score": 0.1}, {"chunk": "b", "score": 0.2}, {"chunk": "c", "score": 0.3}, {"chunk": "d", "score": 0.4}]
    assert searcher.rerank_results("query", results, top_k=2) == results[:2]
    assert searcher._RERANKER_LOAD_FAILED is True

    # Subsequent calls skip the retry and keep slicing in original order.
    assert searcher.rerank_results("query", results, top_k=3) == results[:3]


def test_rerank_without_cross_encoder_returns_original_order(monkeypatch):
    monkeypatch.setattr(searcher, "CrossEncoder", None)
    results = [{"chunk": "a", "score": 0.1}, {"chunk": "b", "score": 0.2}]
    assert searcher.rerank_results("query", results, top_k=3) == results
    assert searcher.rerank_results("query", [], top_k=3) == []
    assert searcher.rerank_results("query", results, top_k=0) == []
