"""Tests for /hackrx/run with download/DB/FAISS/Gemini collaborators stubbed."""
import time
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from api import routes
from utils import auth as auth_module
from utils.downloader import DownloadError
from utils.embedder import EmbeddingConfigurationError
from utils.gemini_llm import LLMConfigurationError
from utils.rate_limit import SlidingWindowRateLimiter

TOKEN = "test-api-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


class FakeIndex:
    def __init__(self, dim):
        self.dim = dim
        self.vectors = []

    def add(self, vectors):
        self.vectors.extend(vectors.tolist())


@pytest.fixture
def app_client(monkeypatch):
    monkeypatch.setenv("SKIP_DB_INIT", "1")
    monkeypatch.setenv("API_TOKEN", TOKEN)
    from main import create_app

    return TestClient(create_app())


@pytest.fixture
def stub_pipeline(monkeypatch, tmp_path, app_client):
    """Replace every external dependency used inside run_endpoint."""
    source = tmp_path / "doc.pdf"
    source.write_bytes(b"%PDF-1.4 fake")
    calls = SimpleNamespace(
        download=[], parse=[], save=[], search=[], answer=[]
    )

    def fake_download(url):
        calls.download.append(url)
        return str(source)

    def fake_hash(path):
        return "hash-" + str(len(calls.download))

    def fake_get_document(doc_hash):
        return None

    def fake_parse(path):
        calls.parse.append(path)
        return "First sentence about grace period. Second sentence about waiting period."

    def fake_embed(chunks):
        return [np.array([float(i + 1), 1.0], dtype=np.float32) for i, _ in enumerate(chunks)]

    def fake_save(doc_hash, url, index, chunks):
        calls.save.append((doc_hash, url, index, chunks))

    def fake_search(question, index, chunks):
        calls.search.append((question, index, chunks))
        return [chunks[0]] if chunks else []

    async def fake_answer(question, top_chunks):
        calls.answer.append((question, top_chunks))
        return f"answer to {question}"

    monkeypatch.setattr(routes, "download_file_from_url", fake_download)
    monkeypatch.setattr(routes, "get_file_hash", fake_hash)
    monkeypatch.setattr(routes, "get_document_by_hash", fake_get_document)
    monkeypatch.setattr(routes, "parse_file", fake_parse)
    monkeypatch.setattr(routes, "chunk_text", lambda text: [text])
    monkeypatch.setattr(routes, "get_embeddings_for_chunks", fake_embed)
    monkeypatch.setattr(routes, "save_faiss_index_and_metadata_to_db", fake_save)
    monkeypatch.setattr(routes, "semantic_search_in_memory", fake_search)
    monkeypatch.setattr(routes, "answer_question", fake_answer)
    monkeypatch.setattr(routes, "limiter", SlidingWindowRateLimiter(100, 60.0))
    return calls


def test_run_requires_bearer_token(app_client, monkeypatch):
    monkeypatch.setattr(routes, "limiter", SlidingWindowRateLimiter(100, 60.0))
    response = app_client.post("/hackrx/run", json={"documents": "https://example.com/a.pdf", "questions": ["q"]})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_run_cache_miss_downloads_indexes_saves_and_answers(app_client, stub_pipeline):
    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={
            "documents": " https://example.com/doc.pdf ",
            "questions": [" What is the grace period? ", "What is the waiting period?"],
        },
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "answers": [
            "answer to What is the grace period?",
            "answer to What is the waiting period?",
        ]
    }
    calls = stub_pipeline
    assert calls.download == ["https://example.com/doc.pdf"]
    assert calls.parse == [calls.parse[0]]
    assert len(calls.save) == 1
    doc_hash, url, index, chunks = calls.save[0]
    assert doc_hash == "hash-1"
    assert url == "https://example.com/doc.pdf"
    assert isinstance(index, FakeIndex) or index.ntotal == 1
    assert chunks == ["First sentence about grace period. Second sentence about waiting period."]
    assert [q for q, _, _ in calls.search] == [
        "What is the grace period?",
        "What is the waiting period?",
    ]
    assert calls.answer == [
        ("What is the grace period?", chunks),
        ("What is the waiting period?", chunks),
    ]


def test_run_uses_cached_database_index_without_reindexing(app_client, monkeypatch, stub_pipeline):
    cached_index = FakeIndex(2)
    monkeypatch.setattr(
        routes,
        "get_document_by_hash",
        lambda h: {"faiss_index": cached_index, "metadata": ["cached chunk"]},
    )
    monkeypatch.setattr(
        routes, "parse_file", lambda p: (_ for _ in ()).throw(AssertionError("parse called"))
    )
    monkeypatch.setattr(
        routes, "get_embeddings_for_chunks", lambda c: (_ for _ in ()).throw(AssertionError("embed called"))
    )
    monkeypatch.setattr(
        routes, "save_faiss_index_and_metadata_to_db", lambda *a: (_ for _ in ()).throw(AssertionError("save called"))
    )

    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={"documents": "https://example.com/doc.pdf", "questions": ["Cached question?"]},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"answers": ["answer to Cached question?"]}
    assert stub_pipeline.search[-1][2] == ["cached chunk"]


def test_run_maps_download_error_to_422(app_client, stub_pipeline, monkeypatch):
    def blocked(url):
        raise DownloadError("Blocked URL: URL resolves to a non-public address")

    monkeypatch.setattr(routes, "download_file_from_url", blocked)
    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={"documents": "http://169.254.169.254/latest/meta-data", "questions": ["q"]},
    )
    assert response.status_code == 422
    assert "Blocked URL" in response.json()["detail"]
    assert stub_pipeline.parse == []


