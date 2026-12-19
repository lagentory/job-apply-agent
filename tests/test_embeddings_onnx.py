"""The ONNX embedder (docs/workflow/19-image-size-plan.md): same vectors as sentence-transformers, no PyTorch."""

from __future__ import annotations

import importlib.util
import math

import pytest

from jobagent.llm import embeddings

MODEL = "BAAI/bge-small-en-v1.5"
TEXTS = [
    "Are you legally authorized to work in Canada?",
    "Will you now or in the future require visa sponsorship?",
    "Café résumé, “smart quotes”",
    " ".join(["Describe a data platform you designed end to end."] * 80),  # past the 512-token limit
]


def _cached() -> bool:
    """Both model files already downloaded: these tests never download (CI has no model cache)."""
    try:
        from huggingface_hub import try_to_load_from_cache
    except ImportError:
        return False
    rev = embeddings.REVISIONS[MODEL]
    return all(
        isinstance(try_to_load_from_cache(MODEL, f, revision=rev), str) for f in ("onnx/model.onnx", "tokenizer.json")
    )


needs_onnx = pytest.mark.skipif(
    importlib.util.find_spec("onnxruntime") is None or not _cached(), reason="needs onnxruntime and the cached model"
)


@needs_onnx
def test_onnx_vectors_are_normalized_and_named():
    e = embeddings.make_embedder(f"onnx/{MODEL}")
    vecs = e.embed(TEXTS)
    assert e.model == f"onnx/{MODEL}" and len(vecs) == len(TEXTS) and len(vecs[0]) == 384
    assert all(abs(math.sqrt(sum(x * x for x in v)) - 1) < 1e-5 for v in vecs)


@needs_onnx
@pytest.mark.skipif(importlib.util.find_spec("sentence_transformers") is None, reason="needs embeddings-torch")
def test_onnx_matches_sentence_transformers():
    a = embeddings.SentenceTransformerEmbedder(MODEL).embed(TEXTS)
    b = embeddings.OnnxEmbedder(MODEL).embed(TEXTS)
    assert min(sum(x * y for x, y in zip(u, v, strict=True)) for u, v in zip(a, b, strict=True)) > 0.9999


def test_local_falls_back_to_onnx_without_sentence_transformers(monkeypatch):
    real = importlib.util.find_spec
    fake = {"sentence_transformers": None, "onnxruntime": object()}
    monkeypatch.setattr(embeddings.importlib.util, "find_spec", lambda name, *a: fake.get(name, real(name)))
    made = []
    monkeypatch.setattr(embeddings, "OnnxEmbedder", lambda name: made.append(name) or "onnx-embedder")
    assert embeddings.make_embedder(f"local/{MODEL}") == "onnx-embedder" and made == [MODEL]


def test_default_is_onnx():
    from jobagent.config import LLMSettings

    assert LLMSettings.model_fields["embeddings"].default == f"onnx/{MODEL}"
