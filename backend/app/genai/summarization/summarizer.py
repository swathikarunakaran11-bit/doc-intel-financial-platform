from datetime import datetime, timezone
from typing import Any, Dict, List

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.genai.llm.factory import get_llm_provider
from backend.app.genai.prompts.templates import PromptTemplates
from backend.app.models.document import DocumentRecord


class DocumentSummarySchema(BaseModel):
    executive_summary: str
    key_fields: Dict[str, Any] = Field(default_factory=dict)
    observations: List[str] = Field(default_factory=list)
    missing_fields: List[str] = Field(default_factory=list)
    validation_note: str = ""
    citations: List[str] = Field(default_factory=list)


class SummarizationService:
    """Generates strictly document-grounded structured summaries using cloud LLMs."""

    EXPECTED_FIELDS_BY_TYPE = {
        "invoice": [
            "vendor_name",
            "customer_name",
            "invoice_date",
            "invoice_number",
            "subtotal",
            "tax_amount",
            "total_amount",
            "cash_paid",
        ],
        "balance_sheet": [
            "entity_name",
            "total_assets",
            "total_liabilities",
            "total_equity",
            "total_capital_and_liabilities",
        ],
        "profit_and_loss": [
            "entity_name",
            "revenue",
            "total_income",
            "total_expenditure",
            "net_profit",
        ],
        "cash_flow_statement": [
            "entity_name",
            "operating_cash_flow",
            "investing_cash_flow",
            "financing_cash_flow",
            "net_change_in_cash",
        ],
    }

    @classmethod
    def detect_missing_fields(cls, document_type: str, extracted_data: Dict[str, Any]) -> List[str]:
        expected = cls.EXPECTED_FIELDS_BY_TYPE.get(document_type, [])
        missing: List[str] = []
        for field in expected:
            val = extracted_data.get(field)
            if val is None:
                missing.append(field)
            elif isinstance(val, dict) and "value" in val and val.get("value") is None:
                missing.append(field)
            elif isinstance(val, dict) and "value" not in val:
                # Period map: missing if all period values are None
                if not any(
                    isinstance(pv, dict) and pv.get("value") is not None
                    for pv in val.values()
                ):
                    missing.append(field)
        return missing

    def summarize_document(self, db: Session, record: DocumentRecord, force_refresh: bool = False) -> Dict[str, Any]:
        if record.genai_summary and not force_refresh:
            return record.genai_summary

        provider = get_llm_provider()

        pages = record.pages_text or []
        excerpt = "\n".join(
            f"[Page {p.get('page_number', 1)}]\n{p.get('text', '')}" for p in pages
        ).strip()
        if not excerpt:
            excerpt = "No raw OCR text stored; rely on structured extracted_data below."

        sys_prompt, usr_prompt = PromptTemplates.build_summary_prompt(
            document_name=record.document_name,
            document_type=record.document_type,
            extracted_data=record.extracted_data or {},
            validation_results=record.validation_results or {},
            text_excerpt=excerpt,
        )

        parsed, llm_resp = provider.generate_structured(
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            schema=DocumentSummarySchema,
        )

        det_missing = self.detect_missing_fields(record.document_type, record.extracted_data or {})
        merged_missing = list(dict.fromkeys(list(parsed.missing_fields) + det_missing))

        summary_payload = {
            "document_id": record.id,
            "document_name": record.document_name,
            "document_type": record.document_type,
            "executive_summary": parsed.executive_summary,
            "key_fields": parsed.key_fields,
            "observations": parsed.observations,
            "missing_fields": merged_missing,
            "validation_note": parsed.validation_note,
            "citations": parsed.citations,
            "provider": llm_resp.provider,
            "model": llm_resp.model,
            "latency_ms": llm_resp.latency_ms,
            "generated_at": datetime.now(timezone.utc).isoformat(),
        }

        record.genai_summary = summary_payload
        record.updated_at = datetime.now(timezone.utc)
        db.commit()
        return summary_payload
