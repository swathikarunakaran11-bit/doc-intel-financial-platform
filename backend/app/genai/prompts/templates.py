import json
from typing import Any, Dict, List


class PromptTemplates:
    """Versioned, strictly grounded prompt templates for DocIntel GenAI 2.0."""

    STRICT_GROUNDING_SYSTEM = (
        "You are a senior financial document intelligence analyst. "
        "CRITICAL RULES:\n"
        "1. Rely ONLY on the provided extracted document data, retrieved document chunks, and deterministic Python calculations.\n"
        "2. NEVER invent, guess, extrapolate, or alter any financial figure, date, vendor, or entity.\n"
        "3. Explicitly mark any requested field that is absent or null as 'MISSING' or 'Not available in the document'.\n"
        "4. Preserve exact units and currencies as stated in the source data.\n"
        "5. Cite source document names and page numbers (e.g. [document_name, p.1]) when referencing evidence."
    )

    @staticmethod
    def build_summary_prompt(
        document_name: str,
        document_type: str,
        extracted_data: Dict[str, Any],
        validation_results: Dict[str, Any],
        text_excerpt: str,
    ) -> tuple[str, str]:
        schema_guidance = {
            "invoice": (
                "Focus on: vendor, customer, invoice_date, invoice_number, currency, subtotal, "
                "tax, total_amount, payment_information (if available), and missing_fields."
            ),
            "balance_sheet": (
                "Focus on: entity_name, periods, currency, total_assets, total_liabilities, "
                "equity, financial_position_summary across periods, validation_status, and missing_fields."
            ),
            "profit_and_loss": (
                "Focus on: entity_name, periods, currency, revenue, expenses, net_profit_or_loss, "
                "important_observations, validation_status, and missing_fields."
            ),
            "cash_flow_statement": (
                "Focus on: entity_name, periods, currency, operating_cash_flow, investing_cash_flow, "
                "financing_cash_flow, net_change_in_cash, cash_flow_observations, and missing_fields."
            ),
        }.get(
            document_type,
            "Summarize key financial entities, figures, observations, and missing_fields.",
        )

        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "Return ONLY a valid JSON object matching this exact structure:\n"
            "{\n"
            '  "executive_summary": "concise 2-4 sentence grounded summary",\n'
            '  "key_fields": {"field_name": "value or MISSING"},\n'
            '  "observations": ["observation 1", "observation 2"],\n'
            '  "missing_fields": ["list of expected fields not found in extracted data"],\n'
            '  "validation_note": "brief note on deterministic validation outcome",\n'
            '  "citations": ["document_name p.X"]\n'
            "}"
        )

        user_prompt = (
            f"Document Name: {document_name}\n"
            f"Document Type: {document_type}\n"
            f"Summary Focus: {schema_guidance}\n\n"
            f"Structured Extracted Data:\n{json.dumps(extracted_data, indent=2, default=str)[:4500]}\n\n"
            f"Deterministic Validation Results:\n{json.dumps(validation_results, indent=2, default=str)[:2000]}\n\n"
            f"OCR / Native Text Excerpt:\n{text_excerpt[:2500]}"
        )
        return system_prompt, user_prompt

    @staticmethod
    def build_qa_prompt(
        question: str,
        context_blocks: List[Dict[str, Any]],
        structured_context: List[Dict[str, Any]],
        chat_history: List[Dict[str, str]],
    ) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "Answer the user's question using ONLY the retrieved document chunks and structured facts below. "
            "If the retrieved evidence does not contain enough information to answer, clearly state that "
            "the information is not available in the uploaded documents.\n"
            "Return ONLY a valid JSON object:\n"
            "{\n"
            '  "answer": "clear, accurate, document-grounded answer with inline citations like [doc.pdf, p.1]",\n'
            '  "answered_from_context": true or false,\n'
            '  "missing_information": ["any requested items missing from context"],\n'
            '  "cited_sources": [{"document_name": "...", "page_number": 1, "excerpt": "short verbatim phrase"}]\n'
            "}"
        )

        history_str = ""
        if chat_history:
            trimmed = chat_history[-4:]
            history_str = "\nRecent Conversation:\n" + "\n".join(
                f"{m.get('role', 'user').upper()}: {m.get('content', '')[:300]}" for m in trimmed
            )

        chunks_text = "\n\n".join(
            f"[Source: {c['document_name']}, Page {c['page_number']}, Score {c['score']:.3f}]\n{c['content']}"
            for c in context_blocks
        )

        user_prompt = (
            f"User Question: {question}\n"
            f"{history_str}\n\n"
            f"Retrieved Document Chunks:\n{chunks_text}\n\n"
            f"Structured Extracted Summaries & Validations:\n"
            f"{json.dumps(structured_context, indent=2, default=str)[:3000]}"
        )
        return system_prompt, user_prompt

    @staticmethod
    def build_comparison_prompt(deterministic_comparison: Dict[str, Any]) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "All numerical differences and percentage changes below were ALREADY calculated deterministically in Python. "
            "Do NOT recalculate or alter any numbers. Explain the calculated comparisons clearly for a financial reviewer.\n"
            "Return ONLY a valid JSON object:\n"
            "{\n"
            '  "narrative_summary": "plain-language explanation of the calculated differences",\n'
            '  "key_changes": ["bullet 1", "bullet 2"],\n'
            '  "risks_or_flags": ["flag 1 if any"],\n'
            '  "missing_for_comparison": ["fields missing across documents"]\n'
            "}"
        )
        user_prompt = (
            "Deterministic Multi-Document Comparison Output:\n"
            f"{json.dumps(deterministic_comparison, indent=2, default=str)[:5500]}"
        )
        return system_prompt, user_prompt

    @staticmethod
    def build_discrepancy_prompt(
        document_name: str,
        document_type: str,
        validation_results: Dict[str, Any],
        extracted_data: Dict[str, Any],
    ) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "Explain the deterministic validation checks and any mathematical discrepancies or NOT_APPLICABLE checks "
            "in clear accounting language without altering any calculated values.\n"
            "Return ONLY a valid JSON object:\n"
            "{\n"
            '  "summary": "overall discrepancy assessment",\n'
            '  "discrepancy_explanations": [{"check_name": "...", "explanation": "...", "recommended_action": "..."}],\n'
            '  "requires_human_review": true or false\n'
            "}"
        )
        user_prompt = (
            f"Document: {document_name} ({document_type})\n\n"
            f"Validation Checks:\n{json.dumps(validation_results, indent=2, default=str)[:3500]}\n\n"
            f"Extracted Fields Context:\n{json.dumps(extracted_data, indent=2, default=str)[:2500]}"
        )
        return system_prompt, user_prompt

    @staticmethod
    def build_agent_analysis_prompt(
        request_text: str,
        documents_meta: List[Dict[str, Any]],
        validation_summary: List[Dict[str, Any]],
        anomaly_summary: Dict[str, Any],
        retrieved_chunks: List[Dict[str, Any]],
    ) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "You are the Financial Analysis Agent inside a LangGraph audit workflow. "
            "Synthesize the deterministic validation checks, ML anomaly scores (explicitly noting statistical outliers "
            "are NOT proof of fraud), and retrieved evidence to answer the user's request.\n"
            "Return ONLY a valid JSON object:\n"
            "{\n"
            '  "analysis_summary": "clear synthesis grounded in evidence",\n'
            '  "findings": ["finding 1", "finding 2"],\n'
            '  "recommendations": ["next step 1"],\n'
            '  "citations": ["doc_name p.X"]\n'
            "}"
        )
        user_prompt = (
            f"User Request: {request_text}\n\n"
            f"Documents Analyzed:\n{json.dumps(documents_meta, indent=2, default=str)[:2000]}\n\n"
            f"Deterministic Validation Summary:\n{json.dumps(validation_summary, indent=2, default=str)[:2000]}\n\n"
            f"ML Anomaly Detection Output:\n{json.dumps(anomaly_summary, indent=2, default=str)[:1200]}\n\n"
            f"Retrieved Evidence Chunks:\n{json.dumps(retrieved_chunks, indent=2, default=str)[:2000]}"
        )
        return system_prompt, user_prompt
