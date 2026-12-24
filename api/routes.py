"""Query API: download a document, index it (FAISS + PostgreSQL), answer questions."""
from __future__ import annotations

import asyncio
from typing import List

import faiss
import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from utils.auth import authorization_fingerprint, verify_token
from utils.chunker import chunk_text
from utils.db_utils import get_document_by_hash
from utils.downloader import DownloadError, download_file_from_url
from utils.embedder import EmbeddingConfigurationError, get_embeddings_for_chunks
from utils.file_store import save_faiss_index_and_metadata_to_db
from utils.gemini_llm import LLMConfigurationError, answer_question
from utils.parser import parse_file
from utils.rate_limit import build_limiter_from_env
from utils.searcher import semantic_search_in_memory
from utils.utils import get_file_hash

router = APIRouter()

# Per-token sliding-window limiter (read from RATE_LIMIT_* at import time).
# Exposed as a module attribute so tests can substitute a deterministic limiter.
limiter = build_limiter_from_env()

MAX_QUESTIONS = 50
MAX_DOCUMENT_URL_LENGTH = 4096


class HackRxInput(BaseModel):
    documents: str = Field(..., min_length=1, max_length=MAX_DOCUMENT_URL_LENGTH)
    questions: List[str] = Field(..., min_length=1, max_length=MAX_QUESTIONS)

    @field_validator("documents")
    @classmethod
    def _documents_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("documents must not be blank")
        return cleaned

    @field_validator("questions")
    @classmethod
    def _questions_not_blank(cls, values: List[str]) -> List[str]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned):
            raise ValueError("questions must not contain empty entries")
        return cleaned


class HackRxResponse(BaseModel):
    answers: List[str]


def _rate_limit_key(request: Request) -> str:
    """Key limit buckets by a normalized hash of the bearer token, never raw."""
    return authorization_fingerprint(request.headers.get("authorization"))


@router.post("/run", response_model=HackRxResponse, dependencies=[Depends(verify_token)])
async def run_endpoint(payload: HackRxInput, request: Request):
    decision = limiter.check(_rate_limit_key(request))
    if not decision.allowed:
        raise HTTPException(
            status_code=429,
            detail="Rate limit exceeded; retry later",
            headers={"Retry-After": str(decision.retry_after)},
        )

    try:
        file_path = download_file_from_url(payload.documents)
    except DownloadError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    doc_hash = get_file_hash(file_path)
    try:
        doc_record = get_document_by_hash(doc_hash)
        if doc_record and doc_record.get("faiss_index") is not None and doc_record.get("metadata"):
            # Already deserialized by get_document_by_hash (FAISS bytes + JSON).
            index, chunks = doc_record["faiss_index"], doc_record["metadata"]
        else:
            text = parse_file(file_path)
            chunks = chunk_text(text)
            if not chunks:
                raise HTTPException(
                    status_code=422,
                    detail="No text could be extracted from the document",
                )
            embeddings = get_embeddings_for_chunks(chunks)
            if not embeddings:
                raise HTTPException(
                    status_code=422,
                    detail="Embedding the document produced no vectors",
                )
            index = faiss.IndexFlatL2(len(embeddings[0]))
            index.add(np.array(embeddings, dtype=np.float32))
            save_faiss_index_and_metadata_to_db(doc_hash, payload.documents, index, chunks)
    except EmbeddingConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        # Includes unsupported/legacy (pickle) stored payloads -> re-ingest needed.
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    async def process_question(question: str) -> str:
        top_chunks = semantic_search_in_memory(question, index, chunks)
        return await answer_question(question, top_chunks)

    try:
        answers = await asyncio.gather(*(process_question(q) for q in payload.questions))
    except LLMConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    return HackRxResponse(answers=list(answers))
