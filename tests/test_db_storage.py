"""PostgreSQL + FAISS storage integration tests.

Run only when ``TEST_DATABASE_URL`` points at a disposable test database.
They create/use the real ``documents`` table and clean up their own rows.
"""
import json
import os
import pickle
import uuid

import numpy as np
import pytest

from _db_guard import assert_disposable_test_database

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
if TEST_DATABASE_URL:
    assert_disposable_test_database(TEST_DATABASE_URL)

pytestmark = pytest.mark.skipif(
    not TEST_DATABASE_URL,
    reason="TEST_DATABASE_URL not set; skipping PostgreSQL integration tests",
)


@pytest.fixture
def db(monkeypatch):
    import faiss
    from utils import db_utils, file_store

    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    db_utils.init_db()
    created = []

    def make_index(vectors):
        index = faiss.IndexFlatL2(len(vectors[0]))
        index.add(np.array(vectors, dtype=np.float32))
        return index

    yield db_utils, file_store, make_index, created

    conn = db_utils.get_connection()
    try:
        with conn.cursor() as cur:
            for doc_hash in created:
                cur.execute("DELETE FROM documents WHERE doc_hash = %s;", (doc_hash,))
        conn.commit()
    finally:
        conn.close()


def _doc_hash():
    return f"test-{uuid.uuid4().hex}"


def test_insert_document_and_get_by_hash_roundtrip(db):
    db_utils, _file_store, make_index, created = db
    index = make_index([[1, 0, 0, 0], [0, 1, 0, 0]])
    chunks = ["first chunk", {"text": "second chunk", "page": 2}]
    doc_hash = _doc_hash()
    created.append(doc_hash)

    db_utils.insert_document(doc_hash, "https://example.com/a.pdf", index, chunks)
    record = db_utils.get_document_by_hash(doc_hash)

    assert record["doc_hash"] == doc_hash
    assert record["source_url"] == "https://example.com/a.pdf"
    assert record["metadata"] == chunks
    assert record["faiss_index"].ntotal == 2
    distances, indices = record["faiss_index"].search(np.array([[1, 0, 0, 0]], dtype=np.float32), 1)
    assert indices[0][0] == 0
    assert float(distances[0][0]) == pytest.approx(0.0)


def test_insert_document_is_idempotent(db):
    db_utils, _file_store, make_index, created = db
    index = make_index([[1, 0]])
    doc_hash = _doc_hash()
    created.append(doc_hash)

    db_utils.insert_document(doc_hash, "https://example.com/first.pdf", index, ["first"])
    db_utils.insert_document(doc_hash, "https://example.com/second.pdf", index, ["second"])

    record = db_utils.get_document_by_hash(doc_hash)
    assert record["source_url"] == "https://example.com/first.pdf"
    assert record["metadata"] == ["first"]


def test_get_document_by_hash_returns_none_for_missing(db):
    db_utils, _file_store, _make_index, _created = db
    assert db_utils.get_document_by_hash(f"missing-{uuid.uuid4().hex}") is None


def test_file_store_save_load_and_upsert(db):
    db_utils, file_store, make_index, created = db
    index = make_index([[1, 0, 0], [0, 1, 0], [0, 0, 1]])
    doc_hash = _doc_hash()
    created.append(doc_hash)

    file_store.save_faiss_index_and_metadata_to_db(
        doc_hash, "https://example.com/v1.pdf", index, ["one", "two", "three"]
    )
    restored, chunks = file_store.load_faiss_index_and_metadata_from_db(doc_hash)
    assert chunks == ["one", "two", "three"]
    assert restored.ntotal == 3

    # Upsert path (used when a document is re-indexed).
    new_index = make_index([[2, 0]])
    file_store.save_faiss_index_and_metadata_to_db(
        doc_hash, "https://example.com/v2.pdf", new_index, [{"text": "updated"}]
    )
    restored2, chunks2 = file_store.load_faiss_index_and_metadata_from_db(doc_hash)
    assert chunks2 == [{"text": "updated"}]
    assert restored2.ntotal == 1
    assert db_utils.get_document_by_hash(doc_hash)["source_url"] == "https://example.com/v2.pdf"


def test_load_unknown_document_raises(db):
    _db_utils, file_store, _make_index, _created = db
    with pytest.raises(ValueError, match="No document found"):
        file_store.load_faiss_index_and_metadata_from_db(f"missing-{uuid.uuid4().hex}")


def test_legacy_pickle_row_is_rejected_not_unpickled(db):
    db_utils, _file_store, _make_index, created = db
    doc_hash = _doc_hash()
    created.append(doc_hash)

    conn = db_utils.get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO documents (doc_hash, source_url, faiss_index, metadata) VALUES (%s, %s, %s, %s);",
                (doc_hash, "https://example.com/legacy.pdf", pickle.dumps({"x": 1}), json.dumps(["legacy"])),
            )
        conn.commit()
    finally:
        conn.close()

    with pytest.raises(ValueError, match="legacy pickle"):
        db_utils.get_document_by_hash(doc_hash)
