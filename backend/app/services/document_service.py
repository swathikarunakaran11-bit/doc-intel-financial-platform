import gc
import time
from pathlib import Path
from datetime import datetime, timezone
from typing import Callable, Dict, Any, Optional
from sqlalchemy.orm import Session, sessionmaker
from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.genai.llm.base import LLMError
from backend.app.models.document import DocumentJobRecord, DocumentRecord
from backend.app.services.document_validation_service import DocumentValidationError, DocumentValidationService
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

    def _run_pipeline(
        self,
        filename: str,
        content: bytes,
        document_type: str,
        content_type: str = "",
        owner_id: str = "default",
        file_val: Optional[Dict[str, Any]] = None,
        progress_cb: Optional[Callable[[str, int, str], None]] = None,
    ) -> Dict[str, Any]:
        start_time = time.time()
        safe_name = Path(filename or "uploaded_document").name
        file_size = len(content)

        if file_val is None:
            file_val = DocumentValidationService.validate_file(
                filename=safe_name,
                content=content,
                content_type=content_type,
            )
            try:
                upload_dir = Path("storage/uploads")
                upload_dir.mkdir(parents=True, exist_ok=True)
                (upload_dir / safe_name).write_bytes(content)
            except Exception as e:
                logger.warning(f"Could not persist upload file copy for '{safe_name}': {e}")

        is_image = str(file_val.get("file_type") or "").startswith("image/")
        req_norm = (document_type or "auto").lower().strip().replace("-", "_").replace(" ", "_")
        pages_data = []
        extracted_data = None
        overall_confidence = 0.0
        ocr_used = False
        effective_doc_type = req_norm if req_norm != "auto" else "invoice"

        # For images (not explicitly flagged as statement tables), send compressed image directly to Gemini Vision first
        if is_image and req_norm in ("auto", "invoice", "receipt"):
            if progress_cb:
                progress_cb("extracting", 45, "Running Gemini Multimodal Vision extraction directly on image...")
            try:
                vision_res = ExtractionService._extract_with_llm(
                    document_type=effective_doc_type,
                    pages_data=[],
                    file_bytes=content,
                    mime_type=file_val["file_type"],
                )
                if vision_res and isinstance(vision_res[0], dict):
                    cand_data, cand_conf = vision_res
                    has_core = bool(
                        (cand_data.get("vendor_name") or {}).get("value")
                        or (cand_data.get("total_amount") or {}).get("value") is not None
                    )
                    if has_core:
                        extracted_data, overall_confidence = cand_data, cand_conf
                        pages_data = ExtractionService.build_search_pages_from_extracted(extracted_data)
                        effective_doc_type = ExtractionService.detect_document_type(pages_data, requested_type=document_type)
                        ocr_used = False
            except Exception as vis_exc:
                logger.info(f"Direct Gemini Vision skipped/unavailable for '{safe_name}', falling back to RapidOCR: {vis_exc}")

        if extracted_data is None:
            if progress_cb:
                progress_cb("ocr", 25, "Running lightweight OCR & page text extraction...")

            try:
                pages_data = OCRService.extract_text_with_pages(
                    content=content,
                    mime_type=file_val["file_type"],
                    filename=safe_name,
                )
            except OCRProcessingError:
                raise
            except Exception as ocr_exc:
                logger.error(f"Unexpected OCR failure on '{safe_name}': {ocr_exc}")
                raise OCRProcessingError(f"OCR processing failed for '{safe_name}': {ocr_exc}") from ocr_exc

            ocr_used = any(p.get("ocr_applied", False) for p in pages_data)
            effective_doc_type = ExtractionService.detect_document_type(pages_data, requested_type=document_type)

            if progress_cb:
                progress_cb("extracting", 55, f"Extracting structured financial fields ({effective_doc_type})...")

            try:
                extracted_data, overall_confidence = ExtractionService.extract_document_data(
                    document_type=effective_doc_type,
                    pages_data=pages_data,
                    file_bytes=content,
                    mime_type=file_val["file_type"],
                )
            except Exception as ext_exc:
                logger.error(f"Field extraction error on '{safe_name}': {ext_exc}")
                raise

        if progress_cb:
            progress_cb("validating", 75, "Running deterministic financial calculations...")

        validation_result = self.validator.validate(
            document_type=effective_doc_type,
            extracted_data=extracted_data,
        )

        processing_status = "PASS" if file_val["status"] == "PASS" else "FAILED"
        elapsed_ms = int((time.time() - start_time) * 1000)

        processing_metadata = {
            "ocr_used": ocr_used,
            "processed_at": datetime.now(timezone.utc).isoformat(),
            "processing_time_ms": max(elapsed_ms, 12),
            "extractor": extracted_data.get("extractor_source", "intelligent_financial_hybrid_engine"),
            "detected_document_type": effective_doc_type,
        }

        compact_pages = [
            {
                "page_number": p.get("page_number", 1),
                "text": p.get("text", ""),
                "ocr_applied": bool(p.get("ocr_applied", False)),
            }
            for p in pages_data
        ]

        del content
        gc.collect()

        record = self.repo.save_or_update(
            document_name=safe_name,
            document_type=effective_doc_type,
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

        if progress_cb:
            progress_cb("indexing", 90, "Indexing chunks & embeddings for RAG Q&A...")

        rag_chunks_indexed = 0
        try:
            rag_chunks_indexed = RAGPipeline().index_document(self.db, record, pages_data)
        except Exception as exc:
            logger.warning(f"RAG indexing skipped/failed for '{safe_name}': {exc}")
        finally:
            gc.collect()

        logger.info(
            f"Processed document '{safe_name}' (ID: {record.id}, Type: {effective_doc_type}, Time: {elapsed_ms}ms, Chunks: {rag_chunks_indexed})"
        )

        return {
            "document_id": record.id,
            "document_name": safe_name,
            "document_type": effective_doc_type,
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

    def process_document(
        self,
        filename: str,
        content: bytes,
        document_type: str,
        content_type: str = "",
        owner_id: str = "default",
    ) -> Dict[str, Any]:
        safe_name = Path(filename or "uploaded_document").name
        logger.info(f"Starting synchronous pipeline processing for file='{safe_name}', type='{document_type}'")
        return self._run_pipeline(
            filename=safe_name,
            content=content,
            document_type=document_type,
            content_type=content_type,
            owner_id=owner_id,
        )

    def enqueue_document_job(
        self,
        filename: str,
        content: bytes,
        document_type: str,
        content_type: str = "",
        owner_id: str = "default",
    ) -> Dict[str, Any]:
        safe_name = Path(filename or "uploaded_document").name
        file_size = len(content)
        file_val = DocumentValidationService.validate_file(
            filename=safe_name,
            content=content,
            content_type=content_type,
        )

        try:
            upload_dir = Path("storage/uploads")
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / safe_name).write_bytes(content)
        except Exception as e:
            logger.warning(f"Could not persist upload file copy for '{safe_name}': {e}")

        record = self.repo.save_or_update(
            document_name=safe_name,
            document_type=document_type,
            file_type=file_val["file_type"],
            file_size=file_size,
            page_count=file_val["page_count"],
            processing_status="PROCESSING",
            overall_confidence=None,
            file_validation=file_val,
            extracted_data={},
            validation_results={"checks": [], "overall_status": "PENDING", "issues": []},
            processing_metadata={
                "ocr_used": False,
                "processed_at": datetime.now(timezone.utc).isoformat(),
                "processing_time_ms": 0,
                "extractor": "intelligent_financial_hybrid_engine",
            },
            pages_text=[],
            owner_id=owner_id,
        )

        job = DocumentJobRecord(
            document_id=record.id,
            owner_id=owner_id,
            document_name=safe_name,
            document_type=document_type,
            status="queued",
            progress_percent=10,
            step_message="File validated. Queued for background OCR & extraction...",
        )
        self.db.add(job)
        self.db.commit()
        self.db.refresh(job)

        return {
            "job_id": job.id,
            "document_id": record.id,
            "document_name": safe_name,
            "document_type": document_type,
            "status": job.status,
            "processing_status": "PROCESSING",
            "progress_percent": job.progress_percent,
            "step_message": job.step_message,
            "poll_url": f"{settings.API_V1_PREFIX}/documents/jobs/{job.id}",
            "_file_val": file_val,
        }

    @staticmethod
    def run_document_job(
        job_id: str,
        engine,
        filename: str,
        content: bytes,
        document_type: str,
        content_type: str = "",
        owner_id: str = "default",
        file_val: Optional[Dict[str, Any]] = None,
    ) -> None:
        WorkerSession = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        db = WorkerSession()

        def _update_job(
            job_status: str,
            progress: int,
            message: str,
            error_code: Optional[str] = None,
            error_message: Optional[str] = None,
            result_json: Optional[Dict[str, Any]] = None,
        ) -> None:
            job = db.query(DocumentJobRecord).filter(DocumentJobRecord.id == job_id).first()
            if not job:
                return
            job.status = job_status
            job.progress_percent = progress
            job.step_message = message
            job.error_code = error_code
            job.error_message = error_message
            if result_json is not None:
                job.result_json = result_json
            job.updated_at = datetime.now(timezone.utc)
            db.commit()

        try:
            svc = DocumentService(db)
            result = svc._run_pipeline(
                filename=filename,
                content=content,
                document_type=document_type,
                content_type=content_type,
                owner_id=owner_id,
                file_val=file_val,
                progress_cb=lambda st, pct, msg: _update_job(st, pct, msg),
            )
            _update_job(
                "completed",
                100,
                "Processing, financial validation & RAG indexing complete.",
                result_json=result,
            )
        except (DocumentValidationError, OCRProcessingError, LLMError) as known_err:
            logger.warning(f"Background job {job_id} failed for '{filename}': {known_err.code} - {known_err.message}")
            job = db.query(DocumentJobRecord).filter(DocumentJobRecord.id == job_id).first()
            if job and job.document_id:
                rec = db.query(DocumentRecord).filter(DocumentRecord.id == job.document_id).first()
                if rec:
                    rec.processing_status = "FAILED"
                    rec.updated_at = datetime.now(timezone.utc)
            _update_job(
                "failed",
                100,
                f"Processing failed: {known_err.message}",
                error_code=known_err.code,
                error_message=known_err.message,
            )
        except Exception as exc:
            logger.error(f"Unexpected background job {job_id} error for '{filename}': {exc}", exc_info=True)
            job = db.query(DocumentJobRecord).filter(DocumentJobRecord.id == job_id).first()
            if job and job.document_id:
                rec = db.query(DocumentRecord).filter(DocumentRecord.id == job.document_id).first()
                if rec:
                    rec.processing_status = "FAILED"
                    rec.updated_at = datetime.now(timezone.utc)
            _update_job(
                "failed",
                100,
                f"Document processing failed: {str(exc)[:200]}",
                error_code="PROCESSING_ERROR",
                error_message=str(exc)[:300],
            )
        finally:
            try:
                db.close()
            except Exception:
                pass
            gc.collect()

    def get_job_status(self, job_id: str, owner_id: str = "default") -> Optional[Dict[str, Any]]:
        job = (
            self.db.query(DocumentJobRecord)
            .filter(
                DocumentJobRecord.id == job_id,
                DocumentJobRecord.owner_id == owner_id,
            )
            .first()
        )
        if not job:
            return None
        return job.to_dict()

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
