"""Gemini embedding helpers.

Configuration comes only from the process environment (``GEMINI_API_KEY``,
optional ``GEMINI_EMBED_MODEL``); the previous hardcoded absolute developer
machine ``.env`` path is gone. ``google.generativeai`` is imported lazily
so the module can be imported (and its error paths tested) without the SDK.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from functools import partial

import numpy as np

DEFAULT_EMBED_MODEL = "models/embedding-001"


class EmbeddingConfigurationError(RuntimeError):
    """Raised when the server has no Gemini API key configured."""


def get_embed_model() -> str:
    return os.getenv("GEMINI_EMBED_MODEL", DEFAULT_EMBED_MODEL)


def _configure():
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise EmbeddingConfigurationError("GEMINI_API_KEY is not configured on the server")
    import google.generativeai as genai

    genai.configure(api_key=api_key)
    return genai


def _embed(genai, text: str) -> np.ndarray:
    response = genai.embed_content(
        model=get_embed_model(),
        content=text,
        task_type="retrieval_document",
    )
    return np.array(response["embedding"], dtype=np.float32)


def get_embedding(text: str) -> np.ndarray:
    return _embed(_configure(), text)


def get_embeddings_for_chunks(chunks: list, max_workers: int = 8) -> list:
    """Embed chunks concurrently; raises immediately if chunks is empty."""
    chunks = list(chunks)
    if not chunks:
        return []
    genai = _configure()
    worker = partial(_embed, genai)
    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(chunks)))) as executor:
        return list(executor.map(worker, chunks))
