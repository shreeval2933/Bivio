"""Text -> vector. Two interchangeable backends behind one interface.

- FastEmbedEmbedder: BAAI/bge-small-en-v1.5 through ONNX Runtime. Runs locally
  on CPU (no API key, no per-call cost, résumé text never leaves the server).
- HashingEmbedder: deterministic bag-of-words hashing. No download; used by unit
  tests and as a "keywords only" baseline in the eval.

All vectors are L2-normalised, so cosine similarity == dot product.
"""
from __future__ import annotations

import hashlib
import re
import threading
from typing import Protocol

import numpy as np


class Embedder(Protocol):
    name: str
    dim: int

    def embed(self, texts: list[str]) -> list[np.ndarray]: ...


def _normalize(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return (v / n).astype(np.float32) if n > 0 else v.astype(np.float32)


class HashingEmbedder:
    dim = 384
    _token = re.compile(r"[a-z0-9+#.]+")

    def __init__(self) -> None:
        self.name = f"hashing-bow-{self.dim}"

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        out = []
        for text in texts:
            v = np.zeros(self.dim, dtype=np.float32)
            for tok in self._token.findall(text.lower()):
                h = int.from_bytes(hashlib.md5(tok.encode()).digest()[:4], "little")
                v[h % self.dim] += 1.0 if (h >> 31) & 1 else -1.0
            out.append(_normalize(v))
        return out


class FastEmbedEmbedder:
    def __init__(self, model_name: str) -> None:
        from fastembed import TextEmbedding  # imported lazily: heavy, downloads on first use

        self.name = model_name
        self._model = TextEmbedding(model_name=model_name)
        self.dim = len(next(iter(self._model.embed(["dimension probe"]))))
        self._lock = threading.Lock()   # ONNX session shared by worker + API threads

    def embed(self, texts: list[str]) -> list[np.ndarray]:
        if not texts:
            return []
        with self._lock:
            return [_normalize(np.asarray(v)) for v in self._model.embed(texts, batch_size=32)]


_instance: Embedder | None = None
_instance_lock = threading.Lock()


def get_embedder() -> Embedder:
    global _instance
    with _instance_lock:
        if _instance is None:
            from app.config import get_settings

            s = get_settings()
            _instance = (
                FastEmbedEmbedder(s.embedding_model) if s.embedding_backend == "fastembed" else HashingEmbedder()
            )
        return _instance


def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.dot(a, b))
