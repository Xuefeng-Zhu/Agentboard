"""Pluggable text embedders for semantic decision recall in AgentBoard.

Default: deterministic, offline HashEmbedder (256-dim L2-normalized hashed bag
of word unigrams, word bigrams, and character n-grams) requiring no API key.

Optional: OpenAICompatEmbedder enabled automatically when AGENTBOARD_EMBED_URL,
AGENTBOARD_EMBED_MODEL, and AGENTBOARD_EMBED_KEY are set in the environment.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import urllib.request
from abc import ABC, abstractmethod
from typing import Iterable

DEFAULT_HASH_DIMENSIONS = 256

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_CAMEL_RE = re.compile(r"([a-z])([A-Z])")

_STOP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "could",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "how",
        "i",
        "if",
        "is",
        "it",
        "its",
        "may",
        "might",
        "of",
        "on",
        "or",
        "our",
        "should",
        "that",
        "the",
        "their",
        "them",
        "these",
        "they",
        "this",
        "to",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
    }
)


def decision_embedding_text(summary: str, rationale: str) -> str:
    """Build canonical text for embedding a Decision node."""
    parts = [p.strip() for p in (summary, rationale) if p and p.strip()]
    return "\n".join(parts)


def _light_stem(token: str) -> str:
    """Lightweight deterministic English suffix normalizer for technical words."""
    if len(token) <= 3:
        return token
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("ing") and len(token) > 5:
        base = token[:-3]
        if base.endswith(("ch", "sh", "c", "g", "v", "s", "z", "t", "d", "r", "l")):
            return base
        return base
    if token.endswith("ed") and len(token) > 4:
        return token[:-2]
    if token.endswith("es") and len(token) > 4 and token[-3] in ("s", "x", "z", "h"):
        return token[:-2]
    if token.endswith("s") and not token.endswith("ss") and len(token) > 3:
        return token[:-1]
    return token


def _l2_normalize(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm <= 0.0:
        # Relate rejects all-zero vectors in cosine similarity; return a deterministic unit vector.
        out = [0.0] * len(vec)
        if out:
            out[0] = 1.0
        return out
    return [x / norm for x in vec]


def cosine_similarity_01(a: Iterable[float], b: Iterable[float]) -> float:
    """Cosine similarity mapped to [0, 1] matching Relate's vector.similarity.cosine."""
    av = list(a)
    bv = list(b)
    if len(av) != len(bv) or not av:
        return 0.0
    dot = sum(x * y for x, y in zip(av, bv))
    na = math.sqrt(sum(x * x for x in av))
    nb = math.sqrt(sum(y * y for y in bv))
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    cos = max(-1.0, min(1.0, dot / (na * nb)))
    return 0.5 * (cos + 1.0)


class Embedder(ABC):
    """Abstract base class for pluggable text embedders."""

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """Vector dimensionality produced by this embedder."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Human-readable identifier for this embedder."""

    @abstractmethod
    def embed(self, text: str) -> list[float]:
        """Return an L2-normalized embedding vector for text."""

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        """Embed multiple texts (override for batched API calls)."""
        return [self.embed(t) for t in texts]


