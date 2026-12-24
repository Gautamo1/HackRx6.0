"""Gemini answer generation.

Keys and model names come from the environment only (``GEMINI_API_KEY``,
optional ``GEMINI_MODEL``); the hardcoded absolute developer machine ``.env``
path and import-time credential check were removed so the app and tests can
import this module without credentials. Calling ``answer_question`` without a
key raises ``LLMConfigurationError``.
"""
from __future__ import annotations

import json
import os
import re

DEFAULT_MODEL = "gemini-2.5-flash"
MAX_CONTEXT_CHUNKS = 2


class LLMConfigurationError(RuntimeError):
    """Raised when the server has no Gemini API key configured."""


def get_model_name() -> str:
    return os.getenv("GEMINI_MODEL", DEFAULT_MODEL)


def clean_and_parse_response(response_text: str) -> dict:
    """Strip Markdown-style code fences and parse JSON, returning errors safely."""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", response_text.strip(), flags=re.MULTILINE)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        return {
            "error": f"Failed to parse Gemini response: {str(e)}",
            "raw_response": response_text,
        }


def _chunk_text(chunk) -> str:
    if isinstance(chunk, dict):
        return chunk.get("text") or chunk.get("content") or chunk.get("chunk") or ""
    return str(chunk)


def build_prompt(query: str, context_chunks: list) -> str:
    context = "\n".join(_chunk_text(chunk) for chunk in context_chunks[:MAX_CONTEXT_CHUNKS])
    return f"""
Answer the question using only the following context. Limit to 20 words. Do not explain.

Context:
{context}

Q: {query}
""".strip()


async def answer_question(query: str, context_chunks: list) -> str:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise LLMConfigurationError("GEMINI_API_KEY is not configured on the server")

    import google.generativeai as genai

    genai.configure(api_key=api_key)
    model = genai.GenerativeModel(get_model_name())
    response = await model.generate_content_async(build_prompt(query, context_chunks))
    return (getattr(response, "text", "") or "").strip()
