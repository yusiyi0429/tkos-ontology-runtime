"""Offline golden tests for world-json-v1 canonicalization (no database)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys

import pytest

from memory_service_runtime.governed import canon

VECTORS = json.loads((Path(__file__).resolve().parents[2] / "docs/contracts/world-json-v1-vectors.json")
                     .read_text(encoding="utf-8"))


@pytest.fixture
def default_integer_digit_limit():
    previous = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    try:
        yield
    finally:
        sys.set_int_max_str_digits(previous)


def test_the_vector_set_has_unique_names_and_at_least_forty_cases():
    assert VECTORS["scheme"] == canon.HASH_SCHEME
    names = [item["name"] for item in VECTORS["vectors"]]
    assert len(names) >= 40 and len(set(names)) == len(names)


@pytest.mark.parametrize("vector", VECTORS["vectors"], ids=lambda vector: vector["name"])
def test_world_json_v1_vectors(vector, default_integer_digit_limit):
    assert ("input" in vector) != ("input_hex" in vector)
    raw = vector["input"].encode("utf-8") if "input" in vector else bytes.fromhex(vector["input_hex"])
    if "reject" in vector:
        error = ValueError if vector["reject"] == "integer-digit-limit" else canon.CanonError
        with pytest.raises(error) as caught:
            canon.load_json_bytes(raw)
        assert type(caught.value) is error
        return
    expected = vector["canonical"].encode("utf-8")
    value = canon.load_json_bytes(raw)
    assert canon.canonicalize(value) == expected
    assert canon.digest(value) == vector["sha256"] == hashlib.sha256(expected).hexdigest()
    assert canon.canonicalize(canon.load_json_bytes(expected)) == expected


def test_integer_serialization_uses_the_same_default_digit_limit(default_integer_digit_limit):
    with pytest.raises(ValueError) as caught:
        canon.canonicalize(10 ** 4300)
    assert type(caught.value) is ValueError


def test_canonicalize_sorts_keys_recursively_and_uses_compact_separators():
    value = {"b": 1, "a": [{"d": True, "c": None}]}
    assert canon.canonicalize(value) == b'{"a":[{"c":null,"d":true}],"b":1}'


def test_canonicalize_does_not_escape_non_ascii():
    assert canon.canonicalize({"k": "中文"}) == '{"k":"中文"}'.encode("utf-8")


def test_digest_golden_vectors():
    assert canon.digest({}) == hashlib.sha256(b"{}").hexdigest()
    assert canon.digest({"a": 1}) == hashlib.sha256(b'{"a":1}').hexdigest()
    assert len(canon.digest({"x": "y"})) == 64


def test_digest_excluding_removes_only_top_level_keys():
    value = {"keep": 1, "canonical_hash": "0" * 64, "nested": {"canonical_hash": "stay"}}
    filtered = {"keep": 1, "nested": {"canonical_hash": "stay"}}
    assert canon.digest_excluding(value, frozenset({"canonical_hash"})) == canon.digest(filtered)


def test_non_finite_numbers_rejected():
    for bad in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(canon.CanonError):
            canon.canonicalize({"n": bad})
    for text in ("NaN", "Infinity", "-Infinity", "1e999"):
        with pytest.raises(canon.CanonError):
            canon.load_json_strict(text)


def test_duplicate_keys_rejected():
    with pytest.raises(canon.CanonError):
        canon.load_json_strict('{"a": 1, "a": 2}')


def test_lone_surrogate_rejected():
    with pytest.raises(canon.CanonError):
        canon.load_json_strict('"\\ud800"')


def test_malformed_json_and_bad_utf8_rejected():
    with pytest.raises(canon.CanonError):
        canon.load_json_strict("{not json")
    with pytest.raises(canon.CanonError):
        canon.load_json_bytes(b"\xff\xfe{}")


def test_non_string_key_rejected():
    with pytest.raises(canon.CanonError):
        canon.canonicalize({1: "x"})
