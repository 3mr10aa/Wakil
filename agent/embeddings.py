"""Embeddings for semantic memory v2.

Primary: Ollama nomic-embed-text (local, no key). Fallback: deterministic
hashing embedder (bag-of-words + character trigrams) so hybrid search
still works offline / before the model is pulled. The fallback is weaker
than a real model and is labelled as such in health checks.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import urllib.request

DIM = 256
_TOKEN = re.compile(r"[\w\u0600-\u06FF]+", re.UNICODE)


def _features(text: str) -> list[str]:
    words = _TOKEN.findall((text or "").lower())
    feats = list(words)
    for w in words:
        padded = f"#{w}#"
        feats += [padded[i:i + 3] for i in range(len(padded) - 2)]
    return feats


class HashEmbedder:
    name = "hash-fallback"
    configured_name = "hash-fallback"
    verified = True
    last_fallback = False

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * DIM
        for feat in _features(text):
            digest = hashlib.sha256(feat.encode("utf-8")).digest()
            idx = int.from_bytes(digest[:2], "little") % DIM
            vec[idx] += 1.0 if digest[2] % 2 else -1.0
        return normalize(vec)


class OllamaEmbedder:
    def __init__(self, base_url: str = "http://localhost:11434",
                 model: str = "nomic-embed-text", timeout: float = 20.0,
                 transport=None):
        self.base_url = base_url.rstrip("/").removesuffix("/v1")
        # عنوان التضمين جزء من قرار الخروج: لو مش محلي، نص الحقيقة بيطلع بره
        # الجهاز. السياسة بتحتاج تعرف ده.
        from urllib.parse import urlparse as _up
        self.host = (_up(self.base_url).hostname or "").lower()
        self.model = model
        self.timeout = timeout
        self.transport = transport
        self.configured_name = f"ollama:{model}"
        self._fallback = HashEmbedder()
        self.last_fallback = False
        # Not "active" until a real embedding request succeeds (§5.3).
        self.verified = False

    @property
    def name(self) -> str:
        """Effective embedder identity for labelling stored vectors.

        After a failed Ollama request the vectors actually produced are
        hash vectors, so they are labelled ``hash-fallback`` — never with
        the Ollama model name. Before the first success the model is
        reported as unverified rather than active.
        """
        if self.last_fallback:
            return "hash-fallback"
        if not self.verified:
            return f"{self.configured_name} (unverified)"
        return self.configured_name

    def embed(self, text: str) -> list[float]:
        try:
            if self.transport is not None:
                vec = self.transport(text)
            else:
                req = urllib.request.Request(
                    f"{self.base_url}/api/embeddings",
                    data=json.dumps({"model": self.model, "prompt": text}).encode(),
                    headers={"Content-Type": "application/json"}, method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    vec = json.loads(resp.read().decode())["embedding"]
            vec = [float(x) for x in vec]
            if not vec or not all(math.isfinite(x) for x in vec):
                raise ValueError("embedding غير صالح")
            self.last_fallback = False
            self.verified = True
            return normalize(vec)
        except Exception:
            self.last_fallback = True
            return self._fallback.embed(text)


def normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity; vectors of different dimensions are never
    compared (they come from different models/spaces) and score 0 (§5.3)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    if not all(math.isfinite(x) for x in a) or not all(
            math.isfinite(x) for x in b):
        return 0.0
    return sum(a[i] * b[i] for i in range(len(a)))


def pack(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack(blob: bytes | None) -> list[float]:
    if not blob or len(blob) % 4:
        return []
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))