class HashEmbedder(Embedder):
    """Deterministic offline feature-hashing embedder over word and char n-grams.

    Uses signed BLAKE2b hashing (independent of PYTHONHASHSEED) into a fixed-size
    vector and L2-normalizes the output. Always returns a non-zero unit vector.
    """

    def __init__(self, dimensions: int = DEFAULT_HASH_DIMENSIONS) -> None:
        if dimensions < 1 or dimensions > 4096:
            raise ValueError("HashEmbedder dimensions must be between 1 and 4096")
        self._dimensions = int(dimensions)

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def name(self) -> str:
        return f"hash-{self._dimensions}"

    def _hash_feature(self, feature: str) -> tuple[int, float]:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        raw = int.from_bytes(digest, "little")
        sign = 1.0 if (raw & 1) == 0 else -1.0
        bucket = (raw >> 1) % self._dimensions
        return bucket, sign

    def _extract_features(self, text: str) -> list[tuple[str, float]]:
        expanded = _CAMEL_RE.sub(r"\1 \2", text or "").lower()
        raw_tokens = _TOKEN_RE.findall(expanded)
        if not raw_tokens:
            return []

        content_tokens = [t for t in raw_tokens if t not in _STOP_WORDS]
        stemmed = [_light_stem(t) for t in content_tokens]

        features: list[tuple[str, float]] = []

        # Content word unigrams (raw + stemmed) — primary signal
        for tok, st in zip(content_tokens, stemmed):
            features.append((f"w:{tok}", 3.0))
            if st != tok:
                features.append((f"s:{st}", 2.0))

        # Word bigrams on raw tokens (captures phrases like "in memory")
        for a, b in zip(raw_tokens, raw_tokens[1:]):
            if a not in _STOP_WORDS or b not in _STOP_WORDS:
                features.append((f"bg:{a}_{b}", 2.0))

        # Word bigrams on content tokens (bridges stop words like "cache in memory" -> "cache_memory")
        for a, b in zip(stemmed, stemmed[1:]):
            features.append((f"cbg:{a}_{b}", 2.0))

        # Light character 4-grams for morphological robustness (cache/caching, auth/authentication)
        # Keep weight low and normalized by word length so long words don't drown out exact matches.
        for tok in content_tokens:
            if len(tok) >= 4:
                padded = f"<{tok}>"
                n = 4
                count = len(padded) - n + 1
                w = 0.8 / max(1, count)
                for i in range(count):
                    features.append((f"c4:{padded[i : i + n]}", w))

        # Fallback if text only had stop words
        if not features:
            for tok in raw_tokens:
                features.append((f"raw:{tok}", 1.0))

        return features

    def embed(self, text: str) -> list[float]:
        vec = [0.0] * self._dimensions
        features = self._extract_features(text)
        if not features:
            # Deterministic non-zero fallback for empty input
            bucket, sign = self._hash_feature(f"empty:{text}")
            vec[bucket] = sign
            return _l2_normalize(vec)

        for feat, weight in features:
            bucket, sign = self._hash_feature(feat)
            vec[bucket] += sign * weight
        return _l2_normalize(vec)


class OpenAICompatEmbedder(Embedder):
    """Embedder calling an OpenAI-compatible /embeddings HTTP endpoint."""

    def __init__(
        self,
        url: str,
        model: str,
        api_key: str,
        *,
        dimensions: int | None = None,
        timeout: float = 15.0,
    ) -> None:
        if not url or not model or not api_key:
            raise ValueError("OpenAICompatEmbedder requires url, model, and api_key")
        cleaned = url.rstrip("/")
        if not cleaned.endswith("/embeddings"):
            cleaned = f"{cleaned}/embeddings"
        self._url = cleaned
        self._model = model
        self._api_key = api_key
        self._timeout = float(timeout)
        self._dimensions: int | None = int(dimensions) if dimensions is not None else None

    @property
    def dimensions(self) -> int:
        if self._dimensions is None:
            probe = self.embed("dimension probe")
            self._dimensions = len(probe)
        return self._dimensions

    @property
    def name(self) -> str:
        return f"openai-compat:{self._model}"

    def _request_embeddings(self, inputs: list[str]) -> list[list[float]]:
        payload = json.dumps({"model": self._model, "input": inputs}).encode("utf-8")
        req = urllib.request.Request(
            self._url,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self._timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))

        data = body.get("data")
        if not isinstance(data, list) or len(data) != len(inputs):
            raise RuntimeError(f"Unexpected embeddings response shape from {self._url}")
        ordered = sorted(data, key=lambda item: item.get("index", 0))
        vectors = [_l2_normalize([float(x) for x in item["embedding"]]) for item in ordered]
        if vectors and self._dimensions is None:
            self._dimensions = len(vectors[0])
        return vectors

    def embed(self, text: str) -> list[float]:
        return self._request_embeddings([text or " "])[0]

    def embed_many(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return self._request_embeddings([t or " " for t in texts])


def get_default_embedder() -> Embedder:
    """Return OpenAICompatEmbedder if env vars are configured, else HashEmbedder."""
    url = os.environ.get("AGENTBOARD_EMBED_URL", "").strip()
    model = os.environ.get("AGENTBOARD_EMBED_MODEL", "").strip()
    key = os.environ.get("AGENTBOARD_EMBED_KEY", "").strip()
    if url and model and key:
        dim_raw = os.environ.get("AGENTBOARD_EMBED_DIM", "").strip()
        dim = int(dim_raw) if dim_raw else None
        return OpenAICompatEmbedder(url=url, model=model, api_key=key, dimensions=dim)
    return HashEmbedder(DEFAULT_HASH_DIMENSIONS)
