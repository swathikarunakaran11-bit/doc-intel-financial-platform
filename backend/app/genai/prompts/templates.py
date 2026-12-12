import json
import re
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator


def _coerce_optional_float(value: Any) -> Optional[float]:
    """Coerce comma-formatted/currency numeric strings (e.g. '6,862.00', '₹1,046.72') to float, or placeholder strings to None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        clean = value.strip()
        if not clean or clean.lower() in {"missing", "n/a", "na", "none", "null", "nil", "-", "--", "not available"}:
            return None
        cleaned_num = re.sub(r"[^0-9.\-()]", "", clean.replace(",", ""))
        if cleaned_num.startswith("(") and cleaned_num.endswith(")"):
            cleaned_num = "-" + cleaned_num[1:-1]
        try:
            return float(cleaned_num)
        except ValueError:
            return None
    return None


class ExtractedLineItemSchema(BaseModel):
    description: str
    quantity: Optional[float] = 1.0
    unit_price: Optional[float] = None
    amount: Optional[float] = None
    page_number: int = 1

    @field_validator("quantity", "unit_price", "amount", mode="before")
    @classmethod
    def _parse_num(cls, v: Any) -> Optional[float]:
        return _coerce_optional_float(v)


class InvoiceExtractionSchema(BaseModel):
    vendor_name: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    customer_name: Optional[str] = None
    currency: Optional[str] = None
    subtotal: Optional[float] = None
    tax_amount: Optional[float] = None
    discount: Optional[float] = 0.0
    round_off: Optional[float] = 0.0
    shipping_amount: Optional[float] = None
    total_amount: Optional[float] = None
    cash_paid: Optional[float] = None
    change_due: Optional[float] = None
    is_tax_inclusive: bool = False
    line_items: List[ExtractedLineItemSchema] = Field(default_factory=list)
    citations: Dict[str, str] = Field(default_factory=dict)
    raw_text_transcript: Optional[str] = None

    @field_validator(
        "subtotal", "tax_amount", "discount", "round_off",
        "shipping_amount", "total_amount", "cash_paid", "change_due",
        mode="before",
    )
    @classmethod
    def _parse_num(cls, v: Any) -> Optional[float]:
        return _coerce_optional_float(v)


class StatementLineItemSchema(BaseModel):
    label: str
    value: Optional[float] = None
    period: Optional[str] = None
    page_number: int = 1

    @field_validator("value", mode="before")
    @classmethod
    def _parse_num(cls, v: Any) -> Optional[float]:
        return _coerce_optional_float(v)


class FinancialStatementSchema(BaseModel):
    company_name: Optional[str] = None
    reporting_period: Optional[str] = None
    periods: List[str] = Field(default_factory=list)
    currency: Optional[str] = None
    total_assets: Optional[float] = None
    total_liabilities: Optional[float] = None
    total_equity: Optional[float] = None
    revenue: Optional[float] = None
    net_income: Optional[float] = None
    operating_cash_flow: Optional[float] = None
    investing_cash_flow: Optional[float] = None
    financing_cash_flow: Optional[float] = None
    key_line_items: List[StatementLineItemSchema] = Field(default_factory=list)
    citations: Dict[str, str] = Field(default_factory=dict)

    @field_validator(
        "total_assets", "total_liabilities", "total_equity", "revenue",
        "net_income", "operating_cash_flow", "investing_cash_flow", "financing_cash_flow",
        mode="before",
    )
    @classmethod
    def _parse_num(cls, v: Any) -> Optional[float]:
        return _coerce_optional_float(v)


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
    def build_invoice_extraction_prompt(pages_data: List[Dict[str, Any]], has_image: bool = False) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            "You are a universal financial receipt and invoice structured extractor handling thermal POS receipts, "
            "Indian GST tax invoices (CGST+SGST, IGST, GSTIN, HSN, Round Off), Malaysian GST/SST bills, EU VAT, "
            "handwritten/pen-marked bills, and international corporate invoices.\n"
            "CRITICAL EXTRACTION RULES:\n"
            "1. vendor_name: Extract ONLY the issuing merchant/company name (e.g. 'Shankar Enterprises', "
            "'Segi Cash & Carry Sdn.Bhd', 'AMANO MALAYSIA SDN BHD'). NEVER extract greetings ('Thank You', "
            "'Please come again'), document headers ('TAX INVOICE', 'CASH BILL', 'RECEIPT'), or phone/fax numbers.\n"
            "2. invoice_number: Preserve slashes and hyphens cleanly (e.g. 'SCI/25-26/3331', 'INV-No.0002300417000148', "
            "'47735', 'CB#: 389772'). NEVER use greetings, merchant names, phone numbers, or tax/company registration "
            "IDs ('GSTIN', 'GST Reg. No.', 'TIN', 'BRNo', 'Company No.', 'PAN').\n"
            "3. invoice_date: Normalize date to ISO YYYY-MM-DD (using DD/MM/YYYY when ambiguous on international/GST "
            "bills, ignoring glued timestamps). Use JSON null (never 'MISSING' or 'N/A') if absent.\n"
            "4. currency: Infer uppercase ISO 4217 code accurately: 'INR' for ₹/Rs./GSTIN/CGST/SGST/IGST, 'MYR' for "
            "RM/Sdn Bhd, 'USD' for $, 'EUR' for €, 'GBP' for £. Never default blindly to USD when INR/MYR cues exist.\n"
            "5. subtotal & tax_amount & round_off: For Indian GST bills, set subtotal = Taxable Value and tax_amount = "
            "sum(CGST + SGST) or IGST; extract round_off (may be negative or positive, default 0.0). Extract ONLY actual "
            "monetary tax charges (e.g. rightmost Tax(RM) column '0.99', never taxable base '16.42' and never rate % like 6% or 18%).\n"
            "6. Tax-inclusive receipts ('Total Incl. GST', 'GST Included', 'Tax Inclusive'): Set is_tax_inclusive=true, "
            "total_amount=grand payable total, tax_amount=actual tax charge, and subtotal=pre-tax net amount "
            "(total_amount - tax_amount + discount - round_off) so subtotal + tax_amount - discount + round_off == total_amount.\n"
            "7. Never guess or return single-digit integers (such as 2, 3, 5) without decimal currency formatting (like 3.00) as subtotal, tax_amount, or total_amount.\n"
            "8. Always return actual JSON null for missing/unknown fields — NEVER return literal strings 'MISSING', 'N/A', or 'Not available'.\n"
            "9. citations: Map each non-null field name to an EXACT verbatim document substring/line (with decimal currency formatting where applicable) proving that value.\n"
            "10. raw_text_transcript: Provide a concise plain-text transcription of the visible header, line items, tax summary, and totals for search indexing.\n"
            "11. Return ONLY valid JSON matching this schema:\n"
            "{\n"
            '  "vendor_name": string or null,\n'
            '  "invoice_number": string or null,\n'
            '  "invoice_date": "YYYY-MM-DD" or null,\n'
            '  "customer_name": string or null,\n'
            '  "currency": "INR|MYR|USD|EUR|GBP|...",\n'
            '  "subtotal": number or null,\n'
            '  "tax_amount": number or null,\n'
            '  "discount": number or 0.0,\n'
            '  "round_off": number or 0.0,\n'
            '  "shipping_amount": number or null,\n'
            '  "total_amount": number or null,\n'
            '  "cash_paid": number or null,\n'
            '  "change_due": number or null,\n'
            '  "is_tax_inclusive": boolean,\n'
            '  "line_items": [{"description": string, "quantity": number, "unit_price": number or null, "amount": number or null, "page_number": 1}],\n'
            '  "citations": {"field_name": "exact verbatim substring"},\n'
            '  "raw_text_transcript": "concise plain-text transcription"\n'
            "}"
        )
        ocr_pages = "\n\n".join(
            f"--- PAGE {p.get('page_number', 1)} ---\n{p.get('text', '')}"
            for p in (pages_data or [])
            if (p.get("text") or "").strip()
        )[:9000]
        if has_image and not ocr_pages:
            user_prompt = (
                "Read the attached document image visually (including headers, invoice numbers with slashes/hyphens, "
                "dates, itemized tables, handwritten/pen marks, CGST/SGST/IGST/GST/VAT, round off, and grand total) "
                "and extract the structured JSON directly from the image."
            )
        elif has_image:
            user_prompt = (
                "Read the attached document image visually as the primary source of truth (handwritten marks, skewed tables, "
                "and small fonts). Use any supplementary text below only as secondary context:\n\n"
                f"{ocr_pages}"
            )
        else:
            user_prompt = f"Extract structured invoice/receipt data from this text:\n\n{ocr_pages}"
        return system_prompt, user_prompt

    @staticmethod
    def build_targeted_vision_retry_prompt(
        pages_data: List[Dict[str, Any]],
        prior_data: Dict[str, Any],
        discrepancies: List[str],
    ) -> tuple[str, str]:
        system_prompt, _ = PromptTemplates.build_invoice_extraction_prompt(pages_data, has_image=True)
        ocr_pages = "\n\n".join(
            f"--- PAGE {p.get('page_number', 1)} ---\n{p.get('text', '')}"
            for p in pages_data
        )[:5000]
        user_prompt = (
            "TARGETED VISUAL VERIFICATION PASS:\n"
            "The initial extraction had missing core fields or math discrepancies:\n- "
            + "\n- ".join(discrepancies)
            + "\n\nInspect the attached document image visually (especially headers, invoice no, taxable value, CGST/SGST/IGST/VAT, round off, and grand total) "
            "and return a corrected complete JSON object.\n\n"
            f"Initial Extracted Snapshot:\n{json.dumps(prior_data, indent=2, default=str)[:2500]}\n\n"
            f"OCR Text Reference:\n{ocr_pages}"
        )
        return system_prompt, user_prompt

    @staticmethod
    def build_statement_extraction_prompt(document_type: str, pages_data: List[Dict[str, Any]], has_image: bool = False) -> tuple[str, str]:
        system_prompt = (
            f"{PromptTemplates.STRICT_GROUNDING_SYSTEM}\n"
            f"You are extracting structured financial statement figures ({document_type}).\n"
            "Return JSON null (never 'MISSING' or 'N/A') for any absent field.\n"
            "Return ONLY a valid JSON object matching:\n"
            "{\n"
            '  "company_name": string or null,\n'
            '  "reporting_period": string or null,\n'
            '  "periods": ["FY2025", ...],\n'
            '  "currency": "INR|USD|MYR|EUR|GBP|...",\n'
            '  "total_assets": number or null,\n'
            '  "total_liabilities": number or null,\n'
            '  "total_equity": number or null,\n'
            '  "revenue": number or null,\n'
            '  "net_income": number or null,\n'
            '  "operating_cash_flow": number or null,\n'
            '  "investing_cash_flow": number or null,\n'
            '  "financing_cash_flow": number or null,\n'
            '  "key_line_items": [{"label": string, "value": number or null, "period": string or null, "page_number": 1}],\n'
            '  "citations": {"field_name": "exact verbatim text (Page X)"}\n'
            "}"
        )
        ocr_pages = "\n\n".join(
            f"--- PAGE {p.get('page_number', 1)} ---\n{p.get('text', '')}"
            for p in pages_data
        )[:9000]
        vision_note = "Read tables carefully from the attached image.\n\n" if has_image else ""
        user_prompt = f"{vision_note}Extract financial statement metrics from:\n\n{ocr_pages}"
        return system_prompt, user_prompt
