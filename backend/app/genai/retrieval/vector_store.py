import math
import os
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.genai.document_chunking.chunker import DocumentChunk
from backend.app.genai.embeddings.embedder import EmbeddingService, get_embedding_service
from backend.app.models.document import DocumentChunkRecord


@dataclass
class RetrievedChunk:
    chunk_id: str
    document_id: str
    document_name: str
    document_type: str
    page_number: int
    chunk_index: int
    content: str
    score: float
    dense_score: float
    lexical_score: float
    metadata: Dict[str, Any]


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "how",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "was",
    "were", "what", "when", "where", "which", "who", "why", "with",
}


def _lexical_overlap_score(query: str, content: str, document_name: str = "") -> float:
    q_tokens = {
        t for t in re.findall(r"[a-z0-9.]+", query.lower())
        if len(t) > 1 and t not in _STOPWORDS
    }
    if not q_tokens:
        return 0.0
    c_lower = f"{document_name} {content}".lower()
    c_tokens = set(re.findall(r"[a-z0-9.]+", c_lower))
    overlap = len(q_tokens & c_tokens) / len(q_tokens)
    # Bonus if exact multi-word phrase or numeric substring appears
    substring_bonus = 0.0
    for tok in q_tokens:
        if (any(ch.isdigit() for ch in tok) or len(tok) >= 6) and tok in c_lower:
            substring_bonus = min(0.30, substring_bonus + 0.15)
    return min(1.0, overlap + substring_bonus)


class SQLiteHybridVectorStore:
    """Lightweight CPU-friendly SQLite vector store with dense + lexical hybrid retrieval."""

    def __init__(self, embedder: Optional[EmbeddingService] = None):
        self.embedder = embedder or get_embedding_service()

    def index_chunks(
        self,
        db: Session,
        document_id: str,
        chunks: List[DocumentChunk],
    ) -> int:
        # Remove previous chunks for this document
        db.query(DocumentChunkRecord).filter(DocumentChunkRecord.document_id == document_id).delete()
        if not chunks:
            db.commit()
            return 0

        texts = [c.content for c in chunks]
        embeddings = self.embedder.embed_texts(texts)
        active_model = self.embedder.active_model_name

        records = []
        for chunk, emb in zip(chunks, embeddings):
            records.append(
                DocumentChunkRecord(
                    document_id=chunk.document_id,
                    owner_id=chunk.owner_id,
                    document_name=chunk.document_name,
                    document_type=chunk.document_type,
                    chunk_index=chunk.chunk_index,
                    page_number=chunk.page_number,
                    content=chunk.content,
                    metadata_json=chunk.metadata,
                    embedding_json=emb,
                    embedding_model=active_model,
                )
            )
        db.add_all(records)
        db.commit()
        return len(records)

    def count_chunks(self, db: Session, document_id: Optional[str] = None, owner_id: str = "default") -> int:
        q = db.query(DocumentChunkRecord).filter(DocumentChunkRecord.owner_id == owner_id)
        if document_id:
            q = q.filter(DocumentChunkRecord.document_id == document_id)
        return q.count()

    def search(
        self,
        db: Session,
        query: str,
        owner_id: str = "default",
        document_ids: Optional[List[str]] = None,
        top_k: Optional[int] = None,
        min_score: Optional[float] = None,
    ) -> List[RetrievedChunk]:
        k = top_k or settings.RAG_TOP_K
        threshold = settings.RAG_MIN_SCORE if min_score is None else min_score

        q = db.query(DocumentChunkRecord).filter(DocumentChunkRecord.owner_id == owner_id)
        if document_ids:
            q = q.filter(DocumentChunkRecord.document_id.in_(document_ids))

        candidates = q.all()
        if not candidates:
            return []

        query_vec = self.embedder.embed_query(query)
        active_model = self.embedder.active_model_name
        scored: List[RetrievedChunk] = []

        for rec in candidates:
            lex = _lexical_overlap_score(query, rec.content, rec.document_name)
            if rec.embedding_model == active_model and rec.embedding_json:
                dense = _cosine_similarity(query_vec, rec.embedding_json)
                hybrid = 0.72 * dense + 0.28 * lex
            else:
                # Re-embed on the fly if stored model differs
                rec_vec = self.embedder.embed_query(rec.content)
                dense = _cosine_similarity(query_vec, rec_vec)
                hybrid = 0.72 * dense + 0.28 * lex

            if hybrid >= threshold:
                scored.append(
                    RetrievedChunk(
                        chunk_id=rec.id,
                        document_id=rec.document_id,
                        document_name=rec.document_name,
                        document_type=rec.document_type,
                        page_number=rec.page_number,
                        chunk_index=rec.chunk_index,
                        content=rec.content,
                        score=round(hybrid, 4),
                        dense_score=round(dense, 4),
                        lexical_score=round(lex, 4),
                        metadata=rec.metadata_json or {},
                    )
                )

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:k]
