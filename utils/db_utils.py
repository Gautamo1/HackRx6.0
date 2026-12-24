# PostgreSQL persistence for parsed documents, chunks and FAISS indexes.
#
# FAISS indexes are serialized with ``faiss.serialize_index`` and metadata is
# stored as JSON; ``pickle`` is never used (see ``utils/storage_codec.py``).
from __future__ import annotations

import os
from typing import Any, Dict, Optional

import psycopg2
from dotenv import load_dotenv
from psycopg2.extras import RealDictCursor

from utils.storage_codec import (
    decode_metadata,
    deserialize_index,
    encode_metadata,
    serialize_index,
)

load_dotenv()


def get_connection():
    """Establish a PostgreSQL database connection.

    ``DATABASE_URL`` takes precedence; otherwise ``DB_HOST``/``DB_PORT``/
    ``DB_NAME``/``DB_USER``/``DB_PASS`` are used. Credentials come only from
    the environment (never from hardcoded defaults).
    """
    db_url = os.getenv("DATABASE_URL")
    if db_url:
        return psycopg2.connect(db_url)
    return psycopg2.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        dbname=os.getenv("DB_NAME"),
        user=os.getenv("DB_USER"),
        password=os.getenv("DB_PASS"),
    )


def init_db() -> None:
    """Create the documents table if it doesn't exist."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS documents (
                    doc_hash TEXT PRIMARY KEY,
                    source_url TEXT,
                    faiss_index BYTEA,
                    metadata JSONB,
                    uploaded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
        conn.commit()
    finally:
        conn.close()


def insert_document(
    doc_hash: str, source_url: str, faiss_index_obj: Any, metadata_obj: Any
) -> None:
    """Insert a new document record if not already present."""
    faiss_bytes = serialize_index(faiss_index_obj)
    metadata_json = encode_metadata(metadata_obj)

    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO documents (doc_hash, source_url, faiss_index, metadata)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (doc_hash) DO NOTHING;
                """,
                (doc_hash, source_url, faiss_bytes, metadata_json),
            )
        conn.commit()
    finally:
        conn.close()


def get_document_by_hash(doc_hash: str) -> Optional[Dict]:
    """Retrieve a document record by its hash, deserializing stored data."""
    conn = get_connection()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM documents WHERE doc_hash = %s;", (doc_hash,))
            result = cur.fetchone()
    finally:
        conn.close()

    if result:
        if result.get("faiss_index") is not None:
            result["faiss_index"] = deserialize_index(result["faiss_index"])
        if result.get("metadata") is not None:
            result["metadata"] = decode_metadata(result["metadata"])
    return result
