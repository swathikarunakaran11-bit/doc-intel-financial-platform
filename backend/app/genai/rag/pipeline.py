import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.genai.document_chunking.chunker import DocumentChunker
from backend.app.genai.embeddings.embedder import EmbeddingService, get_embedding_service
from backend.app.genai.llm.factory import get_llm_provider
from backend.app.genai.prompts.templates import PromptTemplates
from backend.app.genai.retrieval.vector_store import RetrievedChunk, SQLiteHybridVectorStore
from backend.app.models.document import DocumentRecord
from backend.app.services.ocr_service import OCRService


class CitedSourceSchema(BaseModel):
    document_name: str
    page_number: int = 1
    excerpt: str = ""


class QALLMResponseSchema(BaseModel):
    answer: str
    answered_from_context: bool = True
    missing_information: List[str] = Field(default_factory=list)
    cited_sources: List[CitedSourceSchema] = Field(default_factory=list)


class RAGPipeline:
    """Complete RAG pipeline: Chunking -> Embeddings -> Hybrid Retrieval -> Grounded LLM Answer."""

    def __init__(
        self,
        embedder: Optional[EmbeddingService] = None,
        chunker: Optional[DocumentChunker] = None,
        vector_store: Optional[SQLiteHybridVectorStore] = None,
    ):
        self.embedder = embedder or get_embedding_service()
        self.chunker = chunker or DocumentChunker()
        self.vector_store = vector_store or SQLiteHybridVectorStore(embedder=self.embedder)

    def index_document(
        self,
        db: Session,
        record: DocumentRecord,
        pages_data: List[Dict[str, Any]],
    ) -> int:
        chunks = self.chunker.chunk_document(
            document_id=record.id,
            document_name=record.document_name,
            document_type=record.document_type,
            pages_data=pages_data,
            extracted_data=record.extracted_data,
            owner_id=record.owner_id or "default",
        )
        count = self.vector_store.index_chunks(db=db, document_id=record.id, chunks=chunks)
        logger.info(f"Indexed {count} RAG chunks for document '{record.document_name}' ({record.id})")
        return count

    def ensure_document_indexed(self, db: Session, record: DocumentRecord) -> int:
        existing = self.vector_store.count_chunks(
            db=db,
            document_id=record.id,
            owner_id=record.owner_id or "default",
        )
        if existing > 0:
            return existing

        pages_data = record.pages_text or []
        if not pages_data:
            raw_path = self._locate_source_file(record.document_name)
            if raw_path and raw_path.exists():
                try:
                    pages_data = OCRService.extract_text_with_pages(
                        content=raw_path.read_bytes(),
                        mime_type=record.file_type,
                        filename=record.document_name,
                    )
                    record.pages_text = [
                        {
                            "page_number": p.get("page_number", 1),
                            "text": p.get("text", ""),
                            "ocr_applied": bool(p.get("ocr_applied", False)),
                        }
                        for p in pages_data
                    ]
                    db.commit()
                except Exception as exc:
                    logger.warning(f"Could not lazily extract OCR pages for {record.document_name}: {exc}")

        return self.index_document(db=db, record=record, pages_data=pages_data)

    def retrieve(
        self,
        db: Session,
        query: str,
        owner_id: str = "default",
        document_ids: Optional[List[str]] = None,
        top_k: Optional[int] = None,
        min_score: Optional[float] = None,
    ) -> List[RetrievedChunk]:
        # Lazily ensure targeted (or all authorized) documents are indexed
        doc_q = db.query(DocumentRecord).filter(DocumentRecord.owner_id == owner_id)
        if document_ids:
            doc_q = doc_q.filter(DocumentRecord.id.in_(document_ids))
        for doc in doc_q.all():
            self.ensure_document_indexed(db=db, record=doc)

        hits = self.vector_store.search(
            db=db,
            query=query,
            owner_id=owner_id,
            document_ids=document_ids,
            top_k=top_k,
            min_score=min_score,
        )
        return self._apply_context_budget(hits, settings.RAG_MAX_CONTEXT_CHARS)

    def answer_question(
        self,
        db: Session,
        question: str,
        owner_id: str = "default",
        document_ids: Optional[List[str]] = None,
        chat_history: Optional[List[Dict[str, str]]] = None,
        top_k: Optional[int] = None,
        min_score: Optional[float] = None,
    ) -> Dict[str, Any]:
        # Scope check: fetch only authorized documents for this owner
        doc_q = db.query(DocumentRecord).filter(DocumentRecord.owner_id == owner_id)
        if document_ids:
            doc_q = doc_q.filter(DocumentRecord.id.in_(document_ids))
        authorized_docs = doc_q.all()

        if not authorized_docs:
            return {
                "answer": "No authorized financial documents were found for this query. Please upload or select a document first.",
                "answered_from_context": False,
                "missing_information": ["No authorized documents available"],
                "sources": [],
                "retrieved_chunks_count": 0,
                "embedding_model": self.embedder.active_model_name,
                "llm_used": False,
            }

        authorized_ids = [d.id for d in authorized_docs]
        retrieved = self.retrieve(
            db=db,
            query=question,
            owner_id=owner_id,
            document_ids=authorized_ids,
            top_k=top_k,
            min_score=min_score,
        )

        # If semantic/hybrid threshold found nothing, check if user asked a broad summary/missing question
        # across explicitly selected docs so we still ground on structured chunks only if >0 docs selected
        if not retrieved:
            return {
                "answer": (
                    "I could not find relevant passages in your uploaded documents matching that question "
                    "(all candidate chunks scored below the retrieval relevance threshold). "
                    "Please upload the relevant document or rephrase your question."
                ),
                "answered_from_context": False,
                "missing_information": ["No document chunks met the relevance threshold"],
                "sources": [],
                "retrieved_chunks_count": 0,
                "embedding_model": self.embedder.active_model_name,
                "llm_used": False,
            }

        context_blocks = [
            {
                "document_id": h.document_id,
                "document_name": h.document_name,
                "document_type": h.document_type,
                "page_number": h.page_number,
                "chunk_index": h.chunk_index,
                "score": h.score,
                "content": h.content,
            }
            for h in retrieved
        ]

        cited_doc_ids = {h.document_id for h in retrieved}
        structured_context = [
            {
                "document_name": d.document_name,
                "document_type": d.document_type,
                "extracted_data": d.extracted_data,
                "validation": d.validation_results,
            }
            for d in authorized_docs
            if d.id in cited_doc_ids
        ][:3]

        provider = get_llm_provider()
        sys_prompt, usr_prompt = PromptTemplates.build_qa_prompt(
            question=question,
            context_blocks=context_blocks,
            structured_context=structured_context,
            chat_history=chat_history or [],
        )
        parsed, llm_resp = provider.generate_structured(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            schema=QALLMResponseSchema,
        )

        # Build verified source references directly from retrieved chunks (never trust unverified LLM doc names)
        verified_sources = []
        seen = set()
        for h in retrieved:
            key = (h.document_id, h.page_number, h.chunk_index)
            if key in seen:
                continue
            seen.add(key)
            verified_sources.append(
                {
                    "document_id": h.document_id,
                    "document_name": h.document_name,
                    "document_type": h.document_type,
                    "page_number": h.page_number,
                    "chunk_index": h.chunk_index,
                    "score": h.score,
                    "dense_score": h.dense_score,
                    "lexical_score": h.lexical_score,
                    "excerpt": h.content[:260],
                }
            )

        return {
            "answer": parsed.answer,
            "answered_from_context": parsed.answered_from_context,
            "missing_information": parsed.missing_information,
            "sources": verified_sources,
            "retrieved_chunks_count": len(retrieved),
            "embedding_model": self.embedder.active_model_name,
            "provider": llm_resp.provider,
            "model": llm_resp.model,
            "latency_ms": llm_resp.latency_ms,
            "llm_used": True,
        }

    @staticmethod
    def _apply_context_budget(hits: List[RetrievedChunk], max_chars: int) -> List[RetrievedChunk]:
        selected: List[RetrievedChunk] = []
        total = 0
        for hit in hits:
            length = len(hit.content)
            if selected and total + length > max_chars:
                break
            selected.append(hit)
            total += length
        return selected

    @staticmethod
    def _locate_source_file(document_name: str) -> Optional[Path]:
        base_dir = Path(__file__).resolve().parent.parent.parent.parent.parent
        safe_name = Path(document_name).name
        up_path = base_dir / "storage" / "uploads" / safe_name
        if up_path.exists():
            return up_path
        dataset_dir = base_dir / "dataset"
        if dataset_dir.exists():
            for root, _, files in os.walk(dataset_dir):
                if safe_name in files:
                    return Path(root) / safe_name
        return None
