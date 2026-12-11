import time
from typing import Any, Callable, Dict, List, Optional

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.genai.financial_analysis.calculator import DeterministicFinancialAnalyzer
from backend.app.genai.rag.pipeline import RAGPipeline
from backend.app.genai.summarization.summarizer import SummarizationService
from backend.app.models.document import DocumentRecord
from backend.app.services.anomaly_service import AnomalyDetectionService


class DocRetrieveToolInput(BaseModel):
    document_ids: List[str] = Field(default_factory=list)
    owner_id: str = "default"


class ExtractionInspectToolInput(BaseModel):
    document_ids: List[str] = Field(default_factory=list)
    owner_id: str = "default"


class FinancialValidationToolInput(BaseModel):
    document_ids: List[str] = Field(default_factory=list)
    owner_id: str = "default"


class AnomalyScanToolInput(BaseModel):
    document_id: Optional[str] = None
    owner_id: str = "default"


class RAGSearchToolInput(BaseModel):
    query: str
    document_ids: List[str] = Field(default_factory=list)
    owner_id: str = "default"
    top_k: int = 5


def execute_logged_tool(
    tool_name: str,
    schema_model: type[BaseModel],
    raw_args: Dict[str, Any],
    fn: Callable[[BaseModel], Dict[str, Any]],
    logs: List[Dict[str, Any]],
    timeout_seconds: float = 15.0,
) -> Dict[str, Any]:
    """Validate tool inputs against schema, execute with timing/error capture, and append audit log."""
    validated = schema_model.model_validate(raw_args)
    start = time.time()
    try:
        output = fn(validated)
        elapsed_ms = int((time.time() - start) * 1000)
        if elapsed_ms > timeout_seconds * 1000:
            logs.append(
                {
                    "tool": tool_name,
                    "status": "WARNING_TIMEOUT_EXCEEDED",
                    "duration_ms": elapsed_ms,
                }
            )
        else:
            logs.append(
                {
                    "tool": tool_name,
                    "status": "SUCCESS",
                    "duration_ms": elapsed_ms,
                }
            )
        return output
    except Exception as exc:
        elapsed_ms = int((time.time() - start) * 1000)
        logs.append(
            {
                "tool": tool_name,
                "status": "ERROR",
                "duration_ms": elapsed_ms,
                "error": str(exc)[:240],
            }
        )
        raise


class AgentToolbox:
    """Controlled tool registry exposed to LangGraph financial agents."""

    def __init__(self, db: Session):
        self.db = db
        self.rag = RAGPipeline()
        self.analyzer = DeterministicFinancialAnalyzer()
        self.anomaly_service = AnomalyDetectionService()

    def retrieve_and_index_documents(self, args: DocRetrieveToolInput) -> Dict[str, Any]:
        q = self.db.query(DocumentRecord).filter(DocumentRecord.owner_id == args.owner_id)
        if args.document_ids:
            q = q.filter(DocumentRecord.id.in_(args.document_ids))
        docs = q.all()
        indexed_summary = []
        for d in docs:
            chunks_count = self.rag.ensure_document_indexed(self.db, d)
            indexed_summary.append(
                {
                    "document_id": d.id,
                    "document_name": d.document_name,
                    "document_type": d.document_type,
                    "page_count": d.page_count,
                    "processing_status": d.processing_status,
                    "overall_confidence": d.overall_confidence,
                    "rag_chunks_indexed": chunks_count,
                }
            )
        return {"documents": indexed_summary}

    def inspect_extracted_fields(self, args: ExtractionInspectToolInput) -> Dict[str, Any]:
        q = self.db.query(DocumentRecord).filter(DocumentRecord.owner_id == args.owner_id)
        if args.document_ids:
            q = q.filter(DocumentRecord.id.in_(args.document_ids))
        docs = q.all()
        extracted_reports = []
        for d in docs:
            missing = SummarizationService.detect_missing_fields(d.document_type, d.extracted_data or {})
            extracted_reports.append(
                {
                    "document_id": d.id,
                    "document_name": d.document_name,
                    "document_type": d.document_type,
                    "overall_confidence": d.overall_confidence,
                    "missing_fields": missing,
                    "extracted_data": d.extracted_data or {},
                }
            )
        return {"extractions": extracted_reports}

    def validate_financials(self, args: FinancialValidationToolInput) -> Dict[str, Any]:
        q = self.db.query(DocumentRecord).filter(DocumentRecord.owner_id == args.owner_id)
        if args.document_ids:
            q = q.filter(DocumentRecord.id.in_(args.document_ids))
        docs = q.all()
        validations = []
        for d in docs:
            analysis = self.analyzer.analyze(d.document_type, d.extracted_data or {})
            validations.append(
                {
                    "document_id": d.id,
                    "document_name": d.document_name,
                    "document_type": d.document_type,
                    "overall_status": analysis["validation"].get("overall_status"),
                    "issues": analysis["validation"].get("issues", []),
                    "calculations": analysis["calculations"],
                    "ratios": analysis["ratios"],
                }
            )
        return {"validations": validations}

    def detect_anomalies(self, args: AnomalyScanToolInput) -> Dict[str, Any]:
        return self.anomaly_service.analyze_corpus(
            db=self.db,
            owner_id=args.owner_id,
            target_document_id=args.document_id,
        )

    def rag_search(self, args: RAGSearchToolInput) -> Dict[str, Any]:
        hits = self.rag.retrieve(
            db=self.db,
            query=args.query,
            owner_id=args.owner_id,
            document_ids=args.document_ids or None,
            top_k=args.top_k,
        )
        return {
            "chunks": [
                {
                    "document_id": h.document_id,
                    "document_name": h.document_name,
                    "page_number": h.page_number,
                    "score": h.score,
                    "content": h.content,
                }
                for h in hits
            ]
        }
