from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.genai.llm.base import LLMNotConfiguredError
from backend.app.genai.llm.factory import get_llm_provider, get_llm_status
from backend.app.genai.prompts.templates import PromptTemplates
from backend.app.models.document import DocumentRecord
from backend.app.services.financial_validation_service import FinancialValidationService


class ComparisonNarrativeSchema(BaseModel):
    narrative_summary: str
    key_changes: List[str] = Field(default_factory=list)
    risks_or_flags: List[str] = Field(default_factory=list)
    missing_for_comparison: List[str] = Field(default_factory=list)


class MultiDocumentComparisonService:
    """Compares 2+ financial documents deterministically in Python, with LLM explanation."""

    def compare_documents(
        self,
        db: Session,
        document_ids: List[str],
        owner_id: str = "default",
        include_llm_explanation: bool = True,
    ) -> Dict[str, Any]:
        docs = (
            db.query(DocumentRecord)
            .filter(
                DocumentRecord.owner_id == owner_id,
                DocumentRecord.id.in_(document_ids),
            )
            .all()
        )
        # Preserve caller order
        doc_map = {d.id: d for d in docs}
        ordered = [doc_map[did] for did in document_ids if did in doc_map]

        if len(ordered) < 2:
            raise ValueError("At least two authorized documents are required for comparison.")

        deterministic = self._compute_deterministic_comparison(ordered)
        result: Dict[str, Any] = {
            "documents": [
                {
                    "id": d.id,
                    "document_name": d.document_name,
                    "document_type": d.document_type,
                    "processing_status": d.processing_status,
                }
                for d in ordered
            ],
            "deterministic_comparison": deterministic,
            "llm_explanation": None,
            "llm_status": None,
        }

        if include_llm_explanation:
            try:
                provider = get_llm_provider()
                sys_p, usr_p = PromptTemplates.build_comparison_prompt(deterministic)
                parsed, llm_resp = provider.generate_structured(
                    system_prompt=sys_p,
                    user_prompt=usr_p,
                    schema=ComparisonNarrativeSchema,
                )
                result["llm_explanation"] = {
                    "narrative_summary": parsed.narrative_summary,
                    "key_changes": parsed.key_changes,
                    "risks_or_flags": parsed.risks_or_flags,
                    "missing_for_comparison": parsed.missing_for_comparison,
                    "provider": llm_resp.provider,
                    "model": llm_resp.model,
                    "latency_ms": llm_resp.latency_ms,
                }
                result["llm_status"] = "generated"
            except LLMNotConfiguredError as exc:
                status_info = get_llm_status()
                result["llm_status"] = "not_configured"
                result["llm_setup_message"] = exc.message
                result["llm_config"] = status_info

        return result

    def _compute_deterministic_comparison(self, docs: List[DocumentRecord]) -> Dict[str, Any]:
        snapshots = [self._extract_flat_metrics(d) for d in docs]
        all_keys = []
        for snap in snapshots:
            for k in snap["metrics"]:
                if k not in all_keys:
                    all_keys.append(k)

        metric_rows: List[Dict[str, Any]] = []
        base = snapshots[0]
        target = snapshots[-1]

        for metric_key in all_keys:
            values_by_doc = {s["document_name"]: s["metrics"].get(metric_key) for s in snapshots}
            v_a = base["metrics"].get(metric_key)
            v_b = target["metrics"].get(metric_key)
            diff = None
            pct_change = None
            if v_a is not None and v_b is not None:
                diff = round(v_b - v_a, 2)
                if v_a != 0:
                    pct_change = round((diff / abs(v_a)) * 100.0, 2)

            metric_rows.append(
                {
                    "metric": metric_key,
                    "values_by_document": values_by_doc,
                    "baseline_document": base["document_name"],
                    "comparison_document": target["document_name"],
                    "baseline_value": v_a,
                    "comparison_value": v_b,
                    "absolute_difference": diff,
                    "percent_change": pct_change,
                }
            )

        return {
            "document_snapshots": snapshots,
            "metric_comparisons": metric_rows,
            "comparison_pair": {
                "from": base["document_name"],
                "to": target["document_name"],
            },
        }

    @staticmethod
    def _extract_flat_metrics(doc: DocumentRecord) -> Dict[str, Any]:
        data = doc.extracted_data or {}
        get_num = FinancialValidationService._get_num
        get_p = FinancialValidationService._extract_period_val
        metrics: Dict[str, Optional[float]] = {}
        meta: Dict[str, Any] = {}

        if doc.document_type == "invoice":
            for k in ("subtotal", "tax_amount", "discount", "shipping_amount", "total_amount"):
                val = get_num(data.get(k))
                if val is not None:
                    metrics[k] = round(val, 2)
            metrics["line_item_count"] = float(len(data.get("line_items") or []))
            meta["vendor_name"] = (data.get("vendor_name") or {}).get("value")
            meta["customer_name"] = (data.get("customer_name") or {}).get("value")
            meta["invoice_date"] = (data.get("invoice_date") or {}).get("value")
            meta["currency"] = (data.get("currency") or {}).get("value")
        else:
            periods = data.get("periods") or []
            primary_period = periods[0] if periods else None
            meta["primary_period"] = primary_period
            meta["entity_name"] = (data.get("entity_name") or {}).get("value")
            meta["currency"] = (data.get("reporting_currency") or {}).get("value")
            candidate_fields = [
                "total_assets",
                "total_liabilities",
                "total_equity",
                "total_capital_and_liabilities",
                "revenue",
                "total_income",
                "total_expenditure",
                "net_profit",
                "operating_cash_flow",
                "investing_cash_flow",
                "financing_cash_flow",
                "net_change_in_cash",
            ]
            for f in candidate_fields:
                if f in data and primary_period:
                    val = get_num(get_p(data.get(f), primary_period))
                    if val is not None:
                        metrics[f] = round(val, 2)

        return {
            "document_id": doc.id,
            "document_name": doc.document_name,
            "document_type": doc.document_type,
            "metadata": meta,
            "metrics": metrics,
        }
