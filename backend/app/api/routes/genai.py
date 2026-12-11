from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.core.database import get_db
from backend.app.core.logging import logger
from backend.app.core.security import get_current_owner
from backend.app.genai.financial_analysis.calculator import DeterministicFinancialAnalyzer
from backend.app.genai.financial_analysis.comparison import MultiDocumentComparisonService
from backend.app.genai.financial_analysis.discrepancy import DiscrepancyExplanationService
from backend.app.genai.llm.base import LLMError
from backend.app.genai.llm.factory import get_llm_status
from backend.app.genai.question_answering.qa_service import DocumentQAService
from backend.app.genai.retrieval.vector_store import SQLiteHybridVectorStore
from backend.app.genai.summarization.summarizer import SummarizationService
from backend.app.repositories.document_repository import DocumentRepository
from backend.app.services.anomaly_service import AnomalyDetectionService

router = APIRouter()


class SummarizeRequest(BaseModel):
    force_refresh: bool = False


class QARequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=2000)
    document_ids: Optional[List[str]] = None
    session_id: str = "default"


class CompareRequest(BaseModel):
    document_ids: List[str] = Field(..., min_length=2)
    include_llm_explanation: bool = True


def _llm_error_response(exc: LLMError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message}},
    )


def _not_found_response(identifier: str) -> JSONResponse:
    return JSONResponse(
        status_code=status.HTTP_404_NOT_FOUND,
        content={
            "error": {
                "code": "DOCUMENT_NOT_FOUND",
                "message": f"No authorized document found for '{identifier}'.",
            }
        },
    )


@router.get(
    "/genai/status",
    summary="GenAI Provider & RAG Vector Store Status",
    description="Returns non-sensitive cloud LLM provider status, setup instructions if unconfigured, and RAG vector index statistics.",
)
def genai_status(
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    llm_info = get_llm_status()
    vector_store = SQLiteHybridVectorStore()
    chunk_count = vector_store.count_chunks(db=db, owner_id=owner_id)
    return {
        **llm_info,
        "indexed_chunks": chunk_count,
        "owner_id": owner_id,
    }


@router.post(
    "/documents/compare",
    summary="Compare Multiple Financial Documents",
    description="Performs deterministic Python numerical comparison across 2+ authorized documents and optionally generates an LLM explanation.",
)
def compare_documents(
    payload: CompareRequest,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    service = MultiDocumentComparisonService()
    try:
        return service.compare_documents(
            db=db,
            document_ids=payload.document_ids,
            owner_id=owner_id,
            include_llm_explanation=payload.include_llm_explanation,
        )
    except ValueError as ve:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": {"code": "INVALID_COMPARISON_REQUEST", "message": str(ve)}},
        )
    except LLMError as exc:
        return _llm_error_response(exc)


@router.post(
    "/documents/{doc_identifier}/summarize",
    summary="Generate Grounded GenAI Document Summary",
    description="Generates a strictly document-grounded financial summary via the configured cloud LLM.",
)
def summarize_document(
    doc_identifier: str,
    payload: SummarizeRequest = SummarizeRequest(),
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    repo = DocumentRepository(db)
    record = repo.get_by_id_or_name(doc_identifier, owner_id=owner_id)
    if not record:
        return _not_found_response(doc_identifier)

    try:
        return SummarizationService().summarize_document(
            db=db,
            record=record,
            force_refresh=payload.force_refresh,
        )
    except LLMError as exc:
        logger.warning(f"Summarize LLM error ({exc.code}): {exc.message}")
        return _llm_error_response(exc)
    except Exception as exc:
        logger.error(f"Unexpected summarization error: {exc}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": {"code": "SUMMARIZATION_ERROR", "message": f"Failed to summarize document: {str(exc)[:200]}"}},
        )


@router.post(
    "/documents/{doc_identifier}/explain-discrepancies",
    summary="Explain Financial Discrepancies & Validations",
    description="Runs deterministic financial calculations and asks the LLM to explain discrepancies without performing unsupported math.",
)
def explain_discrepancies(
    doc_identifier: str,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    repo = DocumentRepository(db)
    record = repo.get_by_id_or_name(doc_identifier, owner_id=owner_id)
    if not record:
        return _not_found_response(doc_identifier)

    try:
        return DiscrepancyExplanationService().explain(record)
    except LLMError as exc:
        logger.warning(f"Explain discrepancies LLM error ({exc.code}): {exc.message}")
        return _llm_error_response(exc)
    except Exception as exc:
        logger.error(f"Unexpected discrepancy explanation error: {exc}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": {"code": "EXPLANATION_ERROR", "message": f"Failed to explain discrepancies: {str(exc)[:200]}"}},
        )


@router.get(
    "/documents/{doc_identifier}/calculations",
    summary="Deterministic Financial Calculations & Ratios",
    description="Returns deterministic Python validation checks and financial ratios with input values, formula, expected, actual, and difference.",
)
def get_deterministic_calculations(
    doc_identifier: str,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    repo = DocumentRepository(db)
    record = repo.get_by_id_or_name(doc_identifier, owner_id=owner_id)
    if not record:
        return _not_found_response(doc_identifier)

    analysis = DeterministicFinancialAnalyzer().analyze(
        document_type=record.document_type,
        extracted_data=record.extracted_data or {},
    )
    return {
        "document_id": record.id,
        "document_name": record.document_name,
        "document_type": record.document_type,
        **analysis,
    }


@router.post(
    "/qa/ask",
    summary="Ask Natural-Language Questions over Documents (RAG)",
    description="Retrieves relevant document chunks via hybrid semantic+lexical search and generates a grounded answer with source references.",
)
def ask_question(
    payload: QARequest,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    service = DocumentQAService()
    try:
        return service.ask(
            db=db,
            question=payload.question.strip(),
            owner_id=owner_id,
            session_id=payload.session_id,
            document_ids=payload.document_ids,
        )
    except LLMError as exc:
        logger.warning(f"Q&A LLM error ({exc.code}): {exc.message}")
        return _llm_error_response(exc)
    except Exception as exc:
        logger.error(f"Unexpected Q&A error: {exc}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": {"code": "QA_ERROR", "message": f"Question answering failed: {str(exc)[:200]}"}},
        )


@router.get(
    "/qa/history",
    summary="Get Scoped Q&A Chat History",
    description="Retrieves persisted Q&A chat turns and source citations for a session.",
)
def get_qa_history(
    session_id: str = Query("default"),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    items = DocumentQAService.get_history(
        db=db,
        owner_id=owner_id,
        session_id=session_id,
        limit=limit,
    )
    return {"session_id": session_id, "items": items}


@router.post(
    "/ml/anomalies/scan",
    summary="Run Isolation Forest Anomaly Detection",
    description="Evaluates uploaded documents using Scikit-learn Isolation Forest. Statistical outliers are not proof of fraud.",
)
def scan_anomalies(
    target_document_id: Optional[str] = Query(None),
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    return AnomalyDetectionService().analyze_corpus(
        db=db,
        owner_id=owner_id,
        target_document_id=target_document_id,
    )


@router.get(
    "/documents/{doc_identifier}/anomalies",
    summary="Get Anomaly Analysis for Document",
    description="Runs or returns Isolation Forest anomaly analysis scoped to the specified document.",
)
def get_document_anomalies(
    doc_identifier: str,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    repo = DocumentRepository(db)
    record = repo.get_by_id_or_name(doc_identifier, owner_id=owner_id)
    if not record:
        return _not_found_response(doc_identifier)

    return AnomalyDetectionService().analyze_corpus(
        db=db,
        owner_id=owner_id,
        target_document_id=record.id,
    )
