"""Embeddings for answer memory, independent of the chat provider (design §6.2).

`onnx/<model>` runs the model's ONNX export with ONNX Runtime (the default; `uv sync --extra embeddings`). Same
weights and pooling as sentence-transformers, without PyTorch (docs/workflow/19-image-size-plan.md).
`local/<sentence-transformers model>` runs it with sentence-transformers and PyTorch, where those are installed.
`hash/<dim>` is a deterministic, dependency-free embedder for tests and offline development only:
it matches identical wording, not meaning.
"""

from __future__ import annotations

import hashlib
import importlib.util
import logging
import math
import re
from collections.abc import Sequence
from typing import Protocol

from jobagent.config import ConfigError

log = logging.getLogger(__name__)


class Embedder(Protocol):
    model: str

    def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class SentenceTransformerEmbedder:
    def __init__(self, model_name: str):
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:  # optional dependency
            raise ConfigError("Local embeddings need the optional extra: run `uv sync --extra embeddings`.") from exc
        self.model = f"local/{model_name}"
        self._st = SentenceTransformer(model_name)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._st.encode(list(texts), normalize_embeddings=True)]


# Model revisions the ONNX embedder downloads, so the file can't change under you. Others use "main".
REVISIONS = {"BAAI/bge-small-en-v1.5": "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a"}


class OnnxEmbedder:
    """A BERT-style embedding model from its Hugging Face repository's `onnx/model.onnx`, on ONNX Runtime.

    Matches `SentenceTransformer(model).encode(texts, normalize_embeddings=True)` for CLS-pooled models such as
    bge: tokenizer.json for the input (truncated to the model's maximum), the first token's vector, normalized."""

    BATCH = 32

    def __init__(self, model_name: str, max_length: int = 512):
        try:
            import numpy as np
            import onnxruntime as ort
            from huggingface_hub import hf_hub_download
            from tokenizers import Tokenizer
        except ImportError as exc:  # optional dependency
            raise ConfigError("Local embeddings need the optional extra: run `uv sync --extra embeddings`.") from exc
        self.model = f"onnx/{model_name}"
        rev = REVISIONS.get(model_name, "main")
        onnx_path = hf_hub_download(model_name, "onnx/model.onnx", revision=rev)
        self._tok = Tokenizer.from_file(hf_hub_download(model_name, "tokenizer.json", revision=rev))
        self._tok.enable_truncation(max_length)
        self._tok.enable_padding()
        opts = ort.SessionOptions()
        opts.log_severity_level = 3  # errors only
        self._session = ort.InferenceSession(onnx_path, opts, providers=["CPUExecutionProvider"])
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._np = np

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        np = self._np
        out: list[list[float]] = []
        texts = list(texts)
        for start in range(0, len(texts), self.BATCH):
            enc = self._tok.encode_batch(texts[start : start + self.BATCH])
            feed = {
                "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
            }
            hidden = self._session.run(None, {k: v for k, v in feed.items() if k in self._inputs})[0]
            cls = hidden[:, 0, :]
            cls = cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-12)
            out.extend(list(map(float, v)) for v in cls)
        return out


class HashEmbedder:
    """Bag-of-words feature hashing. For tests and offline development, not production."""

    def __init__(self, dim: int = 256):
        self.model = f"hash/{dim}"
        self.dim = dim

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        out = []
        for text in texts:
            v = [0.0] * self.dim
            for tok in re.findall(r"[a-z0-9]+", text.lower()):
                h = int.from_bytes(hashlib.md5(tok.encode()).digest()[:4], "big")
                v[h % self.dim] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


def make_embedder(spec: str) -> Embedder:
    kind, _, name = spec.partition("/")
    if kind == "onnx" and name:
        return OnnxEmbedder(name)
    if kind == "local" and name:
        if importlib.util.find_spec("sentence_transformers") is None and importlib.util.find_spec("onnxruntime"):
            # The image ships ONNX Runtime only: same model and vectors (checked to a cosine of 0.9999999),
            # stored under the onnx/ name, so saved answers are embedded again once, locally.
            log.info("sentence-transformers isn't installed; running %s on ONNX Runtime", name)
            return OnnxEmbedder(name)
        return SentenceTransformerEmbedder(name)
    if kind == "hash":
        return HashEmbedder(int(name or 256))
    raise ConfigError(
        f"Unknown JOBAGENT_EMBEDDINGS value {spec!r}; use 'onnx/<model>', 'local/<model>' or 'hash/<dim>'."
    )
