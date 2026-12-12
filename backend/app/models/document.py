import uuid
from datetime import datetime, timezone
from sqlalchemy import Column, String, Integer, Float, DateTime, JSON, Text, Boolean, ForeignKey
from backend.app.core.database import Base


class DocumentRecord(Base):
    __tablename__ = "documents"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String(64), index=True, nullable=False, default="default")
    document_name = Column(String(255), index=True, nullable=False)
    document_type = Column(String(50), index=True, nullable=False)
    file_type = Column(String(50), nullable=False)
    file_size = Column(Integer, nullable=False, default=0)
    page_count = Column(Integer, nullable=False, default=1)
    processing_status = Column(String(20), index=True, nullable=False, default="PASS")  # PASS | FAILED
    overall_confidence = Column(Float, nullable=True, default=1.0)

    # Complete JSON blobs
    file_validation = Column(JSON, nullable=False, default=dict)
    extracted_data = Column(JSON, nullable=False, default=dict)
    validation_results = Column(JSON, nullable=False, default=dict)
    processing_metadata = Column(JSON, nullable=False, default=dict)

    # GenAI 2.0 persisted artifacts
    pages_text = Column(JSON, nullable=False, default=list)
    genai_summary = Column(JSON, nullable=True)
    anomaly_results = Column(JSON, nullable=True)
    agent_status = Column(JSON, nullable=True)

    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            "id": self.id,
            "owner_id": self.owner_id or "default",
            "document_name": self.document_name,
            "document_type": self.document_type,
            "file_type": self.file_type,
            "file_size": self.file_size,
            "page_count": self.page_count,
            "processing_status": self.processing_status,
            "overall_confidence": round(self.overall_confidence, 2) if self.overall_confidence is not None else None,
            "file_validation": self.file_validation,
            "extracted_data": self.extracted_data,
            "validation": self.validation_results,
            "processing_metadata": self.processing_metadata,
            "pages_text": self.pages_text or [],
            "genai_summary": self.genai_summary,
            "anomaly_results": self.anomaly_results,
            "agent_status": self.agent_status,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class DocumentChunkRecord(Base):
    __tablename__ = "document_chunks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id = Column(String(36), ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False)
    owner_id = Column(String(64), index=True, nullable=False, default="default")
    document_name = Column(String(255), index=True, nullable=False)
    document_type = Column(String(50), index=True, nullable=False)
    chunk_index = Column(Integer, nullable=False, default=0)
    page_number = Column(Integer, nullable=False, default=1)
    content = Column(Text, nullable=False)
    metadata_json = Column(JSON, nullable=False, default=dict)
    embedding_json = Column(JSON, nullable=False, default=list)
    embedding_model = Column(String(128), nullable=False, default="all-MiniLM-L6-v2")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class ChatHistoryRecord(Base):
    __tablename__ = "chat_history"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String(64), index=True, nullable=False, default="default")
    owner_id = Column(String(64), index=True, nullable=False, default="default")
    document_ids_json = Column(JSON, nullable=False, default=list)
    role = Column(String(20), nullable=False)  # user | assistant
    content = Column(Text, nullable=False)
    citations_json = Column(JSON, nullable=False, default=list)
    metadata_json = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class AgentRunRecord(Base):
    __tablename__ = "agent_runs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    owner_id = Column(String(64), index=True, nullable=False, default="default")
    request_text = Column(Text, nullable=False)
    document_ids_json = Column(JSON, nullable=False, default=list)
    status = Column(String(30), index=True, nullable=False, default="RUNNING")  # RUNNING | NEEDS_REVIEW | COMPLETED | FAILED
    current_node = Column(String(64), nullable=True)
    state_json = Column(JSON, nullable=False, default=dict)
    logs_json = Column(JSON, nullable=False, default=list)
    human_review_required = Column(Boolean, nullable=False, default=False)
    human_review_status = Column(String(30), nullable=False, default="NOT_REQUIRED")  # NOT_REQUIRED | PENDING | APPROVED | REJECTED
    human_review_notes = Column(Text, nullable=True)
    final_report_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))


class DocumentJobRecord(Base):
    __tablename__ = "document_jobs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    document_id = Column(String(36), index=True, nullable=True)
    owner_id = Column(String(64), index=True, nullable=False, default="default")
    document_name = Column(String(255), nullable=False)
    document_type = Column(String(50), nullable=False)
    status = Column(String(30), index=True, nullable=False, default="queued")  # queued | ocr | extracting | validating | indexing | completed | failed
    progress_percent = Column(Integer, nullable=False, default=10)
    step_message = Column(String(255), nullable=False, default="Queued for processing")
    error_code = Column(String(64), nullable=True)
    error_message = Column(Text, nullable=True)
    result_json = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            "job_id": self.id,
            "document_id": self.document_id or "",
            "document_name": self.document_name,
            "document_type": self.document_type,
            "status": self.status,
            "progress_percent": int(self.progress_percent or 0),
            "step_message": self.step_message,
            "error": (
                {"code": self.error_code or "PROCESSING_ERROR", "message": self.error_message or "Processing failed"}
                if self.error_code or self.error_message
                else None
            ),
            "result": self.result_json,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
