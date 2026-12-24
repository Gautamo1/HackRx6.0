# High-level document store: save/load a FAISS index + its chunk metadata.
#
# Replaces ``pickle`` BLOBs with FAISS byte serialization and JSON metadata.
from __future__ import annotations

import psycopg2
from psycopg2.extras import RealDictCursor

from utils.db_utils import get_connection
from utils.storage_codec import (
    decode_metadata,
    deserialize_index,
    encode_metadata,
    serialize_index,
)


def save_faiss_index_and_metadata_to_db(doc_hash, source_url, index, metadata) -> None:
    """Store a FAISS index (serialized bytes) and chunk metadata (JSON)."""
    faiss_bytes = serialize_index(index)
    metadata_json = encode_metadata(metadata)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO documents (doc_hash, source_url, faiss_index, metadata)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (doc_hash) DO UPDATE
                SET source_url = EXCLUDED.source_url,
                    faiss_index = EXCLUDED.faiss_index,
                    metadata = EXCLUDED.metadata;
                """,
                (doc_hash, source_url, psycopg2.Binary(faiss_bytes), metadata_json),
            )
        conn.commit()
    finally:
        conn.close()


def load_faiss_index_and_metadata_from_db(doc_hash):
    """Retrieve and deserialize a FAISS index and its chunk metadata."""
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT faiss_index, metadata FROM documents WHERE doc_hash = %s;",
                (doc_hash,),
            )
            result = cur.fetchone()
    finally:
        conn.close()

    if result is None:
        raise ValueError(f"No document found with hash: {doc_hash}")
    if result.get("faiss_index") is None:
        raise ValueError(f"Document has no stored FAISS index: {doc_hash}")

    index = deserialize_index(result["faiss_index"])
    chunks = decode_metadata(result["metadata"])
    return index, chunks
