"""Embeddings for answer memory, independent of the chat provider (design §6.2).

`local/<sentence-transformers model>` runs on this machine (install: `uv sync --extra embeddings`).
`hash/<dim>` is a deterministic, dependency-free embedder for tests and offline development only:
it matches identical wording, not meaning.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Sequence
from typing import Protocol

from jobagent.config import ConfigError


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
    if kind == "local" and name:
        return SentenceTransformerEmbedder(name)
    if kind == "hash":
        return HashEmbedder(int(name or 256))
    raise ConfigError(f"Unknown JOBAGENT_EMBEDDINGS value {spec!r}; use 'local/<model>' or 'hash/<dim>'.")
