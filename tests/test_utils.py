"""Tests for chunking, parsing cache, Gemini helpers and repo hygiene."""
import asyncio
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from utils import chunker, embedder, gemini_llm, parser
from utils.chunker import chunk_text


# ----------------------------- chunker -----------------------------

def test_chunk_text_blank_or_non_string_returns_empty():
    assert chunk_text("") == []
    assert chunk_text("   \n\t") == []
    assert chunk_text(None) == []


def test_chunk_text_short_text_is_single_chunk():
    text = "First sentence here. Second sentence here!"
    assert chunk_text(text) == [text]


def test_chunk_text_splits_on_word_limit_with_sentence_overlap():
    sentences = [
        "One two three four.",  # 4 words
        "Five six seven eight.",  # 4 words
        "Nine ten eleven twelve.",  # 4 words
        "Thirteen fourteen fifteen sixteen.",  # 4 words
    ]
    chunks = chunk_text(" ".join(sentences), max_words=8, overlap=1)
    assert chunks == [
        "One two three four. Five six seven eight.",
        "Five six seven eight. Nine ten eleven twelve.",
        "Nine ten eleven twelve. Thirteen fourteen fifteen sixteen.",
    ]


def test_chunk_text_without_overlap_does_not_repeat_sentences():
    chunks = chunk_text(
        "Aaa bbb ccc. Ddd eee fff. Ggg hhh iii.", max_words=4, overlap=0
    )
    assert chunks == ["Aaa bbb ccc.", "Ddd eee fff.", "Ggg hhh iii."]


@pytest.mark.parametrize(
    "kwargs,match",
    [
        ({"max_words": 0}, "positive"),
        ({"max_words": -5}, "positive"),
        ({"overlap": -1}, "negative"),
        ({"max_words": 2, "overlap": 2}, "greater than overlap"),
        ({"max_words": 2, "overlap": 5}, "greater than overlap"),
    ],
)
def test_chunk_text_rejects_invalid_parameters(kwargs, match):
    with pytest.raises(ValueError, match=match):
        chunk_text("Some text.", **kwargs)


# ----------------------------- parser -----------------------------

def test_get_file_hash_matches_hashlib(tmp_path):
    path = tmp_path / "sample.eml"
    path.write_bytes(b"hello world")
    assert parser.get_file_hash(str(path)) == hashlib.sha256(b"hello world").hexdigest()


def test_parse_file_rejects_unsupported_extension(tmp_path):
    path = tmp_path / "script.exe"
    path.write_bytes(b"MZ")
    with pytest.raises(ValueError, match="Unsupported file type"):
        parser.parse_file(str(path))


def test_parse_file_eml_extracts_subject_and_plain_body_and_caches(tmp_path, monkeypatch):
    monkeypatch.setenv("PARSER_CACHE_DIR", str(tmp_path / "cache"))
    eml = tmp_path / "message.eml"
    eml.write_bytes(
        b"From: sender@example.com\r\n"
        b"To: hr@example.com\r\n"
        b"Subject: Policy update\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"\r\n"
        b"The grace period is 30 days.\r\n"
    )

    text = parser.parse_file(str(eml))
    assert text == "Policy update\nThe grace period is 30 days."

    cache_files = list((tmp_path / "cache").glob("*.txt"))
    assert len(cache_files) == 1
    assert cache_files[0].name == f"{parser.get_file_hash(str(eml))}.txt"

    # Second call is served from cache.
    cache_files[0].write_text("cached sentinel", encoding="utf-8")
    assert parser.parse_file(str(eml)) == "cached sentinel"


def test_parse_file_eml_falls_back_to_html_body(tmp_path, monkeypatch):
    monkeypatch.setenv("PARSER_CACHE_DIR", str(tmp_path / "cache"))
    eml = tmp_path / "html.eml"
    eml.write_bytes(
        b"From: sender@example.com\r\n"
        b"Subject: HTML policy\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/html; charset=utf-8\r\n"
        b"\r\n"
        b"<html><body><p>Waiting period</p><p>is four years.</p></body></html>\r\n"
    )
    text = parser.parse_file(str(eml))
    assert "HTML policy" in text
    assert "Waiting period" in text
    assert "is four years." in text


# ----------------------------- gemini_llm -----------------------------

def test_clean_and_parse_response_strips_fences_and_reports_errors():
    assert gemini_llm.clean_and_parse_response('```json\n{"answer": "30 days"}\n```') == {
        "answer": "30 days"
    }
    bad = gemini_llm.clean_and_parse_response("not json")
    assert "error" in bad
    assert bad["raw_response"] == "not json"


