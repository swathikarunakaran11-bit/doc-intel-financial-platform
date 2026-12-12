from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, Optional, Union
from datetime import datetime, timezone
from fastapi import APIRouter, BackgroundTasks, Depends, UploadFile, File, Form, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from backend.app.core.database import get_db
from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.core.security import get_current_owner
from backend.app.genai.llm.base import LLMError
from backend.app.services.document_service import DocumentService
from backend.app.services.document_validation_service import DocumentValidationError
from backend.app.services.ocr_service import OCRProcessingError
from backend.app.schemas.document import (
    DocumentJobAcceptedResponse,
    DocumentJobStatusResponse,
    ProcessedDocumentResponse,
    DocumentListResponse,
    ErrorResponse,
)

router = APIRouter()

# Serialize heavy OCR/RAG tasks to 1 worker so Render Free Tier (512 MB RAM) never OOMs.
_OCR_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docintel-ocr")


def _dispatch_background_job(
    job_id: str,
    engine,
    filename: str,
    content: bytes,
    document_type: str,
    content_type: str,
    owner_id: str,
    file_val: Dict[str, Any],
) -> None:
    _OCR_EXECUTOR.submit(
        DocumentService.run_document_job,
        job_id,
        engine,
        filename,
        content,
        document_type,
        content_type,
        owner_id,
        file_val,
    )


@router.get(
    "/health",
    summary="Service Health Check",
    description="Returns operational status of the service, database connectivity and version information."
)
def health_check(db: Session = Depends(get_db)):
    db_healthy = True
    try:
        from sqlalchemy import text
        db.execute(text("SELECT 1"))
    except Exception as e:
        logger.error(f"Database health check failed: {e}")
        db_healthy = False

    return {
        "status": "healthy" if db_healthy else "degraded",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "version": settings.VERSION,
        "database": "connected" if db_healthy else "disconnected",
        "environment": settings.ENVIRONMENT
    }


@router.post(
    "/documents/process",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=Union[DocumentJobAcceptedResponse, ProcessedDocumentResponse],
    responses={
        400: {"model": ErrorResponse, "description": "Validation or file format failure"},
        500: {"model": ErrorResponse, "description": "Internal processing error"},
    },
    summary="Upload & Process Financial Document",
    description=(
        "Validates a PDF, JPG, or PNG financial document (max 3 pages) and immediately queues "
        "non-blocking background OCR, extraction, financial validation, and RAG indexing (HTTP 202 + job_id). "
        "Pass ?sync=true to run synchronously in-request."
    ),
)
async def process_document(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(..., description="Document file in PDF, JPG, PNG, or WEBP format (max 3 pages)"),
    document_type: str = Form("auto", description="Type of document: auto | invoice | receipt | balance_sheet | profit_and_loss | income_statement | cash_flow_statement"),
    sync: bool = Query(False, description="Run synchronously instead of queueing a background job"),
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    valid_types = [
        "auto",
        "invoice",
        "receipt",
        "balance_sheet",
        "profit_and_loss",
        "income_statement",
        "cash_flow_statement",
        "pnl",
        "cash_flow",
    ]
    norm_doc_type = document_type.lower().strip().replace("-", "_").replace(" ", "_")
    if norm_doc_type not in valid_types:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={
                "error": {
                    "code": "INVALID_DOCUMENT_TYPE",
                    "message": f"Unsupported document type '{document_type}'. Supported types: invoice, balance_sheet, profit_and_loss, cash_flow_statement."
                }
            }
        )

    try:
        content = await file.read()
        service = DocumentService(db)
        if sync:
            result = await run_in_threadpool(
                service.process_document,
                filename=file.filename or "uploaded_document",
                content=content,
                document_type=norm_doc_type,
                content_type=file.content_type or "",
                owner_id=owner_id,
            )
            return JSONResponse(status_code=status.HTTP_200_OK, content=result)

        queued = await run_in_threadpool(
            service.enqueue_document_job,
            filename=file.filename or "uploaded_document",
            content=content,
            document_type=norm_doc_type,
            content_type=file.content_type or "",
            owner_id=owner_id,
        )
        file_val = queued.pop("_file_val", None)
        background_tasks.add_task(
            _dispatch_background_job,
            queued["job_id"],
            db.get_bind(),
            queued["document_name"],
            content,
            norm_doc_type,
            file.content_type or "",
            owner_id,
            file_val,
        )
        return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=queued)
    except DocumentValidationError as ve:
        logger.warning(f"File validation error on '{file.filename}': {ve.code} - {ve.message}")
        return JSONResponse(
            status_code=ve.status_code,
            content={
                "error": {
                    "code": ve.code,
                    "message": ve.message
                }
            }
        )
    except OCRProcessingError as oe:
        logger.error(f"OCR processing error on '{file.filename}': {oe.code} - {oe.message}")
        return JSONResponse(
            status_code=oe.status_code,
            content={
                "error": {
                    "code": oe.code,
                    "message": oe.message
                }
            }
        )
    except LLMError as le:
        logger.warning(f"LLM error during document processing '{file.filename}': {le.code} - {le.message}")
        return JSONResponse(
            status_code=le.status_code,
            content={
                "error": {
                    "code": le.code,
                    "message": le.message
                }
            }
        )
    except Exception as e:
        logger.error(f"Unexpected processing exception on '{file.filename}': {e}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "PROCESSING_ERROR",
                    "message": f"Document processing failed: {str(e)[:200]}"
                }
            }
        )


@router.get(
    "/documents/jobs/{job_id}",
    response_model=DocumentJobStatusResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Job not found"}
    },
    summary="Poll Background Document Processing Job Status",
    description="Returns real-time status (queued | ocr | extracting | validating | indexing | completed | failed), progress percentage, step message, and any error details."
)
def get_document_job_status(
    job_id: str,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    service = DocumentService(db)
    job = service.get_job_status(job_id, owner_id=owner_id)
    if not job:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "error": {
                    "code": "JOB_NOT_FOUND",
                    "message": f"No processing job found with ID '{job_id}'."
                }
            }
        )
    return job


@router.get(
    "/documents",
    response_model=DocumentListResponse,
    summary="List Processed Documents",
    description="Retrieves a list of processed documents with status, confidence, and metadata for dashboard display."
)
def list_documents(
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=200),
    document_type: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    query: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    service = DocumentService(db)
    return service.list_documents(
        skip=skip,
        limit=limit,
        doc_type=document_type,
        status=status,
        query=query,
        owner_id=owner_id,
    )


@router.get(
    "/documents/{document_name:path}",
    response_model=ProcessedDocumentResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"}
    },
    summary="Retrieve Latest Processed Result by File Name",
    description="Fetches the most recently processed structured JSON output for a given document name."
)
def get_document_by_name(
    document_name: str,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    service = DocumentService(db)
    result = service.get_latest_by_name(document_name, owner_id=owner_id)
    if not result:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={
                "error": {
                    "code": "DOCUMENT_NOT_FOUND",
                    "message": f"No processed record found for document name '{document_name}'."
                }
            }
        )
    return result
