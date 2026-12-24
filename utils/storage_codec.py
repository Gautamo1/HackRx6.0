"""Safe serialization helpers for FAISS indexes and chunk metadata.

Replaces ``pickle`` for database BLOBs: pickle deserialization of database
content is an arbitrary-code-execution risk if the DB is tampered with or
written through another path. FAISS's own byte serialization is used for
indexes and JSON for metadata.

FAISS is imported lazily so the codec can be unit-tested without faiss-cpu.
Legacy rows written with ``pickle`` are detected and rejected explicitly; they
must be re-ingested (the previous API is intentionally not supported).
"""
from __future__ import annotations

import json
from typing import Any

# Pickle protocol 2..5 streams start with PROTO (0x80) followed by the protocol byte.
_PICKLE_PREFIXES = (b"\x80\x02", b"\x80\x03", b"\x80\x04", b"\x80\x05")


def looks_like_pickle(blob: bytes | bytearray | memoryview) -> bool:
    return bytes(blob[:2]) in _PICKLE_PREFIXES


def serialize_index(index: Any) -> bytes:
    """Serialize a FAISS index to bytes using ``faiss.serialize_index``."""
    import faiss

    arr = faiss.serialize_index(index)
    return bytes(memoryview(arr).cast("B"))


def deserialize_index(blob: bytes | bytearray | memoryview):
    """Rebuild a FAISS index from bytes produced by ``serialize_index``."""
    import faiss
    import numpy as np

    if not isinstance(blob, (bytes, bytearray, memoryview)) or len(blob) == 0:
        raise ValueError("Invalid FAISS index payload")
    raw = bytes(blob)
    if looks_like_pickle(raw):
        raise ValueError(
            "Refusing to deserialize a legacy pickle-encoded FAISS index; "
            "re-ingest the document to store a safe FAISS-serialized index"
        )
    try:
        arr = np.frombuffer(raw, dtype=np.uint8)
        return faiss.deserialize_index(arr)
    except Exception as exc:
        # Covers corrupt payloads and legacy pickle protocols 0/1 (which have
        # no fixed PROTO prefix) -> a clean ValueError the API maps to a 4xx
        # re-ingest response instead of an uncaught 500.
        raise ValueError(
            "Invalid or legacy FAISS index payload; re-ingest the document"
        ) from exc


def encode_metadata(chunks: Any) -> str:
    """Encode chunk metadata as JSON (must be a list)."""
    if not isinstance(chunks, list):
        raise ValueError("Chunk metadata must be a list")
    return json.dumps(chunks, ensure_ascii=False, allow_nan=False)


def decode_metadata(raw: Any) -> list:
    """Decode metadata that may arrive as JSON text or already-parsed JSONB."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, memoryview):
        raw = raw.tobytes()
    if isinstance(raw, (bytes, bytearray)):
        raw = bytes(raw).decode("utf-8")
    if not isinstance(raw, str):
        raise ValueError("Invalid chunk metadata payload")
    data = json.loads(raw)
    if not isinstance(data, list):
        raise ValueError("Chunk metadata must decode to a list")
    return data
