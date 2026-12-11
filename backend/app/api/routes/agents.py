from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.core.database import get_db
from backend.app.core.logging import logger
from backend.app.core.security import get_current_owner
from backend.app.models.document import AgentRunRecord

router = APIRouter()


class AgentAnalyzeRequest(BaseModel):
    request_text: str = Field(..., min_length=3, max_length=2000)
    document_ids: Optional[List[str]] = None


class HumanReviewRequest(BaseModel):
    decision: str = Field(..., description="APPROVED | REJECTED")
    notes: str = Field(default="", max_length=1000)


@router.post(
    "/agents/analyze",
    summary="Run Stateful LangGraph Multi-Agent Analysis",
    description="Executes the Supervisor-routed LangGraph workflow (Document Processing -> Extraction -> Validation -> ML Anomaly -> Financial Analysis -> Reporting).",
)
def run_agent_workflow(
    payload: AgentAnalyzeRequest,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    from backend.app.agents.workflow import FinancialAgentWorkflow

    try:
        workflow = FinancialAgentWorkflow(db=db)
        return workflow.run(
            request_text=payload.request_text.strip(),
            document_ids=payload.document_ids or [],
            owner_id=owner_id,
        )
    except Exception as exc:
        logger.error(f"Agent workflow execution error: {exc}", exc_info=True)
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"error": {"code": "AGENT_WORKFLOW_ERROR", "message": f"Agent workflow failed: {str(exc)[:200]}"}},
        )


@router.get(
    "/agents/runs",
    summary="List LangGraph Agent Workflow Runs",
)
def list_agent_runs(
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    from backend.app.agents.workflow import FinancialAgentWorkflow

    rows = (
        db.query(AgentRunRecord)
        .filter(AgentRunRecord.owner_id == owner_id)
        .order_by(AgentRunRecord.created_at.desc())
        .limit(limit)
        .all()
    )
    return {
        "total": len(rows),
        "items": [FinancialAgentWorkflow.serialize_run(r) for r in rows],
    }


@router.get(
    "/agents/runs/{run_id}",
    summary="Get LangGraph Agent Workflow Run Details",
)
def get_agent_run(
    run_id: str,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    from backend.app.agents.workflow import FinancialAgentWorkflow

    rec = (
        db.query(AgentRunRecord)
        .filter(AgentRunRecord.id == run_id, AgentRunRecord.owner_id == owner_id)
        .first()
    )
    if not rec:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": {"code": "AGENT_RUN_NOT_FOUND", "message": f"Run '{run_id}' not found."}},
        )
    return FinancialAgentWorkflow.serialize_run(rec)


@router.post(
    "/agents/runs/{run_id}/review",
    summary="Submit Human-in-the-Loop Review Decision",
    description="Approve or reject a LangGraph agent workflow run flagged for human review.",
)
def review_agent_run(
    run_id: str,
    payload: HumanReviewRequest,
    db: Session = Depends(get_db),
    owner_id: str = Depends(get_current_owner),
):
    from backend.app.agents.workflow import FinancialAgentWorkflow

    try:
        updated = FinancialAgentWorkflow.submit_human_review(
            db=db,
            run_id=run_id,
            owner_id=owner_id,
            decision=payload.decision,
            notes=payload.notes,
        )
    except ValueError as ve:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"error": {"code": "INVALID_REVIEW_DECISION", "message": str(ve)}},
        )
    if not updated:
        return JSONResponse(
            status_code=status.HTTP_404_NOT_FOUND,
            content={"error": {"code": "AGENT_RUN_NOT_FOUND", "message": f"Run '{run_id}' not found."}},
        )
    return updated
