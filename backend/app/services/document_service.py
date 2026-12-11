import gc
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, Any, Optional
from sqlalchemy.orm import Session
from backend.app.core.logging import logger
from backend.app.services.document_validation_service import DocumentValidationService
from backend.app.services.ocr_service import OCRProcessingError, OCRService
from backend.app.services.extraction_service import ExtractionService
from backend.app.services.financial_validation_service import FinancialValidationService
from backend.app.repositories.document_repository import DocumentRepository
from backend.app.genai.rag.pipeline import RAGPipeline


class DocumentService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = DocumentRepository(db)
        self.validator = FinancialValidationService()

    def process_document(
        self,
        filename: str,
        content: bytes,
        document_type: str,
        content_type: str = "",
        owner_id: str = "default",
    ) -> Dict[str, Any]:
        start_time = time.time()
        safe_name = Path(filename or "uploaded_document").name
        logger.info(f"Starting pipeline processing for file='{safe_name}', type='{document_type}'")

        # 1. Document Input Validation Layer (validate BEFORE persisting to disk)
        file_size = len(content)
        file_val = DocumentValidationService.validate_file(
            filename=safe_name,
            content=content,
            content_type=content_type
        )

        # Persist validated copy to storage/uploads for embedded live preview and audit
        try:
            upload_dir = Path("storage/uploads")
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / safe_name).write_bytes(content)
        except Exception as e:
            logger.warning(f"Could not persist upload file copy for '{safe_name}': {e}")

        # 2. Text Extraction & Memory-Bounded OCR
        try:
            pages_data = OCRService.extract_text_with_pages(
                content=content,
                mime_type=file_val["file_type"],
                filename=safe_name
            )
        except OCRProcessingError:
            raise
        except Exception as ocr_exc:
            logger.error(f"Unexpected OCR failure on '{safe_name}': {ocr_exc}")
            raise OCRProcessingError(f"OCR processing failed for '{safe_name}': {ocr_exc}") from ocr_exc

        ocr_used = any(p.get("ocr_applied", False) for p in pages_data)

        # 3. Complete Field & Table Extraction
        try:
            extracted_data, overall_confidence = ExtractionService.extract_document_data(
                document_type=document_type,
                pages_data=pages_data,
                file_bytes=None,  # Avoid holding duplicate raw PDF bytes during extraction
                mime_type=file_val["file_type"]
            )
        except Exception as ext_exc:
            logger.error(f"Field extraction error on '{safe_name}': {ext_exc}")
            raise

        # 4. Financial Calculation Validation
        validation_result = self.validator.validate(
            document_type=document_type,
            extracted_data=extracted_data
        )

        processing_status = "PASS" if file_val["status"] == "PASS" else "FAILED"
        elapsed_ms = int((time.time() - start_time) * 1000)

        processing_metadata = {
            "ocr_used": ocr_used,
            "processed_at": datetime.now(timezone.utc).isoformat(),
            "processing_time_ms": max(elapsed_ms, 12),
            "extractor": "intelligent_financial_hybrid_engine"
        }

        compact_pages = [
            {
                "page_number": p.get("page_number", 1),
                "text": p.get("text", ""),
                "ocr_applied": bool(p.get("ocr_applied", False)),
            }
            for p in pages_data
        ]

        # Release raw binary content reference promptly
        del content
        gc.collect()

        # 5. Persist processing result into relational database
        record = self.repo.save_or_update(
            document_name=safe_name,
            document_type=document_type,
            file_type=file_val["file_type"],
            file_size=file_size,
            page_count=file_val["page_count"],
            processing_status=processing_status,
            overall_confidence=overall_confidence,
            file_validation=file_val,
            extracted_data=extracted_data,
            validation_results=validation_result,
            processing_metadata=processing_metadata,
            pages_text=compact_pages,
            owner_id=owner_id,
        )

        # 6. Index document chunks & embeddings for RAG
        rag_chunks_indexed = 0
        try:
            rag_chunks_indexed = RAGPipeline().index_document(self.db, record, pages_data)
        except Exception as exc:
            logger.warning(f"RAG indexing skipped/failed for '{safe_name}': {exc}")
        finally:
            gc.collect()

        logger.info(f"Processed document '{safe_name}' (ID: {record.id}, Time: {elapsed_ms}ms, Chunks: {rag_chunks_indexed})")

        return {
            "document_id": record.id,
            "document_name": safe_name,
            "document_type": document_type,
            "processing_status": processing_status,
            "overall_confidence": overall_confidence,
            "file_validation": file_val,
            "extracted_data": extracted_data,
            "validation": validation_result,
            "processing_metadata": {
                **processing_metadata,
                "rag_chunks_indexed": rag_chunks_indexed,
            },
        }

    def get_latest_by_name(self, document_name: str, owner_id: str = "default") -> Optional[Dict[str, Any]]:
        rec = self.repo.get_by_name(document_name, owner_id=owner_id)
        if not rec:
            return None
        return {
            "document_id": rec.id,
            "document_name": rec.document_name,
            "document_type": rec.document_type,
            "processing_status": rec.processing_status,
            "overall_confidence": rec.overall_confidence,
            "file_validation": rec.file_validation,
            "extracted_data": rec.extracted_data,
            "validation": rec.validation_results,
            "processing_metadata": rec.processing_metadata,
            "pages_text": rec.pages_text or [],
            "genai_summary": rec.genai_summary,
            "anomaly_results": rec.anomaly_results,
            "agent_status": rec.agent_status,
        }

    def list_documents(
        self,
        skip: int = 0,
        limit: int = 50,
        doc_type: Optional[str] = None,
        status: Optional[str] = None,
        query: Optional[str] = None,
        owner_id: str = "default",
    ) -> Dict[str, Any]:
        items, total = self.repo.list_all(
            skip=skip,
            limit=limit,
            doc_type=doc_type,
            status=status,
            query=query,
            owner_id=owner_id,
        )
        formatted_items = []
        for r in items:
            formatted_items.append({
                "id": r.id,
                "document_name": r.document_name,
                "document_type": r.document_type,
                "file_type": r.file_type,
                "page_count": r.page_count,
                "processing_status": r.processing_status,
                "overall_confidence": r.overall_confidence,
                "created_at": r.created_at.isoformat() if r.created_at else None,
                "processing_time_ms": (r.processing_metadata or {}).get("processing_time_ms"),
                "has_summary": bool(r.genai_summary),
                "anomaly_risk": (r.anomaly_results or {}).get("risk_level") if isinstance(r.anomaly_results, dict) else None,
                "agent_status": (r.agent_status or {}).get("status") if isinstance(r.agent_status, dict) else None,
            })
        return {"total": total, "items": formatted_items}

    def get_document_by_id(self, doc_id: str, owner_id: str = "default") -> Optional[Dict[str, Any]]:
        rec = self.repo.get_by_id(doc_id, owner_id=owner_id)
        if not rec:
            return None
        return rec.to_dict()
