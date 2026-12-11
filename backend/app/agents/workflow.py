from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.agents.tools import (
    AgentToolbox,
    AnomalyScanToolInput,
    DocRetrieveToolInput,
    ExtractionInspectToolInput,
    FinancialValidationToolInput,
    RAGSearchToolInput,
    execute_logged_tool,
)
from backend.app.core.logging import logger
from backend.app.genai.llm.base import LLMError, LLMNotConfiguredError
from backend.app.genai.llm.factory import get_llm_provider, get_llm_status
from backend.app.genai.prompts.templates import PromptTemplates
from backend.app.models.document import AgentRunRecord, DocumentRecord


class AgentAnalysisSchema(BaseModel):
    analysis_summary: str
    findings: List[str] = Field(default_factory=list)
    recommendations: List[str] = Field(default_factory=list)
    citations: List[str] = Field(default_factory=list)


class AgentWorkflowState(TypedDict):
    run_id: str
    owner_id: str
    request_text: str
    document_ids: List[str]
    next_node: str
    step_count: int
    max_steps: int
    retries: Dict[str, int]
    max_retries: int
    documents_meta: List[Dict[str, Any]]
    extractions: List[Dict[str, Any]]
    validations: List[Dict[str, Any]]
    anomaly_result: Dict[str, Any]
    retrieved_chunks: List[Dict[str, Any]]
    analysis_output: Dict[str, Any]
    final_report: Dict[str, Any]
    human_review_required: bool
    human_review_reasons: List[str]
    logs: List[Dict[str, Any]]
    error: Optional[str]


