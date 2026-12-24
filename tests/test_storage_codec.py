"""Tests for safe FAISS/JSON storage codecs (replaces pickle)."""
import numpy as np
import pytest

from utils.storage_codec import (
    decode_metadata,
    deserialize_index,
    encode_metadata,
    looks_like_pickle,
    serialize_index,
)


def _make_index():
    import faiss

    index = faiss.IndexFlatL2(4)
    vectors = np.array(
        [[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, 0], [0.9, 0.1, 0, 0]], dtype=np.float32
    )
    index.add(vectors)
    return index, vectors


def test_faiss_index_roundtrip_preserves_search_results():
    index, vectors = _make_index()
    blob = serialize_index(index)

    assert isinstance(blob, bytes) and len(blob) > 0
    assert not looks_like_pickle(blob)

    restored = deserialize_index(blob)
    query = np.array([[1, 0, 0, 0]], dtype=np.float32)
    expected_d, expected_i = index.search(query, 3)
    actual_d, actual_i = restored.search(query, 3)
    np.testing.assert_allclose(actual_d, expected_d)
    np.testing.assert_array_equal(actual_i, expected_i)
    assert restored.ntotal == 4


@pytest.mark.parametrize("protocol", [2, 3, 4, 5])
def test_deserialize_rejects_legacy_pickle_payloads_without_unpickling(protocol):
    blob = bytes([0x80, protocol]) + b"\x00" * 10
    assert looks_like_pickle(blob) is True
    with pytest.raises(ValueError, match="re-ingest"):
        deserialize_index(blob)


@pytest.mark.parametrize("protocol", [0, 1])
def test_deserialize_maps_legacy_pickle_protocol_0_and_1_to_value_error(protocol):
    import pickle

    # Protocols 0/1 have no PROTO prefix, so FAISS rejects them itself; the
    # codec must translate that into ValueError (422 + re-ingest) not a 500.
    blob = pickle.dumps({"index": [1, 2, 3]}, protocol=protocol)
    assert looks_like_pickle(blob) is False
    with pytest.raises(ValueError, match="re-ingest"):
        deserialize_index(blob)


@pytest.mark.parametrize("payload", [b"", bytearray(), memoryview(b""), "text", None, 123])
def test_deserialize_rejects_invalid_payload_types(payload):
    with pytest.raises(ValueError, match="Invalid FAISS index payload"):
        deserialize_index(payload)


def test_deserialize_rejects_non_index_bytes():
    with pytest.raises(ValueError, match="re-ingest"):
        deserialize_index(b"definitely not a faiss index")


def test_metadata_roundtrip_handles_strings_dicts_and_unicode():
    chunks = [
        "The grace period is 30 days.",
        {"text": "Café clause – 20 words", "page": 2},
        "多语言文本",
    ]
    encoded = encode_metadata(chunks)
    assert isinstance(encoded, str) and encoded[0] == "["
    assert decode_metadata(encoded) == chunks
    assert decode_metadata(encoded.encode("utf-8")) == chunks
    assert decode_metadata(memoryview(encoded.encode("utf-8"))) == chunks
    assert decode_metadata(chunks) == chunks


@pytest.mark.parametrize("bad", ["not json", "{}", '"text"', "123", '{"a": 1}', "", b"\xff"])
def test_decode_metadata_rejects_invalid_payloads(bad):
    with pytest.raises(ValueError):
        decode_metadata(bad)


@pytest.mark.parametrize("bad", [None, 123, "text", {"text": "x"}])
def test_encode_metadata_requires_list(bad):
    with pytest.raises(ValueError, match="list"):
        encode_metadata(bad)


def test_encode_metadata_rejects_non_finite_values():
    with pytest.raises(ValueError):
        encode_metadata([float("nan")])
