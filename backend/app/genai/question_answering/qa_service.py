from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from backend.app.genai.rag.pipeline import RAGPipeline
from backend.app.models.document import ChatHistoryRecord


class DocumentQAService:
    """Conversational document-grounded Q&A with persistent scoped chat history."""

    def __init__(self, rag_pipeline: Optional[RAGPipeline] = None):
        self.rag = rag_pipeline or RAGPipeline()

    def ask(
        self,
        db: Session,
        question: str,
        owner_id: str = "default",
        session_id: str = "default",
        document_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        history_rows = (
            db.query(ChatHistoryRecord)
            .filter(
                ChatHistoryRecord.owner_id == owner_id,
                ChatHistoryRecord.session_id == session_id,
            )
            .order_by(ChatHistoryRecord.created_at.asc())
            .limit(20)
            .all()
        )
        history = [{"role": r.role, "content": r.content} for r in history_rows]

        result = self.rag.answer_question(
            db=db,
            question=question,
            owner_id=owner_id,
            document_ids=document_ids,
            chat_history=history,
        )

        # Persist user & assistant turns
        user_msg = ChatHistoryRecord(
            session_id=session_id,
            owner_id=owner_id,
            document_ids_json=document_ids or [],
            role="user",
            content=question,
            citations_json=[],
            metadata_json={},
        )
        assistant_msg = ChatHistoryRecord(
            session_id=session_id,
            owner_id=owner_id,
            document_ids_json=document_ids or [],
            role="assistant",
            content=result["answer"],
            citations_json=result.get("sources", []),
            metadata_json={
                "answered_from_context": result.get("answered_from_context", False),
                "provider": result.get("provider"),
                "model": result.get("model"),
                "llm_used": result.get("llm_used", False),
            },
        )
        db.add(user_msg)
        db.add(assistant_msg)
        db.commit()

        result["session_id"] = session_id
        return result

    @staticmethod
    def get_history(
        db: Session,
        owner_id: str = "default",
        session_id: str = "default",
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        rows = (
            db.query(ChatHistoryRecord)
            .filter(
                ChatHistoryRecord.owner_id == owner_id,
                ChatHistoryRecord.session_id == session_id,
            )
            .order_by(ChatHistoryRecord.created_at.asc())
            .limit(limit)
            .all()
        )
        return [
            {
                "id": r.id,
                "session_id": r.session_id,
                "role": r.role,
                "content": r.content,
                "citations": r.citations_json or [],
                "document_ids": r.document_ids_json or [],
                "metadata": r.metadata_json or {},
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]