def test_build_prompt_uses_only_first_two_chunks_and_chunk_fields():
    chunks = [
        {"text": "first clause"},
        {"content": "second clause"},
        {"text": "third clause should be ignored"},
    ]
    prompt = gemini_llm.build_prompt("What is covered?", chunks)
    assert "first clause" in prompt
    assert "second clause" in prompt
    assert "third clause should be ignored" not in prompt
    assert "Q: What is covered?" in prompt


def test_answer_question_without_key_raises_configuration_error(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(gemini_llm.LLMConfigurationError, match="GEMINI_API_KEY"):
        asyncio.run(gemini_llm.answer_question("q", ["ctx"]))


class _FakeGeminiModel:
    def __init__(self, model, recorded):
        recorded["model"] = model
        self._recorded = recorded

    async def generate_content_async(self, prompt):
        self._recorded["prompt"] = prompt
        return SimpleNamespace(text=" 30 days ")


def _fake_genai_factory(recorded):
    return SimpleNamespace(
        configure=lambda api_key: recorded.setdefault("api_key", api_key),
        GenerativeModel=lambda model: _FakeGeminiModel(model, recorded),
    )


def test_answer_question_calls_gemini_with_configured_model(monkeypatch):
    recorded = {}
    monkeypatch.setitem(sys.modules, "google.generativeai", _fake_genai_factory(recorded))
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-test-key")
    monkeypatch.setenv("GEMINI_MODEL", "gemini-test-model")

    result = asyncio.run(gemini_llm.answer_question("Grace period?", [{"text": "30 days"}]))
    assert result == "30 days"
    assert recorded == {
        "api_key": "dummy-test-key",
        "model": "gemini-test-model",
        "prompt": gemini_llm.build_prompt("Grace period?", [{"text": "30 days"}]),
    }


# ----------------------------- embedder -----------------------------

def test_embedder_requires_api_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(embedder.EmbeddingConfigurationError, match="GEMINI_API_KEY"):
        embedder.get_embedding("text")
    with pytest.raises(embedder.EmbeddingConfigurationError, match="GEMINI_API_KEY"):
        embedder.get_embeddings_for_chunks(["a", "b"])
    assert embedder.get_embeddings_for_chunks([]) == []


def test_embedder_uses_gemini_module_and_preserves_chunk_order(monkeypatch):
    recorded = {"calls": [], "configured": []}

    def fake_embed_content(model, content, task_type):
        recorded["calls"].append((model, content, task_type))
        return {"embedding": [float(len(content)), float(ord(content[0]))]}

    fake_genai = SimpleNamespace(
        configure=lambda api_key: recorded["configured"].append(api_key),
        embed_content=fake_embed_content,
    )
    monkeypatch.setitem(sys.modules, "google.generativeai", fake_genai)
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-test-key")
    monkeypatch.delenv("GEMINI_EMBED_MODEL", raising=False)

    vector = embedder.get_embedding("abc")
    assert isinstance(vector, np.ndarray)
    assert vector.dtype == np.float32
    assert vector.tolist() == [3.0, float(ord("a"))]

    vectors = embedder.get_embeddings_for_chunks(["a", "bb", "ccc"], max_workers=2)
    assert [v.tolist() for v in vectors] == [[1.0, 97.0], [2.0, 98.0], [3.0, 99.0]]
    assert recorded["configured"] == ["dummy-test-key", "dummy-test-key"]
    assert recorded["calls"][0] == ("models/embedding-001", "abc", "retrieval_document")


# ----------------------------- hygiene -----------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_source_has_no_hardcoded_windows_user_paths_or_pickle_usage():
    offenders = []
    for path in list((REPO_ROOT / "api").glob("*.py")) + list((REPO_ROOT / "utils").glob("*.py")) + [REPO_ROOT / "main.py"]:
        text = path.read_text(encoding="utf-8")
        if "C:/Users/" in text or "C:\\Users\\" in text:
            offenders.append(f"{path.name}: hardcoded user path")
        if "import pickle" in text or "pickle.loads" in text or "pickle.dumps" in text:
            offenders.append(f"{path.name}: pickle usage")
    assert offenders == []


def test_requirements_is_utf8_and_free_of_windows_paths():
    text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "C:/Users" not in text and "C:\\Users" not in text
    assert "\x00" not in text