def test_run_rejects_empty_extracted_text(app_client, stub_pipeline, monkeypatch):
    monkeypatch.setattr(routes, "parse_file", lambda p: "   ")
    monkeypatch.setattr(routes, "chunk_text", lambda text: [])
    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={"documents": "https://example.com/empty.pdf", "questions": ["q"]},
    )
    assert response.status_code == 422
    assert "No text" in response.json()["detail"]


def test_run_maps_missing_embedding_key_to_503(app_client, stub_pipeline, monkeypatch):
    def no_key(chunks):
        raise EmbeddingConfigurationError("GEMINI_API_KEY is not configured on the server")

    monkeypatch.setattr(routes, "get_embeddings_for_chunks", no_key)
    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={"documents": "https://example.com/doc.pdf", "questions": ["q"]},
    )
    assert response.status_code == 503
    assert "GEMINI_API_KEY" in response.json()["detail"]


def test_run_maps_missing_llm_key_to_503(app_client, stub_pipeline, monkeypatch):
    async def no_key(question, top_chunks):
        raise LLMConfigurationError("GEMINI_API_KEY is not configured on the server")

    monkeypatch.setattr(routes, "answer_question", no_key)
    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={"documents": "https://example.com/doc.pdf", "questions": ["q"]},
    )
    assert response.status_code == 503


def test_run_maps_legacy_storage_error_to_422(app_client, stub_pipeline, monkeypatch):
    def legacy(h):
        raise ValueError("Refusing to deserialize a legacy pickle-encoded FAISS index; re-ingest")

    monkeypatch.setattr(routes, "get_document_by_hash", legacy)
    response = app_client.post(
        "/hackrx/run",
        headers=AUTH,
        json={"documents": "https://example.com/doc.pdf", "questions": ["q"]},
    )
    assert response.status_code == 422
    assert "re-ingest" in response.json()["detail"]


def test_run_rate_limits_with_429_and_retry_after_without_blocking(app_client, stub_pipeline, monkeypatch):
    monkeypatch.setattr(routes, "limiter", SlidingWindowRateLimiter(1, 60.0))
    payload = {"documents": "https://example.com/doc.pdf", "questions": ["q"]}

    first = app_client.post("/hackrx/run", headers=AUTH, json=payload)
    assert first.status_code == 200

    started = time.monotonic()
    second = app_client.post("/hackrx/run", headers=AUTH, json=payload)
    elapsed = time.monotonic() - started

    assert second.status_code == 429
    assert 1 <= int(second.headers["retry-after"]) <= 60
    assert elapsed < 2.0
    # Second request was rejected before any download/processing happened.
    assert len(stub_pipeline.download) == 1


@pytest.mark.parametrize(
    "variant",
    [
        {"Authorization": f"bearer {TOKEN}"},
        {"Authorization": f"BEARER {TOKEN}"},
        {"Authorization": f"BeArEr   {TOKEN}  "},
    ],
)
def test_run_rate_limit_cannot_be_bypassed_with_scheme_case_or_whitespace(
    app_client, stub_pipeline, monkeypatch, variant
):
    monkeypatch.setattr(routes, "limiter", SlidingWindowRateLimiter(1, 60.0))
    payload = {"documents": "https://example.com/doc.pdf", "questions": ["q"]}

    first = app_client.post("/hackrx/run", headers=AUTH, json=payload)
    assert first.status_code == 200
    second = app_client.post("/hackrx/run", headers=variant, json=payload)
    assert second.status_code == 429
    assert len(stub_pipeline.download) == 1


def test_rate_limit_key_treats_equivalent_headers_identically():
    headers = [
        f"Bearer {TOKEN}",
        f"bearer {TOKEN}",
        f"BEARER   {TOKEN}  ",
        f"BeArEr {TOKEN}",
    ]
    fingerprints = {auth_module.authorization_fingerprint(value) for value in headers}
    assert len(fingerprints) == 1
    assert TOKEN not in next(iter(fingerprints))
    assert auth_module.authorization_fingerprint(None) == auth_module.authorization_fingerprint("")
    assert auth_module.authorization_fingerprint("Basic abc") == auth_module.authorization_fingerprint("")


@pytest.mark.parametrize(
    "payload",
    [
        {"documents": "", "questions": ["q"]},
        {"documents": "   ", "questions": ["q"]},
        {"documents": "https://example.com/a.pdf", "questions": []},
        {"documents": "https://example.com/a.pdf", "questions": ["ok", "   "]},
        {"documents": "https://example.com/a.pdf", "questions": ["q"] * 51},
        {"documents": "https://example.com/" + "a" * 4100, "questions": ["q"]},
        {"documents": "https://example.com/a.pdf", "questions": "not-a-list"},
        {"questions": ["q"]},
    ],
)
def test_run_validates_request_payload(app_client, stub_pipeline, payload):
    response = app_client.post("/hackrx/run", headers=AUTH, json=payload)
    assert response.status_code == 422
    assert stub_pipeline.download == []


def test_root_and_head_endpoints(app_client):
    assert app_client.get("/").status_code == 200
    assert app_client.head("/").status_code == 200


def test_app_import_does_not_touch_database(monkeypatch):
    # create_app() only registers a startup hook; importing must not connect.
    monkeypatch.setenv("SKIP_DB_INIT", "1")
    from main import create_app

    def boom():
        raise AssertionError("init_db should only run during startup")

    monkeypatch.setattr("main.init_db", boom)
    app = create_app()
    assert app.title == "LLM-Powered Query Retrieval System"