class FinancialAgentWorkflow:
    """
    Stateful LangGraph multi-agent orchestration workflow with 7 specialized agents:
    Supervisor -> Document Processing -> Extraction -> Validation -> Anomaly Detection -> Financial Analysis -> Reporting
    """

    def __init__(self, db: Session, max_steps: int = 14, max_retries: int = 1):
        self.db = db
        self.toolbox = AgentToolbox(db)
        self.max_steps = max_steps
        self.max_retries = max_retries
        self.graph = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(AgentWorkflowState)

        builder.add_node("supervisor", self._supervisor_node)
        builder.add_node("document_processing", self._document_processing_node)
        builder.add_node("extraction", self._extraction_node)
        builder.add_node("validation", self._validation_node)
        builder.add_node("anomaly_detection", self._anomaly_detection_node)
        builder.add_node("financial_analysis", self._financial_analysis_node)
        builder.add_node("reporting", self._reporting_node)

        builder.add_edge(START, "supervisor")
        builder.add_conditional_edges(
            "supervisor",
            lambda s: s["next_node"],
            {
                "document_processing": "document_processing",
                "extraction": "extraction",
                "validation": "validation",
                "anomaly_detection": "anomaly_detection",
                "financial_analysis": "financial_analysis",
                "reporting": "reporting",
                "end": END,
            },
        )
        for worker in (
            "document_processing",
            "extraction",
            "validation",
            "anomaly_detection",
            "financial_analysis",
        ):
            builder.add_edge(worker, "supervisor")
        builder.add_edge("reporting", END)

        return builder.compile()

    # -------------------------------------------------------------------------
    # Agent Nodes
    # -------------------------------------------------------------------------
    def _supervisor_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        step_count = state["step_count"] + 1
        logs = list(state["logs"])

        if step_count > state["max_steps"]:
            logs.append(
                {
                    "agent": "SupervisorAgent",
                    "action": "loop_guard_triggered",
                    "step": step_count,
                }
            )
            return {
                "step_count": step_count,
                "next_node": "reporting",
                "human_review_required": True,
                "human_review_reasons": state["human_review_reasons"] + ["Max agent steps reached (loop guard)."],
                "logs": logs,
            }

        if state.get("error"):
            logs.append(
                {
                    "agent": "SupervisorAgent",
                    "action": "halt_to_reporting_on_error",
                    "error": state["error"],
                }
            )
            return {"step_count": step_count, "next_node": "reporting", "logs": logs}

        if not state.get("documents_meta"):
            next_node = "document_processing"
        elif not state.get("extractions"):
            next_node = "extraction"
        elif not state.get("validations"):
            next_node = "validation"
        elif not state.get("anomaly_result"):
            next_node = "anomaly_detection"
        elif not state.get("analysis_output"):
            next_node = "financial_analysis"
        else:
            next_node = "reporting"

        logs.append({"agent": "SupervisorAgent", "routed_to": next_node, "step": step_count})
        return {"step_count": step_count, "next_node": next_node, "logs": logs}

    def _document_processing_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        logs = list(state["logs"])
        try:
            res = execute_logged_tool(
                "retrieve_and_index_documents",
                DocRetrieveToolInput,
                {"document_ids": state["document_ids"], "owner_id": state["owner_id"]},
                self.toolbox.retrieve_and_index_documents,
                logs,
            )
            docs_meta = res.get("documents", [])
            if not docs_meta:
                return {
                    "documents_meta": [],
                    "error": "No authorized documents found to analyze.",
                    "human_review_required": True,
                    "human_review_reasons": state["human_review_reasons"] + ["No authorized documents found."],
                    "logs": logs,
                }
            logs.append({"agent": "DocumentProcessingAgent", "documents_loaded": len(docs_meta)})
            return {"documents_meta": docs_meta, "logs": logs}
        except Exception as exc:
            return self._handle_retry_or_fail("document_processing", exc, state, logs)

    def _extraction_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        logs = list(state["logs"])
        try:
            doc_ids = [d["document_id"] for d in state["documents_meta"]]
            res = execute_logged_tool(
                "inspect_extracted_fields",
                ExtractionInspectToolInput,
                {"document_ids": doc_ids, "owner_id": state["owner_id"]},
                self.toolbox.inspect_extracted_fields,
                logs,
            )
            extractions = res.get("extractions", [])
            reasons = list(state["human_review_reasons"])
            review_req = state["human_review_required"]
            for ex in extractions:
                if (ex.get("overall_confidence") or 1.0) < 0.80:
                    review_req = True
                    reasons.append(
                        f"Low extraction confidence ({ex.get('overall_confidence')}) on '{ex['document_name']}'."
                    )
                if ex.get("missing_fields"):
                    reasons.append(
                        f"Missing fields on '{ex['document_name']}': {', '.join(ex['missing_fields'][:5])}"
                    )
            logs.append({"agent": "ExtractionAgent", "inspected_count": len(extractions)})
            return {
                "extractions": extractions,
                "human_review_required": review_req,
                "human_review_reasons": reasons,
                "logs": logs,
            }
        except Exception as exc:
            return self._handle_retry_or_fail("extraction", exc, state, logs)

    def _validation_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        logs = list(state["logs"])
        try:
            doc_ids = [d["document_id"] for d in state["documents_meta"]]
            res = execute_logged_tool(
                "validate_financials",
                FinancialValidationToolInput,
                {"document_ids": doc_ids, "owner_id": state["owner_id"]},
                self.toolbox.validate_financials,
                logs,
            )
            validations = res.get("validations", [])
            reasons = list(state["human_review_reasons"])
            review_req = state["human_review_required"]
            for val in validations:
                if val.get("overall_status") == "FAIL":
                    review_req = True
                    reasons.append(f"Deterministic math validation failed on '{val['document_name']}'.")
            logs.append({"agent": "ValidationAgent", "validated_count": len(validations)})
            return {
                "validations": validations,
                "human_review_required": review_req,
                "human_review_reasons": reasons,
                "logs": logs,
            }
        except Exception as exc:
            return self._handle_retry_or_fail("validation", exc, state, logs)

    def _anomaly_detection_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        logs = list(state["logs"])
        try:
            target_id = state["document_ids"][0] if len(state["document_ids"]) == 1 else None
            res = execute_logged_tool(
                "detect_anomalies",
                AnomalyScanToolInput,
                {"document_id": target_id, "owner_id": state["owner_id"]},
                self.toolbox.detect_anomalies,
                logs,
            )
            reasons = list(state["human_review_reasons"])
            review_req = state["human_review_required"]
            doc_id_set = {d["document_id"] for d in state["documents_meta"]}
            for item in res.get("results", []):
                if item["document_id"] in doc_id_set and item.get("is_anomaly"):
                    review_req = True
                    reasons.append(
                        f"Statistical outlier flagged by Isolation Forest on '{item['document_name']}' "
                        f"(score={item['anomaly_score']})."
                    )
            logs.append({"agent": "AnomalyDetectionAgent", "status": res.get("status")})
            return {
                "anomaly_result": res,
                "human_review_required": review_req,
                "human_review_reasons": reasons,
                "logs": logs,
            }
        except Exception as exc:
            return self._handle_retry_or_fail("anomaly_detection", exc, state, logs)

    def _financial_analysis_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        logs = list(state["logs"])
        doc_ids = [d["document_id"] for d in state["documents_meta"]]

        rag_res = execute_logged_tool(
            "rag_search",
            RAGSearchToolInput,
            {"query": state["request_text"], "document_ids": doc_ids, "owner_id": state["owner_id"], "top_k": 5},
            self.toolbox.rag_search,
            logs,
            timeout_seconds=45.0,
        )
        chunks = rag_res.get("chunks", [])

        # Keep anomaly summary compact for prompt
        compact_anomaly = {
            "status": state["anomaly_result"].get("status"),
            "sample_count": state["anomaly_result"].get("sample_count"),
            "anomaly_count": state["anomaly_result"].get("anomaly_count"),
            "disclaimer": state["anomaly_result"].get("disclaimer"),
            "flagged": [
                r for r in state["anomaly_result"].get("results", [])
                if r["document_id"] in set(doc_ids) and (r.get("is_anomaly") or r.get("risk_level") != "normal")
            ],
        }

        try:
            provider = get_llm_provider()
            sys_p, usr_p = PromptTemplates.build_agent_analysis_prompt(
                request_text=state["request_text"],
                documents_meta=state["documents_meta"],
                validation_summary=state["validations"],
                anomaly_summary=compact_anomaly,
                retrieved_chunks=chunks,
            )
            parsed, llm_resp = provider.generate_structured(
                system_prompt=sys_p,
                user_prompt=usr_p,
                schema=AgentAnalysisSchema,
            )
            analysis_output = {
                "llm_used": True,
                "provider": llm_resp.provider,
                "model": llm_resp.model,
                "latency_ms": llm_resp.latency_ms,
                "analysis_summary": parsed.analysis_summary,
                "findings": parsed.findings,
                "recommendations": parsed.recommendations,
                "citations": parsed.citations,
            }
            logs.append({"agent": "FinancialAnalysisAgent", "status": "LLM_SYNTHESIS_COMPLETE"})
            return {"retrieved_chunks": chunks, "analysis_output": analysis_output, "logs": logs}

        except LLMNotConfiguredError as exc:
            status_info = get_llm_status()
            analysis_output = {
                "llm_used": False,
                "status": "not_configured",
                "setup_message": exc.message,
                "llm_config": status_info,
                "analysis_summary": (
                    "Deterministic validation and ML anomaly steps completed, but LLM narrative synthesis "
                    "was skipped because no cloud LLM API key is configured."
                ),
                "findings": [
                    f"{v['document_name']}: validation={v['overall_status']}" for v in state["validations"]
                ],
                "recommendations": [exc.message],
                "citations": [f"{c['document_name']} p.{c['page_number']}" for c in chunks],
            }
            logs.append({"agent": "FinancialAnalysisAgent", "status": "SKIPPED_LLM_NOT_CONFIGURED"})
            return {"retrieved_chunks": chunks, "analysis_output": analysis_output, "logs": logs}

        except LLMError as exc:
            retries = dict(state["retries"])
            cur_retry = retries.get("financial_analysis", 0)
            if cur_retry < state["max_retries"]:
                retries["financial_analysis"] = cur_retry + 1
                logs.append({"agent": "FinancialAnalysisAgent", "status": "RETRYING", "error": exc.message})
                return {"retries": retries, "logs": logs}
            analysis_output = {
                "llm_used": False,
                "status": "llm_error",
                "error": exc.message,
                "analysis_summary": f"LLM analysis failed after retries ({exc.message}). Deterministic outputs are preserved.",
                "findings": [
                    f"{v['document_name']}: validation={v['overall_status']}" for v in state["validations"]
                ],
                "recommendations": ["Review deterministic calculations and retry LLM synthesis."],
                "citations": [f"{c['document_name']} p.{c['page_number']}" for c in chunks],
            }
            logs.append({"agent": "FinancialAnalysisAgent", "status": "FAILED_AFTER_RETRIES", "error": exc.message})
            return {
                "retrieved_chunks": chunks,
                "analysis_output": analysis_output,
                "human_review_required": True,
                "human_review_reasons": state["human_review_reasons"] + [f"LLM analysis failed: {exc.message}"],
                "logs": logs,
            }

    def _reporting_node(self, state: AgentWorkflowState) -> Dict[str, Any]:
        logs = list(state["logs"])
        doc_id_set = {d["document_id"] for d in state["documents_meta"]}
        relevant_anomalies = [
            r for r in state["anomaly_result"].get("results", []) if r["document_id"] in doc_id_set
        ]
        report = {
            "run_id": state["run_id"],
            "request_text": state["request_text"],
            "documents_analyzed": state["documents_meta"],
            "validation_summary": [
                {
                    "document_name": v["document_name"],
                    "overall_status": v["overall_status"],
                    "issues": v["issues"],
                    "ratios": v["ratios"],
                }
                for v in state["validations"]
            ],
            "anomaly_detection": {
                "status": state["anomaly_result"].get("status"),
                "sample_count": state["anomaly_result"].get("sample_count"),
                "disclaimer": state["anomaly_result"].get("disclaimer"),
                "documents": relevant_anomalies,
            },
            "financial_analysis": state["analysis_output"],
            "retrieved_sources": [
                {
                    "document_name": c["document_name"],
                    "page_number": c["page_number"],
                    "score": c["score"],
                }
                for c in state["retrieved_chunks"]
            ],
            "human_review_required": state["human_review_required"],
            "human_review_reasons": list(dict.fromkeys(state["human_review_reasons"])),
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }
        logs.append({"agent": "ReportingAgent", "human_review_required": state["human_review_required"]})
        return {"final_report": report, "logs": logs}

    def _handle_retry_or_fail(
        self,
        node_name: str,
        exc: Exception,
        state: AgentWorkflowState,
        logs: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        retries = dict(state["retries"])
        cur = retries.get(node_name, 0)
        if cur < state["max_retries"]:
            retries[node_name] = cur + 1
            logs.append({"agent": node_name, "status": "RETRYING", "error": str(exc)[:200]})
            return {"retries": retries, "logs": logs}
        logs.append({"agent": node_name, "status": "FAILED", "error": str(exc)[:200]})
        return {
            "error": f"{node_name} failed: {exc}",
            "human_review_required": True,
            "human_review_reasons": state["human_review_reasons"] + [f"{node_name} error: {exc}"],
            "logs": logs,
        }

    # -------------------------------------------------------------------------
    # Public Execution & Human-in-the-Loop APIs
    # -------------------------------------------------------------------------
    def run(
        self,
        request_text: str,
        document_ids: Optional[List[str]] = None,
        owner_id: str = "default",
    ) -> Dict[str, Any]:
        run_record = AgentRunRecord(
            owner_id=owner_id,
            request_text=request_text,
            document_ids_json=document_ids or [],
            status="RUNNING",
            current_node="supervisor",
        )
        self.db.add(run_record)
        self.db.commit()
        self.db.refresh(run_record)

        initial_state: AgentWorkflowState = {
            "run_id": run_record.id,
            "owner_id": owner_id,
            "request_text": request_text,
            "document_ids": document_ids or [],
            "next_node": "document_processing",
            "step_count": 0,
            "max_steps": self.max_steps,
            "retries": {},
            "max_retries": self.max_retries,
            "documents_meta": [],
            "extractions": [],
            "validations": [],
            "anomaly_result": {},
            "retrieved_chunks": [],
            "analysis_output": {},
            "final_report": {},
            "human_review_required": False,
            "human_review_reasons": [],
            "logs": [],
            "error": None,
        }

        final_state = self.graph.invoke(initial_state)

        status_str = "FAILED" if final_state.get("error") else (
            "NEEDS_REVIEW" if final_state.get("human_review_required") else "COMPLETED"
        )
        review_status = "PENDING" if final_state.get("human_review_required") else "NOT_REQUIRED"

        run_record.status = status_str
        run_record.current_node = "reporting"
        run_record.state_json = {
            "step_count": final_state.get("step_count"),
            "human_review_reasons": final_state.get("human_review_reasons", []),
            "error": final_state.get("error"),
        }
        run_record.logs_json = final_state.get("logs", [])
        run_record.human_review_required = bool(final_state.get("human_review_required", False))
        run_record.human_review_status = review_status
        run_record.final_report_json = final_state.get("final_report", {})
        run_record.updated_at = datetime.now(timezone.utc)

        # Update document-level agent_status badge
        for meta in final_state.get("documents_meta", []):
            doc_rec = self.db.query(DocumentRecord).filter(DocumentRecord.id == meta["document_id"]).first()
            if doc_rec:
                doc_rec.agent_status = {
                    "run_id": run_record.id,
                    "status": status_str,
                    "human_review_required": run_record.human_review_required,
                    "human_review_status": review_status,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }

        self.db.commit()
        self.db.refresh(run_record)
        logger.info(f"LangGraph workflow run {run_record.id} finished with status={status_str}")
        return self.serialize_run(run_record)

    @staticmethod
    def submit_human_review(
        db: Session,
        run_id: str,
        owner_id: str,
        decision: str,
        notes: str = "",
    ) -> Optional[Dict[str, Any]]:
        rec = (
            db.query(AgentRunRecord)
            .filter(AgentRunRecord.id == run_id, AgentRunRecord.owner_id == owner_id)
            .first()
        )
        if not rec:
            return None
        norm = decision.strip().upper()
        if norm not in ("APPROVED", "REJECTED"):
            raise ValueError("Decision must be APPROVED or REJECTED.")
        rec.human_review_status = norm
        rec.human_review_notes = notes
        rec.status = "COMPLETED" if norm == "APPROVED" else "REJECTED"
        rec.logs_json = list(rec.logs_json or []) + [
            {
                "agent": "HumanReviewer",
                "decision": norm,
                "notes": notes,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ]
        rec.updated_at = datetime.now(timezone.utc)

        # Propagate review decision to linked documents
        for did in rec.document_ids_json or []:
            doc = db.query(DocumentRecord).filter(DocumentRecord.id == did).first()
            if doc and isinstance(doc.agent_status, dict) and doc.agent_status.get("run_id") == rec.id:
                doc.agent_status = {
                    **doc.agent_status,
                    "status": rec.status,
                    "human_review_status": norm,
                    "human_review_notes": notes,
                }

        db.commit()
        db.refresh(rec)
        return FinancialAgentWorkflow.serialize_run(rec)

    @staticmethod
    def serialize_run(rec: AgentRunRecord) -> Dict[str, Any]:
        return {
            "run_id": rec.id,
            "owner_id": rec.owner_id,
            "request_text": rec.request_text,
            "document_ids": rec.document_ids_json or [],
            "status": rec.status,
            "current_node": rec.current_node,
            "human_review_required": rec.human_review_required,
            "human_review_status": rec.human_review_status,
            "human_review_notes": rec.human_review_notes,
            "logs": rec.logs_json or [],
            "report": rec.final_report_json or {},
            "created_at": rec.created_at.isoformat() if rec.created_at else None,
            "updated_at": rec.updated_at.isoformat() if rec.updated_at else None,
        }
