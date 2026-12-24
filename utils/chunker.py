"""Sentence-aware text chunking with overlap.

Pure standard-library implementation (no import-time NLTK corpus downloads or
network access). Sentence boundaries are detected with a simple regex.
"""
from __future__ import annotations

import re
from typing import List


def _split_sentences(text: str) -> List[str]:
    return [sentence.strip() for sentence in re.split(r"(?<=[.!?])\s+", text) if sentence.strip()]


def chunk_text(text: str, max_words: int = 250, overlap: int = 1) -> List[str]:
    """Split text into overlapping chunks of at most roughly ``max_words`` words.

    Args:
        text: full input text.
        max_words: maximum words per chunk (must be > overlap).
        overlap: number of trailing sentences repeated at the start of the next chunk.

    Returns:
        List of chunk strings (empty list for blank input).
    """
    if max_words <= 0:
        raise ValueError("max_words must be positive")
    if overlap < 0:
        raise ValueError("overlap cannot be negative")
    if max_words <= overlap:
        raise ValueError("max_words must be greater than overlap")

    if not isinstance(text, str) or not text.strip():
        return []

    sentences = _split_sentences(text)
    chunks = []
    current_sentences: List[str] = []
    current_word_count = 0

    for sentence in sentences:
        sentence_word_count = len(sentence.split())
        if current_sentences and current_word_count + sentence_word_count > max_words:
            chunks.append(" ".join(current_sentences).strip())
            current_sentences = current_sentences[-overlap:] if overlap else []
            current_word_count = sum(len(item.split()) for item in current_sentences)

        current_sentences.append(sentence)
        current_word_count += sentence_word_count

    if current_sentences:
        chunks.append(" ".join(current_sentences).strip())

    return chunks
