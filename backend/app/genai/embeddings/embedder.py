import hashlib
import math
import re
from threading import Lock
from typing import List, Optional

from backend.app.core.config import settings
from backend.app.core.logging import logger


class EmbeddingService:
    """CPU-compatible lightweight embedding service using SentenceTransformers with safe fallback."""

    _lock = Lock()
    _model = None
    _model_name: Optional[str] = None
    _use_fallback: bool = False

    def __init__(self, model_name: Optional[str] = None):
        self.requested_model = model_name or settings.EMBEDDING_MODEL

    def _ensure_model(self) -> None:
        if EmbeddingService._model is not None or EmbeddingService._use_fallback:
            return
        with EmbeddingService._lock:
            if EmbeddingService._model is not None or EmbeddingService._use_fallback:
                return
            if self.requested_model == "hashed-ngram-384d":
                EmbeddingService._use_fallback = True
                EmbeddingService._model_name = "hashed-ngram-384d"
                logger.info("Using lightweight CPU embedding mode: hashed-ngram-384d")
                return
            try:
                from sentence_transformers import SentenceTransformer

                try:
                    # Prefer local cache first to avoid slow/blocked network calls on CPU machines
                    EmbeddingService._model = SentenceTransformer(
                        self.requested_model,
                        device="cpu",
                        local_files_only=True,
                    )
                except Exception:
                    EmbeddingService._model = SentenceTransformer(
                        self.requested_model,
                        device="cpu",
                    )
                EmbeddingService._model_name = self.requested_model
                logger.info(f"Loaded CPU embedding model: {self.requested_model}")
            except Exception as exc:
                logger.warning(
                    f"SentenceTransformer '{self.requested_model}' unavailable ({exc}); "
                    "using deterministic hashed-ngram CPU embedding fallback."
                )
                EmbeddingService._use_fallback = True
                EmbeddingService._model_name = "hashed-ngram-384d"

    @property
    def active_model_name(self) -> str:
        self._ensure_model()
        return EmbeddingService._model_name or self.requested_model

    def embed_texts(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        self._ensure_model()
        if EmbeddingService._model is not None and not EmbeddingService._use_fallback:
            vectors = EmbeddingService._model.encode(
                texts,
                normalize_embeddings=True,
                show_progress_bar=False,
            )
            return [vec.tolist() for vec in vectors]
        return [self._hashed_embedding(t) for t in texts]

    def embed_query(self, query: str) -> List[float]:
        res = self.embed_texts([query])
        return res[0] if res else []

    @staticmethod
    def _hashed_embedding(text: str, dim: int = 384) -> List[float]:
        """Deterministic lightweight L2-normalized hashed token/trigram projection."""
        vec = [0.0] * dim
        tokens = re.findall(r"[a-z0-9]+", text.lower())
        features = list(tokens)
        for tok in tokens:
            if len(tok) >= 3:
                features.extend(tok[i : i + 3] for i in range(len(tok) - 2))
        if not features:
            return vec
        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec


_default_embedder: Optional[EmbeddingService] = None


def get_embedding_service() -> EmbeddingService:
    global _default_embedder
    if _default_embedder is None:
        _default_embedder = EmbeddingService()
    return _default_embedder
