from typing import List, Optional, Tuple
from datetime import datetime, timezone
from sqlalchemy.orm import Session
from sqlalchemy import desc
from backend.app.models.document import DocumentRecord


class DocumentRepository:
    def __init__(self, db: Session):
        self.db = db

    def save_or_update(
        self,
        document_name: str,
        document_type: str,
        file_type: str,
        file_size: int,
        page_count: int,
        processing_status: str,
        overall_confidence: Optional[float],
        file_validation: dict,
        extracted_data: dict,
        validation_results: dict,
        processing_metadata: dict,
        pages_text: Optional[list] = None,
        owner_id: str = "default",
    ) -> DocumentRecord:
        existing = (
            self.db.query(DocumentRecord)
            .filter(
                DocumentRecord.document_name == document_name,
                DocumentRecord.owner_id == owner_id,
            )
            .order_by(desc(DocumentRecord.created_at))
            .first()
        )

        if existing:
            existing.document_type = document_type
            existing.file_type = file_type
            existing.file_size = file_size
            existing.page_count = page_count
            existing.processing_status = processing_status
            existing.overall_confidence = overall_confidence
            existing.file_validation = file_validation
            existing.extracted_data = extracted_data
            existing.validation_results = validation_results
            existing.processing_metadata = processing_metadata
            existing.pages_text = pages_text or []
            existing.genai_summary = None  # invalidate stale summary on re-upload
            existing.updated_at = datetime.now(timezone.utc)
            self.db.commit()
            self.db.refresh(existing)
            return existing

        record = DocumentRecord(
            owner_id=owner_id,
            document_name=document_name,
            document_type=document_type,
            file_type=file_type,
            file_size=file_size,
            page_count=page_count,
            processing_status=processing_status,
            overall_confidence=overall_confidence,
            file_validation=file_validation,
            extracted_data=extracted_data,
            validation_results=validation_results,
            processing_metadata=processing_metadata,
            pages_text=pages_text or [],
        )
        self.db.add(record)
        self.db.commit()
        self.db.refresh(record)
        return record

    def get_by_name(self, document_name: str, owner_id: str = "default") -> Optional[DocumentRecord]:
        return (
            self.db.query(DocumentRecord)
            .filter(
                DocumentRecord.document_name == document_name,
                DocumentRecord.owner_id == owner_id,
            )
            .order_by(desc(DocumentRecord.created_at))
            .first()
        )

    def get_by_id(self, doc_id: str, owner_id: Optional[str] = None) -> Optional[DocumentRecord]:
        q = self.db.query(DocumentRecord).filter(DocumentRecord.id == doc_id)
        if owner_id is not None:
            q = q.filter(DocumentRecord.owner_id == owner_id)
        return q.first()

    def get_by_id_or_name(self, identifier: str, owner_id: str = "default") -> Optional[DocumentRecord]:
        rec = self.get_by_id(identifier, owner_id=owner_id)
        if rec:
            return rec
        return self.get_by_name(identifier, owner_id=owner_id)

    def list_all(
        self,
        skip: int = 0,
        limit: int = 50,
        doc_type: Optional[str] = None,
        status: Optional[str] = None,
        query: Optional[str] = None,
        owner_id: str = "default",
    ) -> Tuple[List[DocumentRecord], int]:
        q = self.db.query(DocumentRecord).filter(DocumentRecord.owner_id == owner_id)
        if doc_type:
            q = q.filter(DocumentRecord.document_type == doc_type)
        if status:
            q = q.filter(DocumentRecord.processing_status == status)
        if query:
            q = q.filter(DocumentRecord.document_name.ilike(f"%{query}%"))

        total = q.count()
        items = q.order_by(desc(DocumentRecord.created_at)).offset(skip).limit(limit).all()
        return items, total

    def delete_by_id(self, doc_id: str, owner_id: str = "default") -> bool:
        rec = self.get_by_id(doc_id, owner_id=owner_id)
        if rec:
            self.db.delete(rec)
            self.db.commit()
            return True
        return False
