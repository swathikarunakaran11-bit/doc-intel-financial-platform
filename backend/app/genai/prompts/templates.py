import json
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ExtractedLineItemSchema(BaseModel):
    description: str
    quantity: Optional[float] = 1.0
    unit_price: Optional[float] = None
    amount: Optional[float] = None
    page_number: int = 1


class InvoiceExtractionSchema(BaseModel):
    vendor_name: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    customer_name: Optional[str] = None
    currency: Optional[str] = "USD"
    subtotal: Optional[float] = None
    tax_amount: Optional[float] = None
    discount: Optional[float] = 0.0
    shipping_amount: Optional[float] = None
    total_amount: Optional[float] = None
    cash_paid: Optional[float] = None
    change_due: Optional[float] = None
    is_tax_inclusive: bool = False
    line_items: List[ExtractedLineItemSchema] = Field(default_factory=list)
    citations: Dict[str, str] = Field(default_factory=dict)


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

    @staticmethod
    def build_invoice_extraction_prompt(pages_data: List[Dict[str, Any]]) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "You are a precision financial receipt and invoice structured extractor handling thermal POS receipts, "
            "GST/VAT invoices (Indian GST, Malaysian GST/SST, EU VAT), and international corporate bills.\n"
            "CRITICAL EXTRACTION RULES:\n"
            "1. vendor_name: Extract ONLY the issuing merchant/company name (e.g. 'Segi Cash & Carry Sdn.Bhd', "
            "'ADVANCO COMPANY'). NEVER extract greetings ('Thank You', 'Please come again'), document headers "
            "('TAX INVOICE', 'CASH BILL', 'RECEIPT'), or phone/fax numbers.\n"
            "2. invoice_number: Extract ONLY the receipt/invoice/bill identifier (e.g. from 'Invoice No', 'INV-No.', "
            "'Receipt No', 'Bill No', 'CB#', 'TRN'). NEVER use greetings, merchant names, phone numbers, or tax/company "
            "registration IDs ('GST Reg. No.', 'GSTIN', 'TIN', 'BRNo', 'Company No.').\n"
            "3. invoice_date: Normalize date to ISO YYYY-MM-DD (using DD/MM/YYYY when ambiguous on international/GST "
            "receipts, ignoring glued timestamps like '01:15pm'). Null if absent.\n"
            "4. currency: Uppercase ISO 4217 code ('MYR' for RM, 'INR' for Rs./₹, 'USD' for $, 'EUR' for €, 'GBP' for £).\n"
            "5. tax_amount: Extract ONLY the actual monetary tax/GST/VAT/CGST+SGST/IGST charge (e.g., rightmost Tax(RM) "
            "column '0.99' instead of taxable Amount(RM) '16.42'). NEVER use a tax rate percentage (like 6.00% or 18%), "
            "a taxable base amount, or an invoice/registration ID.\n"
            "6. Tax-inclusive receipts ('Total Incl. GST', 'GST Included', 'Tax Inclusive'): Set is_tax_inclusive=true, "
            "total_amount=grand payable total, tax_amount=actual monetary tax charge, and subtotal=pre-tax net amount "
            "(rounded to 2 decimals) so subtotal + tax_amount - discount == total_amount.\n"
            "7. citations: Map each non-null field name to an EXACT verbatim OCR substring/line proving that value.\n"
            "8. Return ONLY valid JSON matching this schema:\n"
            "{\n"
            '  "vendor_name": string or null,\n'
            '  "invoice_number": string or null,\n'
            '  "invoice_date": "YYYY-MM-DD" or null,\n'
            '  "customer_name": string or null,\n'
            '  "currency": "USD|MYR|INR|EUR|GBP|...",\n'
            '  "subtotal": number or null,\n'
            '  "tax_amount": number or null,\n'
            '  "discount": number or 0.0,\n'
            '  "shipping_amount": number or null,\n'
            '  "total_amount": number or null,\n'
            '  "cash_paid": number or null,\n'
            '  "change_due": number or null,\n'
            '  "is_tax_inclusive": boolean,\n'
            '  "line_items": [{"description": string, "quantity": number, "unit_price": number or null, "amount": number or null, "page_number": 1}],\n'
            '  "citations": {"field_name": "exact verbatim OCR substring"}\n'
            "}"
        )
        ocr_pages = "\n\n".join(
            f"--- PAGE {p.get('page_number', 1)} ---\n{p.get('text', '')}"
            for p in pages_data
        )[:9000]
        user_prompt = f"Extract structured invoice/receipt data from this OCR text:\n\n{ocr_pages}"
        return system_prompt, user_prompt
