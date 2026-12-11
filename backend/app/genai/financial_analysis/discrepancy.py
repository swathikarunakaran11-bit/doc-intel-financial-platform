from typing import Any, Dict, List

from pydantic import BaseModel, Field

from backend.app.genai.financial_analysis.calculator import DeterministicFinancialAnalyzer
from backend.app.genai.llm.factory import get_llm_provider
from backend.app.genai.prompts.templates import PromptTemplates
from backend.app.models.document import DocumentRecord


class DiscrepancyItemSchema(BaseModel):
    check_name: str
    explanation: str
    recommended_action: str


class DiscrepancyExplanationSchema(BaseModel):
    summary: str
    discrepancy_explanations: List[DiscrepancyItemSchema] = Field(default_factory=list)
    requires_human_review: bool = False


class DiscrepancyExplanationService:
    """Combines deterministic validation/ratio calculations with grounded LLM discrepancy explanations."""

    def __init__(self):
        self.analyzer = DeterministicFinancialAnalyzer()

    def explain(self, record: DocumentRecord) -> Dict[str, Any]:
        deterministic = self.analyzer.analyze(
            document_type=record.document_type,
            extracted_data=record.extracted_data or {},
        )
        provider = get_llm_provider()
        sys_p, usr_p = PromptTemplates.build_discrepancy_prompt(
            document_name=record.document_name,
            document_type=record.document_type,
            validation_results=deterministic["validation"],
            extracted_data=record.extracted_data or {},
        )
        parsed, llm_resp = provider.generate_structured(
            system_prompt=sys_p,
            user_prompt=usr_p,
            schema=DiscrepancyExplanationSchema,
        )
        return {
            "document_id": record.id,
            "document_name": record.document_name,
            "document_type": record.document_type,
            "deterministic_analysis": deterministic,
            "summary": parsed.summary,
            "discrepancy_explanations": [d.model_dump() for d in parsed.discrepancy_explanations],
            "requires_human_review": parsed.requires_human_review
            or deterministic["validation"].get("overall_status") == "FAIL",
            "provider": llm_resp.provider,
            "model": llm_resp.model,
            "latency_ms": llm_resp.latency_ms,
        }
