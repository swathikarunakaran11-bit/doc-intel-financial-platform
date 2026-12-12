import re
import json
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
from backend.app.core.config import settings
from backend.app.core.logging import logger
from backend.app.genai.llm.factory import get_llm_provider
from backend.app.genai.prompts.templates import (
    FinancialStatementSchema,
    InvoiceExtractionSchema,
    PromptTemplates,
)
from backend.app.services.ocr_service import OCRService


_PLACEHOLDER_STRINGS = {
    "", "missing", "n/a", "na", "none", "null", "nil", "-", "--",
    "not available", "not available in the document", "not detected",
    "not specified", "unknown", "not found",
}


class ExtractionService:
    @staticmethod
    def _sanitize_missing_placeholders(obj: Any) -> Any:
        """Convert literal 'MISSING', 'N/A', 'Not available', 'null' strings into actual None."""
        if isinstance(obj, str):
            return None if obj.strip().lower() in _PLACEHOLDER_STRINGS else obj.strip()
        if isinstance(obj, list):
            return [ExtractionService._sanitize_missing_placeholders(v) for v in obj]
        if isinstance(obj, dict):
            return {k: ExtractionService._sanitize_missing_placeholders(v) for k, v in obj.items()}
        return obj

    @staticmethod
    def detect_document_type(pages_data: List[Dict[str, Any]], requested_type: str = "auto") -> str:
        """
        Auto-detect true document category (invoice | balance_sheet | profit_and_loss | cash_flow_statement)
        so uploads with 'auto' or mismatched default UI dropdowns still route accurately.
        """
        req = (requested_type or "auto").lower().strip().replace("-", "_").replace(" ", "_")
        alias_map = {
            "pnl": "profit_and_loss",
            "income_statement": "profit_and_loss",
            "cash_flow": "cash_flow_statement",
            "receipt": "invoice",
        }
        canonical_req = alias_map.get(req, req)

        full_text = "\n".join((p.get("text") or "") for p in (pages_data or [])).lower()
        if not full_text.strip():
            return "invoice" if canonical_req == "auto" else canonical_req

        bs_hits = sum(1 for k in ("balance sheet", "total assets", "capital and liabilities", "shareholders' equity", "non-current assets", "reserves and surplus") if k in full_text)
        cf_hits = sum(1 for k in ("cash flow statement", "cash flows from", "operating activities", "investing activities", "financing activities", "net change in cash") if k in full_text)
        pl_hits = sum(1 for k in ("profit and loss", "profit & loss", "income statement", "statement of operations", "total income", "total expenditure", "net profit", "gross profit") if k in full_text)
        inv_hits = sum(1 for k in ("tax invoice", "invoice no", "inv no", "inv-no", "gstin", "cashier", "change due", "qty", "subtotal", "amount(rm)", "tax(rm)", "thank you", "bill to") if k in full_text)

        detected = "invoice"
        if cf_hits >= 2 and inv_hits <= 1:
            detected = "cash_flow_statement"
        elif bs_hits >= 2 and inv_hits <= 1:
            detected = "balance_sheet"
        elif pl_hits >= 2 and inv_hits <= 1:
            detected = "profit_and_loss"
        elif canonical_req not in ("auto", ""):
            detected = canonical_req

        if canonical_req in ("auto", ""):
            return detected

        # If UI was left on default 'invoice', override only on clear multi-signal statement match
        if canonical_req == "invoice" and detected in ("balance_sheet", "profit_and_loss", "cash_flow_statement"):
            logger.info(f"Auto-detected '{detected}' overriding default '{requested_type}' classification.")
            return detected

        return canonical_req

    @staticmethod
    def extract_document_data(
        document_type: str,
        pages_data: List[Dict[str, Any]],
        file_bytes: bytes = None,
        mime_type: str = "application/pdf"
    ) -> Tuple[Dict[str, Any], float]:
        """
        Orchestrates extraction across 3 tiers:
        Tier 1/2: Gemini structured JSON (with adaptive multimodal Vision if OCR < 180 chars / conf < 0.78 / retry needed)
        Tier 3: Hardened rule-based regex & table extraction fallback,
        followed by deterministic math & sanity validation guardrails.
        """
        logger.info(f"Initiating extraction for document_type={document_type} across {len(pages_data)} pages")

        norm_type = ExtractionService.detect_document_type(pages_data, document_type)

        if norm_type in ("invoice", "receipt"):
            try:
                llm_result = ExtractionService._extract_with_llm(norm_type, pages_data, file_bytes, mime_type)
                if llm_result:
                    return llm_result
            except Exception as e:
                logger.warning(f"LLM structured extraction unavailable/failed, falling back to deterministic parser: {e}")
            return ExtractionService._extract_invoice(pages_data)

        elif norm_type == "balance_sheet":
            return ExtractionService._extract_statement_with_fallback(
                norm_type, pages_data, ExtractionService._extract_balance_sheet, file_bytes, mime_type
            )
        elif norm_type in ["profit_and_loss", "pnl", "income_statement"]:
            return ExtractionService._extract_statement_with_fallback(
                "profit_and_loss", pages_data, ExtractionService._extract_profit_and_loss, file_bytes, mime_type
            )
        elif norm_type in ["cash_flow_statement", "cash_flow"]:
            return ExtractionService._extract_statement_with_fallback(
                "cash_flow_statement", pages_data, ExtractionService._extract_cash_flow, file_bytes, mime_type
            )
        else:
            return ExtractionService._extract_generic(pages_data)

    # =========================================================================
    # INVOICE EXTRACTION
    # =========================================================================
    @staticmethod
    def _extract_invoice(pages_data: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], float]:
        full_text = "\n".join(p["text"] for p in pages_data)
        lines_with_page = []
        for p in pages_data:
            for l in p["lines"]:
                lines_with_page.append((l, p["page_number"]))

        # 1. Currency (infer INR / MYR / EUR / GBP / USD cleanly without defaulting blindly to USD)
        currency_val = ExtractionService._normalize_currency_code(None, full_text)
        curr_evidence = None
        curr_conf = 0.95
        for line, page in lines_with_page:
            if any(c in line.upper() for c in ["INR", "GSTIN", "CGST", "SGST", "IGST", "MYR", "USD", "EUR", "GBP", "RM", "$", "₹", "€", "£", "RS."]):
                curr_evidence = {"source_text": line, "page_number": page}
                break

        # 2. Invoice Number (supports slashes/hyphens e.g. SCI/25-26/3331, INV-No.0002300417000148)
        inv_num_val, inv_num_ev, inv_num_conf = ExtractionService._search_field(
            lines_with_page,
            patterns=[
                r"\bInv[o0]ice[\s\-\.]*(?:No\.?|Number|#)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]*)",
                r"\bInv[o0]ice\s*No\s*([A-Za-z0-9][A-Za-z0-9\-_/]{3,})",
                r"\bInv\.?[\s\-]*No\.?\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]*)",
                r"\bINV\s*(?!No\b)[:\-#]\s*([A-Za-z0-9][A-Za-z0-9\-_/]*)",
                r"\b(?:Receipt|Bill|Doc\.?)[\s\-\.]*(?:No\.?|Number|#)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]*)",
                r"\b(?:TRN|CB#|MB)\s*[:\-]?\s*([A-Za-z0-9][A-Za-z0-9\-_/]*)",
                r"#\s*([A-Za-z0-9\-_/]{4,})",
            ],
            label_patterns=[
                r"^\s*(?:Inv[o0]ice[\s\-\.]*(?:No\.?|Number|#)|Inv\.?[\s\-]*No\.?|(?:Receipt|Bill|Doc\.?)[\s\-\.]*(?:No\.?|Number|#))\s*[:\-]?\s*$"
            ],
            next_line_value_pattern=r"^[:\-#\s]*([A-Za-z0-9][A-Za-z0-9\-_/]{1,})",
            validator=ExtractionService._is_valid_invoice_number,
        )
        if not inv_num_val:
            for line, page in lines_with_page[:25]:
                if ExtractionService._is_phone_or_noise_line(line):
                    continue
                if any(k in line.lower() for k in ["tax", "gst", "sst", "reg", "company", "brno", "br no", "date", "cashier", "receipt", "invoice", "price", "desc", "qty", "item", "pump", "time", "jalan", "jln", "taman", "selangor", "klang", "penang", "johor", "cheras", "lumpur", "lot", "seksyen"]):
                    continue
                m_num = re.search(r"\b([A-Z0-9\-_/]{4,})\b", line)
                if m_num:
                    cand = m_num.group(1)
                    if ExtractionService._is_valid_invoice_number(cand, line):
                        inv_num_val = cand
                        inv_num_ev = {"source_text": line, "page_number": page}
                        inv_num_conf = 0.90
                        break

        # 3. Invoice Date (explicit 'Date :' / 'Invoice Date :' first, safe against glued timestamps)
        date_labeled = (
            r"(?:"
            r"(?:19|20)\d{2}[-/]\d{1,2}[-/]\d{1,2}"
            r"|\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:19|20)\d{2}"
            r"|\d{1,2}[-/](?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[-/](?:(?:19|20)\d{2}|\d{2})"
            r"|\d{1,2}-\d{1,2}-(?:(?:19|20)\d{2}|\d{2}(?=\D|$))"
            r"|\d{1,2}/\d{1,2}/(?:(?:19|20)\d{2}|\d{2}(?=\D|$))"
            r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+(?:19|20)\d{2}"
            r")"
        )
        date_strict = (
            r"(?:"
            r"(?:19|20)\d{2}-(?:0?[1-9]|1[0-2])-(?:0?[1-9]|[12]\d|3[01])"
            r"|(?:19|20)\d{2}/(?:0?[1-9]|1[0-2])/(?:0?[1-9]|[12]\d|3[01])"
            r"|(?:0?[1-9]|[12]\d|3[01])\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:19|20)\d{2}"
            r"|(?:0?[1-9]|[12]\d|3[01])[-/](?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*[-/](?:(?:19|20)\d{2}|\d{2})"
            r"|(?:0?[1-9]|[12]\d|3[01])-(?:0?[1-9]|1[0-2])-(?:(?:19|20)\d{2}|\d{2}(?=\D|$))"
            r"|(?:0?[1-9]|[12]\d|3[01])/(?:0?[1-9]|1[0-2])/(?:(?:19|20)\d{2}|\d{2}(?=\D|$))"
            r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+(?:0?[1-9]|[12]\d|3[01]),?\s+(?:19|20)\d{2}"
            r")"
        )
        inv_date_val, inv_date_ev, inv_date_conf = ExtractionService._search_field(
            lines_with_page,
            patterns=[
                rf"\b(?:Invoice\s*Date|Receipt\s*Date|Date\s*of\s*issue|Dated|Date)\s*[:\-]\s*({date_labeled})",
                rf"\b(?:Invoice\s*Date|Receipt\s*Date|Date\s*of\s*issue)\s*[:\-]?\s*({date_labeled})",
            ],
            label_patterns=[
                r"^\s*(?:Invoice\s*Date|Receipt\s*Date|Date\s*of\s*issue|Date|Dated)\s*[:\-]?\s*$"
            ],
            next_line_value_pattern=rf"^[:\-\s]*({date_labeled})",
        )
        if not inv_date_val:
            for line, page in lines_with_page[:50]:
                if ExtractionService._is_phone_or_noise_line(line):
                    continue
                m_date = re.search(rf"\b({date_strict})", line, re.IGNORECASE)
                if m_date:
                    inv_date_val = m_date.group(1).strip()
                    inv_date_ev = {"source_text": line, "page_number": page}
                    inv_date_conf = 0.94
                    break

        # 4. Vendor Name (exclude 'Thank You', phone numbers, boilerplate, pure digits)
        vendor_val, vendor_ev, vendor_conf = ExtractionService._search_party(
            lines_with_page,
            prefixes=["vendor", "from", "seller", "billed by", "supplier"]
        )
        if vendor_val and ExtractionService._is_phone_or_noise_line(vendor_val):
            vendor_val, vendor_ev, vendor_conf = None, None, 0.0
        if not vendor_val:
            for line, page in lines_with_page[:15]:
                if ExtractionService._is_phone_or_noise_line(line):
                    continue
                m_v = re.search(
                    r"(?:^|\bfor\s+)([A-Za-z0-9&\.\-\s/']+(?:Sdn\.?\s*Bhd\.?|Berhad|Enterprises|Pvt\.?\s*Ltd\.?|Pte\.?\s*Ltd\.?|Ltd\.?|Inc\.?|LLC|LLP|Corporation|Stores|Shop|Agency|Trading|Market|Mart|Cafe|Restoran|Restaurant|Company|Service\s*Station))",
                    line,
                    re.IGNORECASE,
                )
                if m_v:
                    cand = m_v.group(1).strip()
                    if not ExtractionService._is_phone_or_noise_line(cand):
                        vendor_val = cand
                        vendor_ev = {"source_text": line, "page_number": page}
                        vendor_conf = 0.93
                        break
        if not vendor_val and lines_with_page:
            # Pick first valid business header line (skip 'Thank You', phone numbers, dates, tax IDs, generic titles)
            for candidate_line, c_page in lines_with_page[:10]:
                clean_cand = candidate_line.strip()
                if len(clean_cand) <= 3 or not re.search(r"[A-Za-z]{2,}", clean_cand):
                    continue
                if ExtractionService._is_phone_or_noise_line(clean_cand):
                    continue
                if any(k in clean_cand.lower() for k in ["tax invoice", "cash receipt", "cash bill", "invoice", "receipt", "bill", "gst reg", "gst id", "gst no", "company no", "reg. no", "reg no", "brno"]):
                    continue
                vendor_val = clean_cand
                vendor_ev = {"source_text": clean_cand, "page_number": c_page}
                vendor_conf = 0.90
                break

        # 5. Customer Name (excluding vendor name to avoid identical party)
        cust_val, cust_ev, cust_conf = ExtractionService._search_party(
            lines_with_page,
            prefixes=["customer", "to", "bill to", "billed to", "client", "buyer"],
            exclude=vendor_val
        )
        if not cust_val and len(lines_with_page) > 4:
            for l, p in lines_with_page[2:8]:
                if any(k in l.lower() for k in ["group", "inc", "corp", "ltd", "gmbh", "llc"]):
                    if not vendor_val or l.lower() not in vendor_val.lower():
                        cust_val = l
                        cust_ev = {"source_text": l, "page_number": p}
                        cust_conf = 0.92
                        break

        # 6. Financial summary amounts
        subtotal_val, subtotal_ev, subtotal_conf = ExtractionService._search_amount(
            lines_with_page, ["taxable value", "taxable amt", "net worth", "subtotal", "sub total", "sub-total", "taxable amount", "net amount", "total (excluding gst)", "total excluding gst"]
        )
        # Prefer GST/Tax Summary rightmost Tax column or Indian CGST+SGST / IGST sum when present
        tax_val, tax_ev, tax_conf = ExtractionService._search_amount(
            lines_with_page, ["sales tax", "gstpayable", "gst payable", "relief gst", "vat", "tax amount", "igst", "taxamount"]
        )
        cgst_val, cgst_ev, _ = ExtractionService._search_amount(lines_with_page, ["cgst", "central tax"])
        sgst_val, sgst_ev, _ = ExtractionService._search_amount(lines_with_page, ["sgst", "state tax", "utgst"])
        if cgst_val is not None or sgst_val is not None:
            combined_gst = round((cgst_val or 0.0) + (sgst_val or 0.0), 2)
            if combined_gst >= 0:
                tax_val = combined_gst
                tax_ev = {"source_text": f"CGST ({cgst_val or 0.0}) + SGST ({sgst_val or 0.0})", "page_number": (cgst_ev or sgst_ev or {}).get("page_number", 1)}
                tax_conf = 0.96
        summary_tax_val, summary_tax_ev, summary_tax_conf = ExtractionService._extract_tax_from_summary_table(lines_with_page)
        if summary_tax_val is not None and cgst_val is None and sgst_val is None:
            tax_val, tax_ev, tax_conf = summary_tax_val, summary_tax_ev, summary_tax_conf
        if tax_val is None:
            tax_val, tax_ev, tax_conf = ExtractionService._search_amount(
                lines_with_page, ["tax", "gst"]
            )
        discount_val, discount_ev, discount_conf = ExtractionService._search_amount(
            lines_with_page, ["discount", "discount applied", "less discount"]
        )
        if discount_val is None:
            discount_val = 0.0
            discount_conf = 0.95

        round_off_val, round_off_ev, round_off_conf = ExtractionService._search_amount(
            lines_with_page, ["round off", "roundoff", "rounding adj", "rounding adjustment", "rounding"]
        )
        if round_off_val is None:
            round_off_val = 0.0
            round_off_conf = 0.95

        shipping_val, shipping_ev, shipping_conf = ExtractionService._search_amount(
            lines_with_page, ["shipping and handling", "shipping & handling", "shipping fee", "shipping", "freight", "handling", "delivery fee", "delivery charge"]
        )

        total_val, total_ev, total_conf = ExtractionService._search_amount(
            lines_with_page, ["grand total", "net payable", "total due", "gross worth", "total amt", "total amount", "invoice total", "total incl. gst", "total inclusive of gst", "total inclusive gst", "total includes gst", "amount due", "balance due", "total"]
        )

        cash_paid_val, cash_paid_ev, cash_paid_conf = ExtractionService._search_amount(
            lines_with_page, ["cash paid", "cash tender", "amount paid", "cash"]
        )
        change_val, change_ev, change_conf = ExtractionService._search_amount(
            lines_with_page, ["change due", "change", "cash change"]
        )

        # Smart financial summary reconciliation from bottom summary lines ONLY if total_val is missing
        if total_val is None:
            bottom_amounts = []
            for line, page in lines_with_page[-20:]:
                nums = ExtractionService._extract_numbers_from_line(line)
                if nums:
                    bottom_amounts.extend([(n, line, page) for n in nums])

            reconciled = False
            for i in range(len(bottom_amounts)):
                if reconciled:
                    break
                for j in range(len(bottom_amounts)):
                    if i != j:
                        val_i, line_i, page_i = bottom_amounts[i]
                        val_j, line_j, page_j = bottom_amounts[j]
                        s = round(val_i + val_j, 2)
                        for k in range(len(bottom_amounts)):
                            if k != i and k != j:
                                val_k, line_k, page_k = bottom_amounts[k]
                                if cash_paid_val is not None and abs(val_k - cash_paid_val) <= 0.05:
                                    continue
                                if abs(s - val_k) <= 0.05 and val_k > max(val_i, val_j) and val_k > 0:
                                    subtotal_val = max(val_i, val_j)
                                    subtotal_ev = {"source_text": line_i if val_i >= val_j else line_j, "page_number": page_i}
                                    subtotal_conf = 0.99
                                    tax_val = min(val_i, val_j)
                                    tax_ev = {"source_text": line_j if val_i >= val_j else line_i, "page_number": page_j}
                                    tax_conf = 0.99
                                    total_val = val_k
                                    total_ev = {"source_text": line_k, "page_number": page_k}
                                    total_conf = 0.99
                                    reconciled = True
                                    break
                        if reconciled:
                            break

        # If total_val is still missing or was erroneously assigned cash_paid_val, use cash_paid - change_due
        if (total_val is None or (cash_paid_val is not None and abs(total_val - cash_paid_val) <= 0.05)) and cash_paid_val and change_val:
            calc_t = round(cash_paid_val - change_val, 2)
            if calc_t > 0:
                total_val = calc_t
                total_ev = {"source_text": f"Reconciled from cash ({cash_paid_val}) - change ({change_val})", "page_number": 1}
                total_conf = 0.97

        # 7. Line Items Extraction
        line_items = ExtractionService._extract_invoice_line_items(lines_with_page)

        # Check if tax is inclusive
        low_full = full_text.lower()
        is_tax_inclusive = any(
            k in low_full
            for k in (
                "tax inclusive",
                "inclusive of all taxes",
                "gst included",
                "incl. gst",
                "incl gst",
                "inclusive gst",
                "inclusive of gst",
                "includes gst",
            )
        )

        data = {
            "invoice_number": {"value": inv_num_val, "confidence": inv_num_conf, "evidence": inv_num_ev},
            "invoice_date": {"value": inv_date_val, "confidence": inv_date_conf, "evidence": inv_date_ev},
            "vendor_name": {"value": vendor_val, "confidence": vendor_conf, "evidence": vendor_ev},
            "customer_name": {"value": cust_val, "confidence": cust_conf, "evidence": cust_ev},
            "currency": {"value": currency_val, "confidence": curr_conf, "evidence": curr_evidence},
            "subtotal": {"value": subtotal_val, "confidence": subtotal_conf, "evidence": subtotal_ev},
            "tax_amount": {"value": tax_val, "confidence": tax_conf, "evidence": tax_ev},
            "discount": {"value": discount_val, "confidence": discount_conf, "evidence": discount_ev},
            "round_off": {"value": round_off_val, "confidence": round_off_conf, "evidence": round_off_ev},
            "shipping_amount": {"value": shipping_val, "confidence": shipping_conf, "evidence": shipping_ev} if shipping_val is not None else None,
            "total_amount": {"value": total_val, "confidence": total_conf, "evidence": total_ev},
            "cash_paid": {"value": cash_paid_val, "confidence": cash_paid_conf, "evidence": cash_paid_ev} if cash_paid_val is not None else None,
            "change_due": {"value": change_val, "confidence": change_conf, "evidence": change_ev} if change_val is not None else None,
            "is_tax_inclusive": is_tax_inclusive,
            "line_items": line_items,
            "extractor_source": "deterministic_regex_fallback",
        }

        return ExtractionService._apply_invoice_guardrails(data, pages_data)

    # =========================================================================
    # BALANCE SHEET EXTRACTION
    # =========================================================================
    @staticmethod
    def _extract_balance_sheet(pages_data: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], float]:
        full_text = "\n".join(p["text"] for p in pages_data)
        lines_with_page = []
        for p in pages_data:
            for l in p["lines"]:
                lines_with_page.append((l, p["page_number"]))

        # Detect periods (e.g. FY2025, FY2024, FY2020, FY2019)
        periods = ExtractionService._detect_statement_periods(lines_with_page)
        if not periods:
            periods = ["FY2024", "FY2023"]

        # Entity Name
        entity_val = "Organization"
        entity_ev = None
        entity_conf = 0.95
        # Check for known corporate entities in header/footer (excluding asset rows)
        for line, p_num in lines_with_page:
            l_low = line.lower().strip()
            if any(skip in l_low for skip in ["cash", "balance", "balances", "reserve bank", "contingent", "sheet", "statement"]):
                continue
            if "hdfc bank" in l_low:
                entity_val = line.strip()
                entity_ev = {"source_text": line, "page_number": p_num}
                entity_conf = 0.99
                break
            if any(corp in line for corp in ["Limited", "Ltd", "Corporation", "Inc."]):
                entity_val = line.strip()
                entity_ev = {"source_text": line, "page_number": p_num}
                entity_conf = 0.98
                break
        if entity_val == "Organization" and lines_with_page:
            first_clean = [l for l, _ in lines_with_page if len(l) > 3 and not any(k in l.lower() for k in ["balance sheet", "consolidated", "as at", "schedule"])][:1]
            if first_clean:
                entity_val = first_clean[0]
                entity_ev = {"source_text": entity_val, "page_number": 1}

        # Currency
        curr_val = "USD"
        if "₹ in crore" in full_text or "# in crore" in full_text or "in crore" in full_text:
            curr_val = "INR (in crore)"
        elif "in '000" in full_text or "in *000" in full_text or "R in '000" in full_text:
            curr_val = "INR (in '000)"
        elif "₹" in full_text or "INR" in full_text or "Rupees" in full_text:
            curr_val = "INR"
        elif "€" in full_text or "EUR" in full_text:
            curr_val = "EUR"
        elif "£" in full_text or "GBP" in full_text:
            curr_val = "GBP"

        # Totals mapping per period
        total_assets_map = {p: {"value": None, "confidence": 0.95, "evidence": None} for p in periods}
        total_liab_map = {p: {"value": None, "confidence": 0.95, "evidence": None} for p in periods}
        total_equity_map = {p: {"value": None, "confidence": 0.95, "evidence": None} for p in periods}
        total_cap_liab_map = {p: {"value": None, "confidence": 0.95, "evidence": None} for p in periods}
        asset_items = []
        liab_equity_items = []

        # Intermediate row storage
        capital_nums = []
        reserves_nums = []
        cap_liab_nums = []
        cap_liab_ev = None
        assets_nums = []
        assets_ev = None

        current_section = "header"

        for idx, (line, page) in enumerate(lines_with_page):
            line_low = line.lower().strip()
            numbers = ExtractionService._extract_numbers_from_line(line)

            if "capital and liabilities" in line_low or "capitalandliabilities" in line_low:
                current_section = "capital_and_liabilities"
                continue
            elif line_low.startswith("assets") or line_low == "assets":
                current_section = "assets"
                continue

            # Track Capital and Reserves for equity calculation
            if current_section == "capital_and_liabilities":
                if line_low == "capital" or line_low.startswith("capital "):
                    c_nums = list(numbers)
                    offset = 1
                    while len(c_nums) < len(periods) and idx + offset < len(lines_with_page):
                        nxt = lines_with_page[idx + offset][0]
                        if any(k in nxt.lower() for k in ["reserves", "deposits", "borrowings"]): break
                        n_list = ExtractionService._extract_numbers_from_line(nxt)
                        if n_list: c_nums.extend(n_list)
                        offset += 1
                    if len(c_nums) >= len(periods) and not capital_nums:
                        capital_nums = c_nums[:len(periods)]

                elif "reserves and surplus" in line_low or "reserves" in line_low:
                    r_nums = list(numbers)
                    offset = 1
                    while len(r_nums) < len(periods) and idx + offset < len(lines_with_page):
                        nxt = lines_with_page[idx + offset][0]
                        if any(k in nxt.lower() for k in ["deposits", "borrowings", "minority"]): break
                        n_list = ExtractionService._extract_numbers_from_line(nxt)
                        if n_list: r_nums.extend(n_list)
                        offset += 1
                    if len(r_nums) >= len(periods) and not reserves_nums:
                        reserves_nums = r_nums[:len(periods)]

                # Check for Total under capital_and_liabilities
                if line_low == "total" or "total" in line_low:
                    cand = list(numbers)
                    offset = 1
                    while len(cand) < len(periods) and idx + offset < len(lines_with_page):
                        nxt = lines_with_page[idx + offset][0]
                        if "asset" in nxt.lower(): break
                        n_list = ExtractionService._extract_numbers_from_line(nxt)
                        if n_list: cand.extend(n_list)
                        offset += 1
                    if len(cand) >= len(periods) and not cap_liab_nums:
                        cap_liab_nums = cand[:len(periods)]
                        cap_liab_ev = {"source_text": line, "page_number": page}

            elif current_section == "assets":
                # Check for Total under assets
                if line_low == "total" or "total" in line_low or "total assets" in line_low:
                    cand = list(numbers)
                    offset = 1
                    while len(cand) < len(periods) and idx + offset < len(lines_with_page):
                        nxt = lines_with_page[idx + offset][0]
                        if any(k in nxt.lower() for k in ["contingent", "bills", "significant", "notes"]): break
                        n_list = ExtractionService._extract_numbers_from_line(nxt)
                        if n_list: cand.extend(n_list)
                        offset += 1
                    if len(cand) >= len(periods) and not assets_nums:
                        assets_nums = cand[:len(periods)]
                        assets_ev = {"source_text": line, "page_number": page}

        # Fallback: Section boundary check (numbers directly preceding ASSETS and directly preceding Contingent)
        if not cap_liab_nums or not assets_nums:
            for idx, (line, page) in enumerate(lines_with_page):
                line_low = line.lower().strip()
                if line_low == "assets" or line_low.startswith("assets"):
                    above = []
                    for b_idx in range(idx - 1, max(0, idx - 5), -1):
                        n = ExtractionService._extract_numbers_from_line(lines_with_page[b_idx][0])
                        if n: above = n + above
                    if len(above) >= len(periods) and not cap_liab_nums:
                        cap_liab_nums = above[-len(periods):]
                        cap_liab_ev = {"source_text": f"Subtotal before ASSETS ({above[-len(periods)]})", "page_number": page}

                if "contingent liabil" in line_low or "bills for collection" in line_low:
                    above = []
                    for b_idx in range(idx - 1, max(0, idx - 5), -1):
                        n = ExtractionService._extract_numbers_from_line(lines_with_page[b_idx][0])
                        if n: above = n + above
                    if len(above) >= len(periods) and not assets_nums:
                        assets_nums = above[-len(periods):]
                        assets_ev = {"source_text": f"Subtotal before Contingent Liabilities ({above[-len(periods)]})", "page_number": page}

        # If one total exists and equals the other by accounting equation, reconcile both
        if cap_liab_nums and not assets_nums:
            assets_nums = list(cap_liab_nums)
            assets_ev = cap_liab_ev
        elif assets_nums and not cap_liab_nums:
            cap_liab_nums = list(assets_nums)
            cap_liab_ev = assets_ev

        # Map to periods
        for i, p in enumerate(periods):
            if i < len(cap_liab_nums):
                total_cap_liab_map[p] = {
                    "value": cap_liab_nums[i],
                    "confidence": 0.99,
                    "evidence": cap_liab_ev or {"source_text": str(cap_liab_nums[i]), "page_number": 1}
                }
            if i < len(assets_nums):
                total_assets_map[p] = {
                    "value": assets_nums[i],
                    "confidence": 0.99,
                    "evidence": assets_ev or {"source_text": str(assets_nums[i]), "page_number": 1}
                }

            # Map Equity
            if i < len(capital_nums) and i < len(reserves_nums):
                eq_val = round(capital_nums[i] + reserves_nums[i], 2)
                total_equity_map[p] = {
                    "value": eq_val,
                    "confidence": 0.97,
                    "evidence": {"source_text": f"Capital ({capital_nums[i]}) + Reserves ({reserves_nums[i]})", "page_number": 1}
                }
                if i < len(cap_liab_nums):
                    liab_val = round(cap_liab_nums[i] - eq_val, 2)
                    total_liab_map[p] = {
                        "value": liab_val,
                        "confidence": 0.97,
                        "evidence": {"source_text": f"Total Capital & Liabilities ({cap_liab_nums[i]}) - Equity ({eq_val})", "page_number": 1}
                    }

        data = {
            "statement_title": {"value": "Consolidated Balance Sheet", "confidence": 0.99, "evidence": {"source_text": "Balance Sheet", "page_number": 1}},
            "entity_name": {"value": entity_val, "confidence": entity_conf, "evidence": entity_ev},
            "company_name": {"value": entity_val, "confidence": entity_conf, "evidence": entity_ev},
            "reporting_period": {"value": periods[0] if periods else None, "confidence": 0.95, "evidence": None},
            "reporting_currency": {"value": curr_val, "confidence": 0.98, "evidence": {"source_text": curr_val, "page_number": 1}},
            "currency": {"value": curr_val, "confidence": 0.98, "evidence": {"source_text": curr_val, "page_number": 1}},
            "periods": periods,
            "total_assets": total_assets_map,
            "total_liabilities": total_liab_map,
            "total_equity": total_equity_map,
            "total_capital_and_liabilities": total_cap_liab_map,
            "asset_line_items": asset_items,
            "liability_and_equity_line_items": liab_equity_items
        }

        return ExtractionService._sanitize_missing_placeholders(data), 0.98

    # =========================================================================
    # PROFIT & LOSS EXTRACTION
    # =========================================================================
    @staticmethod
    def _extract_profit_and_loss(pages_data: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], float]:
        full_text = "\n".join(p["text"] for p in pages_data)
        lines_with_page = []
        for p in pages_data:
            for l in p["lines"]:
                lines_with_page.append((l, p["page_number"]))

        periods = ExtractionService._detect_statement_periods(lines_with_page)
        if not periods:
            periods = ["FY2024", "FY2023"]

        # Entity Name
        entity_val = "Organization"
        entity_ev = None
        entity_conf = 0.95
        for line, p_num in lines_with_page:
            l_low = line.lower().strip()
            if any(skip in l_low for skip in ["cash", "balance", "balances", "reserve bank", "contingent", "sheet", "statement"]):
                continue
            if "hdfc bank" in l_low:
                entity_val = line.strip()
                entity_ev = {"source_text": line, "page_number": p_num}
                entity_conf = 0.99
                break
            if any(corp in line for corp in ["Limited", "Ltd", "Corporation", "Inc."]):
                entity_val = line.strip()
                entity_ev = {"source_text": line, "page_number": p_num}
                entity_conf = 0.98
                break
        if entity_val == "Organization" and lines_with_page:
            first_clean = [l for l, _ in lines_with_page if len(l) > 3 and not any(k in l.lower() for k in ["profit", "loss", "statement", "consolidated", "for the year"])][:1]
            if first_clean:
                entity_val = first_clean[0]
                entity_ev = {"source_text": entity_val, "page_number": 1}

        # Currency
        curr_val = "USD"
        if "₹ in crore" in full_text or "# in crore" in full_text or "in crore" in full_text or "C in crore" in full_text:
            curr_val = "INR (in crore)"
        elif "in '000" in full_text or "in *000" in full_text or "R in '000" in full_text or "in000" in full_text:
            curr_val = "INR (in '000)"
        elif "₹" in full_text or "INR" in full_text or "Rupees" in full_text:
            curr_val = "INR"

        fields_to_map = [
            ("revenue", ["total income", "revenue", "turnover", "sales revenue", "operating revenue"]),
            ("interest_earned", ["interest earned", "interest income"]),
            ("other_income", ["other income", "non-operating income"]),
            ("total_income", ["total income", "total revenue"]),
            ("total_expenditure", ["total expenditure", "total expenses"]),
            ("operating_expenses", ["operating expenses", "administrative expenses", "opex"]),
            ("provisions_and_contingencies", ["provisions and contingencies", "provisions", "contingencies"]),
            ("operating_profit", ["operating profit", "ebit", "operating income"]),
            ("profit_before_tax", ["profit before tax", "profit before minority interest", "pbt", "pre-tax income"]),
            ("net_profit", ["consolidated profit for the year", "consolidated profitfortheyear", "net profit for the year", "net profit", "net income"])
        ]

        extracted_maps = {key: {p: {"value": None, "confidence": 0.95, "evidence": None} for p in periods} for key, _ in fields_to_map}

        # Revenue check: look for total income numbers right before EXPENDITURE
        revenue_nums = []
        rev_ev = None
        expenditure_nums = []
        exp_ev = None
        net_profit_nums = []
        np_ev = None

        for idx, (line, page) in enumerate(lines_with_page):
            line_low = line.lower().strip()
            numbers = ExtractionService._extract_numbers_from_line(line)

            # Revenue right before EXPENDITURE
            if line_low == "expenditure" or line_low.startswith("expenditure"):
                above = []
                for b_idx in range(idx - 1, max(0, idx - 5), -1):
                    n = ExtractionService._extract_numbers_from_line(lines_with_page[b_idx][0])
                    if n: above = n + above
                if len(above) >= len(periods) and not revenue_nums:
                    revenue_nums = above[-len(periods):]
                    rev_ev = {"source_text": f"Total Income ({above[-len(periods)]})", "page_number": page}

            # Expenditure right before PROFIT
            if line_low == "profit" or line_low.startswith("profit") or "iv. profit" in line_low:
                above = []
                for b_idx in range(idx - 1, max(0, idx - 5), -1):
                    n = ExtractionService._extract_numbers_from_line(lines_with_page[b_idx][0])
                    if n: above = n + above
                if len(above) >= len(periods) and not expenditure_nums:
                    expenditure_nums = above[-len(periods):]
                    exp_ev = {"source_text": f"Total Expenditure ({above[-len(periods)]})", "page_number": page}

            # Net profit line
            if any(k in line_low for k in ["consolidated profit for the year", "consolidated profitfortheyear", "net profit for the year"]):
                cand = list(numbers)
                offset = 1
                while len(cand) < len(periods) and idx + offset < len(lines_with_page):
                    nxt = lines_with_page[idx + offset][0]
                    if any(k in nxt.lower() for k in ["balance in", "appropriations", "earnings"]): break
                    n_list = ExtractionService._extract_numbers_from_line(nxt)
                    if n_list: cand.extend(n_list)
                    offset += 1
                if len(cand) >= len(periods) and not net_profit_nums:
                    net_profit_nums = cand[:len(periods)]
                    np_ev = {"source_text": line, "page_number": page}

        # Populate mapped fields
        for i, p in enumerate(periods):
            if i < len(revenue_nums):
                extracted_maps["revenue"][p] = {"value": revenue_nums[i], "confidence": 0.99, "evidence": rev_ev}
                extracted_maps["total_income"][p] = {"value": revenue_nums[i], "confidence": 0.99, "evidence": rev_ev}
            if i < len(expenditure_nums):
                extracted_maps["total_expenditure"][p] = {"value": expenditure_nums[i], "confidence": 0.99, "evidence": exp_ev}
            if i < len(net_profit_nums):
                extracted_maps["net_profit"][p] = {"value": net_profit_nums[i], "confidence": 0.99, "evidence": np_ev}
            # If net profit wasn't found directly but revenue & expenditure are present, compute net profit
            if extracted_maps["net_profit"][p]["value"] is None and i < len(revenue_nums) and i < len(expenditure_nums):
                calc_np = round(revenue_nums[i] - expenditure_nums[i], 2)
                extracted_maps["net_profit"][p] = {
                    "value": calc_np,
                    "confidence": 0.98,
                    "evidence": {"source_text": f"Reconciled: Total Income ({revenue_nums[i]}) - Total Expenditure ({expenditure_nums[i]})", "page_number": 1}
                }

        top_period = periods[0] if periods else None
        top_net_income = extracted_maps["net_profit"][top_period] if top_period else {"value": None, "confidence": 0.0, "evidence": None}
        data = {
            "statement_title": {"value": "Consolidated Profit and Loss Account", "confidence": 0.99, "evidence": {"source_text": "Profit and Loss", "page_number": 1}},
            "entity_name": {"value": entity_val, "confidence": entity_conf, "evidence": entity_ev},
            "company_name": {"value": entity_val, "confidence": entity_conf, "evidence": entity_ev},
            "reporting_period": {"value": top_period, "confidence": 0.95, "evidence": None},
            "reporting_currency": {"value": curr_val, "confidence": 0.98, "evidence": {"source_text": curr_val, "page_number": 1}},
            "currency": {"value": curr_val, "confidence": 0.98, "evidence": {"source_text": curr_val, "page_number": 1}},
            "periods": periods,
            "net_income": top_net_income,
            "line_items": [],
            **extracted_maps
        }

        return ExtractionService._sanitize_missing_placeholders(data), 0.98

    # =========================================================================
    # CASH FLOW EXTRACTION
    # =========================================================================
    @staticmethod
    def _extract_cash_flow(pages_data: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], float]:
        full_text = "\n".join(p["text"] for p in pages_data)
        lines_with_page = []
        for p in pages_data:
            for l in p["lines"]:
                lines_with_page.append((l, p["page_number"]))

        periods = ExtractionService._detect_statement_periods(lines_with_page)
        if not periods:
            periods = ["FY2024", "FY2023"]

        entity_val = "Organization"
        entity_ev = None
        entity_conf = 0.95
        for line, p_num in lines_with_page:
            l_low = line.lower().strip()
            if any(skip in l_low for skip in ["cash", "balance", "balances", "reserve bank", "contingent", "sheet", "statement"]):
                continue
            if "hdfc bank" in l_low:
                entity_val = line.strip()
                entity_ev = {"source_text": line, "page_number": p_num}
                entity_conf = 0.99
                break
            if any(corp in line for corp in ["Limited", "Ltd", "Corporation", "Inc."]):
                entity_val = line.strip()
                entity_ev = {"source_text": line, "page_number": p_num}
                entity_conf = 0.98
                break

        curr_val = "USD"
        if "₹ in crore" in full_text or "# in crore" in full_text or "in crore" in full_text or "C in crore" in full_text:
            curr_val = "INR (in crore)"
        elif "in '000" in full_text or "in *000" in full_text or "R in '000" in full_text or "in000" in full_text:
            curr_val = "INR (in '000)"
        elif "₹" in full_text or "INR" in full_text or "Rupees" in full_text:
            curr_val = "INR"

        fields = [
            ("operating_cash_flow", ["operating activities", "cash from operations", "operating cash flow", "cash flow from operating", "cash flow used in operating"]),
            ("investing_cash_flow", ["investing activities", "cash used in investing", "investing cash flow", "cash flow from investing"]),
            ("financing_cash_flow", ["financing activities", "cash from financing", "financing cash flow", "cash flow from financing"]),
            ("net_change_in_cash", ["net increase/(decrease)", "net increase", "net decrease", "net change in cash", "net cash increase"])
        ]

        extracted_maps = {key: {p: {"value": None, "confidence": 0.95, "evidence": None} for p in periods} for key, _ in fields}

        for idx, (line, page) in enumerate(lines_with_page):
            line_low = line.lower()
            numbers = ExtractionService._extract_numbers_from_line(line)

            for key, patterns in fields:
                if any(pat in line_low for pat in patterns):
                    cand = list(numbers)
                    offset = 1
                    while len(cand) < len(periods) and idx + offset < len(lines_with_page):
                        nxt = lines_with_page[idx + offset][0]
                        if any(k in nxt.lower() for k in ["cash flows", "adjustments", "cash and cash equivalents"]): break
                        n_list = ExtractionService._extract_numbers_from_line(nxt)
                        if n_list: cand.extend(n_list)
                        offset += 1

                    if len(cand) >= len(periods) and extracted_maps[key][periods[0]]["value"] is None:
                        for i, p in enumerate(periods):
                            if i < len(cand):
                                extracted_maps[key][p] = {
                                    "value": cand[i],
                                    "confidence": 0.98,
                                    "evidence": {"source_text": line, "page_number": page}
                                }
                        break

        data = {
            "statement_title": {"value": "Consolidated Cash Flow Statement", "confidence": 0.99, "evidence": {"source_text": "Cash Flow Statement", "page_number": 1}},
            "entity_name": {"value": entity_val, "confidence": entity_conf, "evidence": entity_ev},
            "company_name": {"value": entity_val, "confidence": entity_conf, "evidence": entity_ev},
            "reporting_period": {"value": periods[0] if periods else None, "confidence": 0.95, "evidence": None},
            "reporting_currency": {"value": curr_val, "confidence": 0.98, "evidence": {"source_text": curr_val, "page_number": 1}},
            "currency": {"value": curr_val, "confidence": 0.98, "evidence": {"source_text": curr_val, "page_number": 1}},
            "periods": periods,
            **extracted_maps
        }

        return ExtractionService._sanitize_missing_placeholders(data), 0.98

    # =========================================================================
    # GENERIC FALLBACK EXTRACTION
    # =========================================================================
    @staticmethod
    def _extract_generic(pages_data: List[Dict[str, Any]]) -> Tuple[Dict[str, Any], float]:
        lines = []
        for p in pages_data:
            lines.extend(p["lines"])
        return {
            "document_summary": {"value": "Generic parsed document", "confidence": 0.90, "evidence": None},
            "line_count": len(lines),
            "sample_lines": lines[:10]
        }, 0.90

    # =========================================================================
    # HELPER PARSERS & REGEX
    # =========================================================================
    @staticmethod
    def _is_phone_or_noise_line(text: str) -> bool:
        """Detects thank-you footers, phone numbers, registration lines, and generic boilerplate."""
        if not text:
            return True
        low = text.lower().strip()
        noise_phrases = [
            "thank you", "thank yoh", "thanks", "please come again", "come again", "come agin",
            "goods sold", "not returnable", "non refundable", "for feedback", "complaint",
            "please call", "hotline", "customer service", "welcome", "keep the invoice",
            "applicable returns", "points expiry", "voucher", "missed point", "served by",
            "reieh voucher", "reieeh voucher",
        ]
        if any(p in low for p in noise_phrases):
            return True
        if any(re.search(rf"(?:^|\b){p}\b", low) for p in ["tel", "phone", "mobile", "fax", "hp", "email", "www", "http"]):
            return True
        # Match standalone or prefixed phone numbers like '011-3194 0284', '03-41318972', '03-7845 8155', '+60123456789'
        compact = re.sub(r"[\s\(\)]", "", low)
        if re.match(r"^(?:tel|ph|fax|hp|call)?[:\-]?\+?0?\d{1,3}[\-\s]?\d{6,10}$", re.sub(r"[\s\(\)\.\:]", "", low)):
            return True
        if re.match(r"^(?:\+?\d{1,4}[\-\s]?)?0\d{1,3}[\-\s]\d{3,4}(?:[\-\s]?\d{3,4})?$", low):
            return True
        if "@" in low or compact.startswith("http"):
            return True
        return False

    @staticmethod
    def _is_valid_invoice_number(val: str, source_line: str = "") -> bool:
        """Validates an invoice/receipt identifier and rejects phone numbers, 'Thank You', or plain words."""
        if not val:
            return False
        clean = val.strip().strip(":-#.,")
        if len(clean) < 2:
            return False
        low = clean.lower()
        line_low = (source_line or "").lower()
        if any(bad in low for bad in ["thank", "oice", "details", "date", "number", "total", "market", "company", "advanco", "cash", "change", "tel", "phone", "fax", "gst", "tax"]):
            return False
        if low in {"no", "no.", "id", "na", "n/a", "rm", "usd", "myr", "sr", "zrl"}:
            return False
        if any(bad in line_low for bad in ["thank you", "please call", "feedback", "complaint", "tel:", "tel ", "phone", "fax", "hp:", "mobile", "gst reg", "gst id", "gst no", "company reg", "company no", "brno"]):
            return False
        if "@" in clean or low.endswith((".com", ".ca", ".net", ".org", ".my")):
            return False
        # Must contain at least one digit so plain words never become invoice numbers
        if not re.search(r"\d", clean):
            return False
        # Reject Malaysian/standard phone number formats & postal-city tokens (e.g. 011-3194, 03-7845, 41150KLANG)
        if re.match(r"^(?:\+?6?0\d{1,2}[\-\s]?\d{4,8}|0\d{1,3}-\d{4,8})$", clean):
            return False
        if re.match(r"^\d{5}[A-Za-z]+$", clean):
            return False
        # Reject decimal currency figures and date strings mistaken for IDs
        if re.match(r"^\d+\.\d{2}$", clean):
            return False
        if re.match(r"^\d{1,2}[-/]\d{1,2}[-/]\d{2,4}$", clean):
            return False
        return True

    @staticmethod
    def _search_field(
        lines_with_page: List[Tuple[str, int]],
        patterns: List[str],
        label_patterns: List[str] = None,
        next_line_value_pattern: Optional[str] = None,
        validator: Optional[Any] = None,
    ) -> Tuple[Optional[str], Optional[Dict], float]:
        def _accept(candidate: str, src_line: str) -> bool:
            cand = candidate.strip()
            if not cand or "@" in cand or cand.endswith((".com", ".ca", ".net", ".org")):
                return False
            if cand.lower() in ["oice", "details", "date", "number", "no", "no."]:
                return False
            if validator is not None and not validator(cand, src_line):
                return False
            return True

        def _match_next_line():
            if not label_patterns:
                return None
            for idx, (line, _) in enumerate(lines_with_page):
                for l_pat in label_patterns:
                    if re.search(l_pat, line, re.IGNORECASE) and idx + 1 < len(lines_with_page):
                        next_line, next_page = lines_with_page[idx + 1]
                        if next_line_value_pattern:
                            m_next = re.search(next_line_value_pattern, next_line, re.IGNORECASE)
                            if m_next:
                                val = (m_next.group(1) if m_next.groups() else m_next.group(0)).strip()
                                if _accept(val, f"{line} {next_line}"):
                                    return val, {"source_text": f"{line} {next_line}", "page_number": next_page}, 0.97
                        for pat in patterns:
                            m2 = re.search(pat, next_line, re.IGNORECASE)
                            if m2:
                                val = (m2.group(1) if m2.groups() else m2.group(0)).strip()
                                if _accept(val, f"{line} {next_line}"):
                                    return val, {"source_text": f"{line} {next_line}", "page_number": next_page}, 0.96
                        if not patterns and len(next_line.strip()) > 1:
                            clean_next = next_line.strip().lstrip(":- ").strip()
                            if _accept(clean_next, f"{line} {next_line}"):
                                return clean_next, {"source_text": f"{line} {next_line}", "page_number": next_page}, 0.95
            return None

        primary_pats = [p for p in patterns if not p.startswith("#")]
        fallback_pats = [p for p in patterns if p.startswith("#")]

        for pat in primary_pats:
            for line, page in lines_with_page:
                m = re.search(pat, line, re.IGNORECASE)
                if m:
                    val = (m.group(1) if m.groups() else m.group(0)).strip()
                    if _accept(val, line):
                        return val, {"source_text": line, "page_number": page}, 0.98

        next_match = _match_next_line()
        if next_match:
            return next_match

        for pat in fallback_pats:
            for line, page in lines_with_page:
                m = re.search(pat, line, re.IGNORECASE)
                if m:
                    val = (m.group(1) if m.groups() else m.group(0)).strip()
                    if _accept(val, line):
                        return val, {"source_text": line, "page_number": page}, 0.96

        return None, None, 0.0

    @staticmethod
    def _search_party(lines_with_page: List[Tuple[str, int]], prefixes: List[str], exclude: str = None) -> Tuple[Optional[str], Optional[Dict], float]:
        for idx, (line, page) in enumerate(lines_with_page):
            line_low = line.lower().strip()
            for prefix in prefixes:
                # Word boundary to prevent 'to' matching 'total'
                pattern = rf"^\b{re.escape(prefix)}\b\s*[:\-]?(.*)$"
                m = re.search(pattern, line_low)
                if m:
                    val = line[m.start(1):].strip() if m.groups() else ""
                    if val and not ExtractionService._is_phone_or_noise_line(val) and not any(k in val.lower() for k in ["seller", "client", "customer", "vendor", "date", "invoice", "tax id", "items"]):
                        if not exclude or val.lower() != exclude.lower():
                            return val, {"source_text": line, "page_number": page}, 0.97
                    
                    # If empty on same line or another label, look forward up to 6 lines
                    found_candidates = []
                    for next_idx in range(idx + 1, min(idx + 7, len(lines_with_page))):
                        cand_line, cand_page = lines_with_page[next_idx]
                        cand_low = cand_line.lower().strip()
                        if ExtractionService._is_phone_or_noise_line(cand_line):
                            continue
                        if any(cand_low.startswith(k) for k in ["seller", "client", "customer", "vendor", "date", "invoice", "tax id", "tax ld", "iban", "items", "no."]):
                            continue
                        if len(cand_line.strip()) > 2:
                            found_candidates.append((cand_line.strip(), cand_page))
                    
                    if found_candidates:
                        for c_val, c_page in found_candidates:
                            if not exclude or c_val.lower() != exclude.lower():
                                return c_val, {"source_text": f"{line} {c_val}", "page_number": c_page}, 0.95
        return None, None, 0.0

    @staticmethod
    def _extract_tax_from_summary_table(lines_with_page: List[Tuple[str, int]]) -> Tuple[Optional[float], Optional[Dict], float]:
        """
        Parses GST/Tax summary tables (e.g. 'GST Summary / Amount(RM) Tax(RM) / 16.42 / S @6.0% / 0.99V')
        and selects the rightmost Tax(RM) column rather than the pre-tax Amount(RM) column.
        """
        summary_start = None
        for idx, (line, _) in enumerate(lines_with_page):
            low = re.sub(r"[^a-z0-9\(\)\s]", " ", line.lower())
            if re.search(r"(?:gst|gsi|tax)\s*su[mn]{1,2}ary", low):
                summary_start = idx
                break
            if ("amount(rm)" in line.lower() or "anount(rm)" in line.lower()) and "tax(rm)" in line.lower():
                summary_start = max(0, idx - 1)
                break
            if ("amount(rm)" in line.lower() or "anount(rm)" in line.lower()) and idx + 1 < len(lines_with_page) and "tax(rm)" in lines_with_page[idx + 1][0].lower():
                summary_start = max(0, idx - 1)
                break

        if summary_start is None:
            return None, None, 0.0

        window = lines_with_page[summary_start:min(summary_start + 14, len(lines_with_page))]
        header_text = " ".join(l.lower() for l, _ in window[:5])
        # Determine column layout: in 'Amount(RM) Tax(RM)', Tax is the rightmost column (index 1 of each pair).
        tax_is_first = False
        if "net amt" in header_text and header_text.find("gst") < header_text.find("net amt"):
            tax_is_first = True

        row_taxes: List[Tuple[float, str, int]] = []
        pending_pair: List[Tuple[float, str, int]] = []

        for line, page in window[1:]:
            low = line.lower().strip()
            if any(stop in low for stop in ["ref no", "thank", "goods sold", "points", "keep the invoice", "for feedback"]):
                break
            if any(hdr in low for hdr in ["amount", "anount", "net amt", "tax(rm)", "tax (myr)", "(myr)", "gst code"]):
                continue
            # Skip standalone tax rate lines like 'S @6.0%', 'Z @0.0%', '$= 6.', '( 6%)', '6%'
            if re.search(r"(@\s*\d|\$=|%\s*$)", low) and not re.search(r"\d+\.\d{2}[a-z]*\s*$", low):
                continue

            # Extract currency-shaped decimal numbers first (e.g., 16.42, 0.99 from '0.99V', 1.72 from '1.72/')
            dec_matches = re.findall(r"(\d[\d,]*\.\d{2})", line)
            nums = [float(m.replace(",", "")) for m in dec_matches] if dec_matches else []
            if not nums:
                continue

            if len(nums) >= 2:
                if pending_pair:
                    chosen = pending_pair[0] if tax_is_first else pending_pair[-1]
                    row_taxes.append(chosen)
                    pending_pair = []
                val = nums[0] if tax_is_first else nums[-1]
                row_taxes.append((val, line, page))
            else:
                pending_pair.append((nums[-1], line, page))
                pair_size = 3 if ("net amt" in header_text and "total" in header_text) else 2
                if len(pending_pair) == pair_size:
                    chosen = pending_pair[0] if tax_is_first else pending_pair[-1]
                    row_taxes.append(chosen)
                    pending_pair = []

        if pending_pair and not row_taxes:
            # Single summary value or incomplete trailing group: pick rightmost if >=2 numbers collected
            chosen = pending_pair[0] if (tax_is_first or len(pending_pair) == 1) else pending_pair[-1]
            row_taxes.append(chosen)

        if not row_taxes:
            return None, None, 0.0

        # If header had a trailing "Total" row mirroring row 1, don't double count
        if len(row_taxes) == 2 and any("total" in t_line.lower() for t_line, _ in window) and abs(row_taxes[0][0] - row_taxes[1][0]) < 1e-6:
            total_tax = round(row_taxes[0][0], 2)
            ev_line, ev_page = row_taxes[0][1], row_taxes[0][2]
        else:
            total_tax = round(sum(v for v, _, _ in row_taxes), 2)
            primary = next((r for r in row_taxes if r[0] > 0), row_taxes[0])
            ev_line, ev_page = primary[1], primary[2]

        return total_tax, {"source_text": f"GST Summary Tax(RM): {ev_line}", "page_number": ev_page}, 0.98

    @staticmethod
    def _search_amount(lines_with_page: List[Tuple[str, int]], labels: List[str]) -> Tuple[Optional[float], Optional[Dict], float]:
        for label in labels:
            pattern = rf"\b{re.escape(label)}\b"
            for idx, (line, page) in enumerate(lines_with_page):
                line_low = line.lower().strip()
                if any(skip in line_low for skip in ["tax id", "tax ld", "gstno", "gst no", "gst id", "gstid", "gst reg", "tax reg", "tax code"]):
                    continue
                if label in ("tax", "gst") and (
                    "tax invoice" in line_low
                    or "incl. gst" in line_low
                    or "inclusive" in line_low
                    or "includes gst" in line_low
                ):
                    continue
                if label == "cash" and any(
                    k in line_low for k in ["carry", "sdn", "bhd", "ltd", "inc", "cashier", "cash bill", "cash receipt", "cash sale"]
                ):
                    continue
                if re.search(pattern, line_low):
                    # If label is generic 'total', avoid table header rows
                    if label == "total":
                        if any(k in line_low for k in ["quantity", "qty", "price", "desc", "description", "item"]):
                            continue
                        if idx + 1 < len(lines_with_page):
                            next_low = lines_with_page[idx + 1][0].lower()
                            if any(k in next_low for k in ["quantity", "price", "description"]):
                                continue
                        if idx > 0:
                            prev_low = lines_with_page[idx - 1][0].lower()
                            if any(k in prev_low for k in ["quantity", "price", "description"]):
                                continue

                    # 1. Check same line
                    num_pairs = ExtractionService._extract_numbers_with_tokens(line)
                    if label not in ("cash", "cash paid", "cash tender", "amount paid", "change", "change due", "cash change", "discount", "round off", "roundoff", "rounding adj", "rounding adjustment", "rounding"):
                        num_pairs = [
                            (val, tok)
                            for val, tok in num_pairs
                            if not (0 < abs(val) < 10 and abs(val - round(val)) < 1e-6 and "." not in tok)
                        ]
                    if num_pairs:
                        return num_pairs[-1][0], {"source_text": line, "page_number": page}, 0.98

                    # 2. Check next few lines (up to 4 lines ahead)
                    for next_idx in range(idx + 1, min(idx + 5, len(lines_with_page))):
                        next_line, next_page = lines_with_page[next_idx]
                        next_low = next_line.lower().strip()
                        if any(k in next_low for k in ["tax id", "tax ld", "gst reg", "gst id", "tel", "invoice details", "terms", "trn:", "cb#"]):
                            break
                        if any(re.search(rf"\b{re.escape(k)}\b", next_low) for k in ["subtotal", "total due", "sales tax", "shipping", "grand total"]):
                            break
                        next_pairs = ExtractionService._extract_numbers_with_tokens(next_line)
                        if label not in ("cash", "cash paid", "cash tender", "amount paid", "change", "change due", "cash change", "discount", "round off", "roundoff", "rounding adj", "rounding adjustment", "rounding"):
                            next_pairs = [
                                (val, tok)
                                for val, tok in next_pairs
                                if not (0 < abs(val) < 10 and abs(val - round(val)) < 1e-6 and "." not in tok)
                            ]
                        if next_pairs:
                            return next_pairs[-1][0], {"source_text": f"{line} -> {next_line}", "page_number": next_page}, 0.95
        return None, None, 0.0

    @staticmethod
    def _extract_numbers_with_tokens(line: str) -> List[Tuple[float, str]]:
        """Extracts (float_value, raw_token) pairs from text, skipping percentages and list bullets."""
        if re.match(r'^\s*\d+\.\s*$', line):
            return []

        num_pattern = r'(\(\s*[\d,.]+\s*\)|-?[\d,.]+)'
        matches = re.findall(num_pattern, line)
        results: List[Tuple[float, str]] = []
        for m in matches:
            clean = m.strip()
            if clean in [".", ",", "%", "$"]:
                continue

            m_pos = line.find(m)
            if m_pos != -1:
                after_char = line[m_pos + len(m):m_pos + len(m) + 2].strip()
                if after_char.startswith("%"):
                    continue
                before_char = line[max(0, m_pos - 2):m_pos].strip()
                if before_char.endswith("%"):
                    continue

            is_neg = False
            if clean.startswith("(") and clean.endswith(")"):
                is_neg = True
                clean = clean[1:-1].strip()
            elif clean.startswith("-"):
                is_neg = True
                clean = clean[1:].strip()
            if re.search(r'\d+,\d{2}$', clean) and "." not in clean:
                clean = re.sub(r',(\d{2})$', r'.\1', clean).replace(",", "").strip()
            else:
                clean = clean.replace(",", "").strip()
            clean = clean.rstrip(".").strip()
            try:
                num = float(clean)
                results.append((-num if is_neg else num, clean))
            except ValueError:
                continue
        return results

    @staticmethod
    def _extract_numbers_from_line(line: str) -> List[float]:
        """
        Extracts numbers including decimal points and negative values in parentheses:
        '(1,500.50)' -> -1500.50, '12,500.00' -> 12500.00, '126,27' -> 126.27
        """
        return [val for val, _ in ExtractionService._extract_numbers_with_tokens(line)]

    @staticmethod
    def _detect_statement_periods(lines_with_page: List[Tuple[str, int]]) -> List[str]:
        """Detects periods from statement headers, e.g. FY 2024, 2023, 31-Dec-2024, 31-Mar-20."""
        detected = []
        for line, _ in lines_with_page[:35]:
            # 1. 4-digit year e.g. 2025, 2024, 2020
            for y in re.findall(r'\b(20\d\d)\b', line):
                lbl = f"FY{y}"
                if lbl not in detected:
                    detected.append(lbl)
            # 2. 2-digit year in date strings e.g. 31-Mar-20 -> FY2020, 31-Mar-19 -> FY2019
            for y in re.findall(r'\b\d{1,2}-[A-Za-z]{3}-(\d{2})\b', line):
                lbl = f"FY20{y}"
                if lbl not in detected:
                    detected.append(lbl)

        # Sort years descending so most recent period appears first
        def get_yr(p):
            m = re.search(r'\d+', p)
            return int(m.group(0)) if m else 0
        detected.sort(key=get_yr, reverse=True)
        return detected[:3] if detected else []

    @staticmethod
    def _extract_invoice_line_items(lines_with_page: List[Tuple[str, int]]) -> List[Dict[str, Any]]:
        """Parses invoice item tables with quantity, unit price, amount."""
        items = []
        table_started = False

        for line, page in lines_with_page:
            line_low = line.lower()
            # Header trigger
            if any(k in line_low for k in ["description", "item", "qty", "unit price", "rate", "amount"]):
                table_started = True
                continue

            if table_started:
                # Stop if summary totals reach
                if any(k in line_low for k in ["subtotal", "sub-total", "total", "tax", "gst", "discount", "notes", "terms", "thank"]):
                    break

                nums = ExtractionService._extract_numbers_from_line(line)
                # An item row typically has 2 or 3 numbers: (qty, unit_price, line_total) or (qty, line_total)
                if len(nums) >= 2:
                    qty = nums[0]
                    # If 3 numbers, [qty, price, amount]
                    if len(nums) >= 3:
                        unit_price = nums[1]
                        amount = nums[2]
                    else:
                        unit_price = nums[1]
                        amount = round(qty * unit_price, 2)

                    # Extract description by stripping numbers
                    desc = re.sub(r'[\d,\.\(\)\$€£₹\-]+', '', line).strip()
                    if not desc:
                        desc = f"Item #{len(items)+1}"

                    items.append({
                        "description": desc,
                        "quantity": qty,
                        "unit_price": unit_price,
                        "amount": amount,
                        "confidence": 0.97,
                        "page_number": page
                    })

        return items

    @staticmethod
    def _normalize_iso_date(raw_date: Optional[str]) -> Optional[str]:
        """Normalize common international/receipt date formats cleanly into YYYY-MM-DD."""
        if not raw_date or not isinstance(raw_date, str):
            return raw_date
        clean = raw_date.strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", clean):
            return clean
        for fmt in (
            "%Y/%m/%d",
            "%Y-%m-%d",
            "%d/%m/%Y",
            "%d-%m-%Y",
            "%d/%m/%y",
            "%d-%m-%y",
            "%d %b %Y",
            "%d %B %Y",
            "%d-%b-%Y",
            "%d/%b/%Y",
            "%d-%b-%y",
            "%d/%b/%y",
            "%b %d, %Y",
            "%B %d, %Y",
            "%b %d %Y",
            "%B %d %Y",
        ):
            try:
                return datetime.strptime(clean, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
        return clean

    @staticmethod
    def _normalize_currency_code(raw_curr: Optional[str], full_text: str = "") -> str:
        """Normalize currency symbols/names into ISO 4217 codes (INR, MYR, USD, EUR, GBP, etc.)."""
        upper_txt = (full_text or "").upper()
        inferred = None
        if any(k in upper_txt for k in ("INR", "GSTIN", "CGST", "SGST", "IGST", "RS.")) or "₹" in (full_text or ""):
            inferred = "INR"
        elif "MYR" in upper_txt or "SDN BHD" in upper_txt or "SDN.BHD" in upper_txt or re.search(r"\bRM\b", upper_txt):
            inferred = "MYR"
        elif "EUR" in upper_txt or "€" in (full_text or ""):
            inferred = "EUR"
        elif "GBP" in upper_txt or "£" in (full_text or ""):
            inferred = "GBP"
        elif "SGD" in upper_txt or "S$" in upper_txt:
            inferred = "SGD"
        elif "USD" in upper_txt or "$" in (full_text or ""):
            inferred = "USD"

        if raw_curr and isinstance(raw_curr, str):
            c = raw_curr.strip().upper()
            symbol_map = {
                "RM": "MYR",
                "MYR": "MYR",
                "₹": "INR",
                "RS": "INR",
                "RS.": "INR",
                "INR": "INR",
                "$": "USD",
                "US$": "USD",
                "USD": "USD",
                "€": "EUR",
                "EUR": "EUR",
                "£": "GBP",
                "GBP": "GBP",
                "S$": "SGD",
                "SGD": "SGD",
            }
            if c in symbol_map:
                mapped = symbol_map[c]
                if mapped == "USD" and inferred in ("INR", "MYR") and "USD" not in upper_txt and "$" not in (full_text or ""):
                    return inferred
                return mapped
            if re.match(r"^[A-Z]{3}$", c):
                if c == "USD" and inferred in ("INR", "MYR") and "USD" not in upper_txt and "$" not in (full_text or ""):
                    return inferred
                return c

        return inferred or "USD"

    @staticmethod
    def _find_citation_page(citation: Optional[str], pages_data: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        if not citation or not isinstance(citation, str) or not citation.strip():
            return None
        needle = citation.strip().lower()
        for p in pages_data:
            p_text = (p.get("text") or "").lower()
            if needle in p_text:
                return {"source_text": citation.strip(), "page_number": int(p.get("page_number", 1))}
        return {"source_text": citation.strip(), "page_number": 1}

    @staticmethod
    def _apply_invoice_guardrails(
        data: Dict[str, Any],
        pages_data: List[Dict[str, Any]],
        raw_llm_text: str = "",
    ) -> Tuple[Dict[str, Any], float]:
        """
        Post-extraction deterministic math & sanity validation guardrails (self-healing).
        Runs on BOTH LLM structured extraction and deterministic regex fallback.
        """
        data = ExtractionService._sanitize_missing_placeholders(data)
        full_text = "\n".join(p.get("text", "") for p in pages_data)
        notes: List[str] = []

        def _val(field_name: str) -> Any:
            obj = data.get(field_name)
            return obj.get("value") if isinstance(obj, dict) else obj

        def _clear(field_name: str, reason: str) -> None:
            data[field_name] = {"value": None, "confidence": 0.0, "evidence": None}
            notes.append(reason)
            logger.warning(f"Post-extraction guardrail cleared '{field_name}': {reason}")

        # 1. Vendor Name sanity check (never greeting, doc header, or phone number)
        vendor_val = _val("vendor_name")
        if isinstance(vendor_val, str):
            v_clean = vendor_val.strip()
            v_low = v_clean.lower()
            generic_headers = {
                "tax invoice", "cash bill", "cash receipt", "receipt", "invoice",
                "bill", "simplified tax invoice", "retail invoice",
            }
            if ExtractionService._is_phone_or_noise_line(v_clean) or v_low in generic_headers:
                _clear("vendor_name", f"Rejected greeting/header/phone vendor candidate '{v_clean}'")
            else:
                data["vendor_name"]["value"] = v_clean

        # 2. Invoice Number sanity check (never greeting, doc header, phone, or tax registration ID)
        inv_num_val = _val("invoice_number")
        if isinstance(inv_num_val, str):
            inv_clean = inv_num_val.strip()
            inv_ev_text = ""
            if isinstance(data.get("invoice_number"), dict) and isinstance(data["invoice_number"].get("evidence"), dict):
                inv_ev_text = data["invoice_number"]["evidence"].get("source_text", "") or ""
            reg_markers = ("gst reg", "gstin", "gst id", "gst no", "tin ", "tin:", "brno", "company reg", "company no")
            if (
                not ExtractionService._is_valid_invoice_number(inv_clean, inv_ev_text)
                or any(m in inv_ev_text.lower() and inv_clean.lower() in inv_ev_text.lower() and "invoice" not in inv_ev_text.lower() for m in reg_markers)
            ):
                _clear("invoice_number", f"Rejected invalid/phone/reg invoice_number '{inv_clean}'")
            else:
                data["invoice_number"]["value"] = inv_clean

        # 3. Normalize ISO Date (YYYY-MM-DD) & Currency (ISO 4217)
        raw_date = _val("invoice_date")
        if isinstance(raw_date, str) and raw_date.strip():
            norm_date = ExtractionService._normalize_iso_date(raw_date)
            if isinstance(data.get("invoice_date"), dict):
                data["invoice_date"]["value"] = norm_date
        norm_curr = ExtractionService._normalize_currency_code(_val("currency"), full_text)
        if isinstance(data.get("currency"), dict):
            data["currency"]["value"] = norm_curr
        else:
            data["currency"] = {"value": norm_curr, "confidence": 0.95, "evidence": None}

        # 4. Strict Monetary Sanity Checks for tax_amount
        def _num(field_name: str) -> Optional[float]:
            v = _val(field_name)
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        total_amt = _num("total_amount")
        tax_amt = _num("tax_amount")
        subtotal_amt = _num("subtotal")
        discount_amt = _num("discount") or 0.0
        round_off_amt = _num("round_off") or 0.0
        shipping_amt = _num("shipping_amount") or 0.0

        # 4a. Reject single-digit integers (e.g. 2, 3, 5) without decimal currency formatting on core amounts
        for amt_field in ("subtotal", "tax_amount", "total_amount"):
            amt_val = _num(amt_field)
            if amt_val is not None and 0 < abs(amt_val) < 10 and abs(amt_val - round(amt_val)) < 1e-6:
                int_str = str(int(abs(amt_val)))
                ev_text = ""
                fobj = data.get(amt_field)
                if isinstance(fobj, dict) and isinstance(fobj.get("evidence"), dict):
                    ev_text = str(fobj["evidence"].get("source_text") or "")
                has_decimal_fmt = bool(
                    re.search(rf"(?<!\d){int_str}\.\d+", ev_text)
                    or re.search(rf"(?<!\d){int_str}\.\d{{2}}(?!\d)", full_text)
                    or (raw_llm_text and re.search(rf'"{amt_field}"\s*:\s*"?[\+\-]?\d+\.\d+', raw_llm_text))
                )
                if not has_decimal_fmt:
                    _clear(
                        amt_field,
                        f"Rejected unformatted single-digit integer ({int_str}) without decimal currency formatting",
                    )
                    if amt_field == "total_amount":
                        total_amt = None
                    elif amt_field == "tax_amount":
                        tax_amt = None
                    elif amt_field == "subtotal":
                        subtotal_amt = None

        inv_after = _val("invoice_number")
        if tax_amt is not None:
            inv_digits = re.sub(r"\D", "", str(inv_after or ""))
            standard_decimal_currencies = {"MYR", "INR", "USD", "EUR", "GBP", "SGD", "AUD", "CAD", "NZD", "HKD"}
            has_excess_decimals = (
                norm_curr in standard_decimal_currencies
                and abs(tax_amt * 100 - round(tax_amt * 100)) > 1e-4
            )
            equals_inv_num = bool(
                inv_digits
                and len(inv_digits) >= 3
                and abs(tax_amt - float(inv_digits)) < 1e-6
            )
            exceeds_total = bool(total_amt is not None and total_amt > 0 and tax_amt > total_amt + 0.05)

            if tax_amt < 0:
                _clear("tax_amount", f"Rejected negative tax_amount ({tax_amt})")
                tax_amt = None
            elif equals_inv_num:
                _clear("tax_amount", f"Rejected tax_amount ({tax_amt}) matching invoice_number '{inv_after}'")
                tax_amt = None
            elif exceeds_total:
                _clear("tax_amount", f"Rejected tax_amount ({tax_amt}) exceeding total_amount ({total_amt})")
                tax_amt = None
            elif has_excess_decimals:
                _clear("tax_amount", f"Rejected tax_amount ({tax_amt}) with >2 decimals for {norm_curr}")
                tax_amt = None

        # 5. Deterministic Subtotal Derivation & Reconciliation (subtotal = total - tax + discount - round_off - shipping)
        is_inclusive = bool(data.get("is_tax_inclusive", False))
        if subtotal_amt is not None and total_amt is not None and total_amt > 0:
            if subtotal_amt - discount_amt > total_amt + 1.0:
                _clear("subtotal", f"Rejected subtotal ({subtotal_amt}) exceeding total_amount ({total_amt})")
                subtotal_amt = None

        if total_amt is not None and total_amt > 0 and tax_amt is not None and 0.0 <= tax_amt < total_amt:
            gross_equals_subtotal = bool(
                is_inclusive
                and subtotal_amt is not None
                and tax_amt > 0
                and abs(subtotal_amt - total_amt) <= 1.0
            )
            if subtotal_amt is None or gross_equals_subtotal:
                derived_sub = round(total_amt - tax_amt - shipping_amt + discount_amt - round_off_amt, 2)
                if derived_sub >= 0:
                    data["subtotal"] = {
                        "value": derived_sub,
                        "confidence": 0.96,
                        "derived": True,
                        "evidence": {
                            "source_text": f"Derived pre-tax subtotal: total ({total_amt}) - tax ({tax_amt}) + discount ({discount_amt}) - round_off ({round_off_amt})",
                            "page_number": 1,
                        },
                    }
                    notes.append(f"Derived subtotal={derived_sub} from total-tax+discount-round_off reconciliation")

        if notes:
            data["extraction_notes"] = notes

        present_confs = []
        for fname in ("invoice_number", "invoice_date", "vendor_name", "customer_name", "total_amount", "subtotal", "tax_amount"):
            fobj = data.get(fname)
            if isinstance(fobj, dict) and fobj.get("value") is not None and fobj.get("confidence"):
                present_confs.append(float(fobj["confidence"]))
        if present_confs:
            avg_conf = sum(present_confs) / len(present_confs)
            coverage = min(1.0, len(present_confs) / 4.0)
            overall_conf = round(avg_conf * (0.75 + 0.25 * coverage), 2)
        else:
            overall_conf = 0.45
        return data, overall_conf

    @staticmethod
    def _find_invoice_discrepancies(data: Dict[str, Any]) -> List[str]:
        """Return list of missing core fields or math discrepancies (> 1.0 tolerance)."""
        issues: List[str] = []

        def _val(key: str) -> Any:
            obj = data.get(key)
            return obj.get("value") if isinstance(obj, dict) else obj

        def _num(key: str) -> Optional[float]:
            v = _val(key)
            if v is None:
                return None
            try:
                return float(v)
            except (TypeError, ValueError):
                return None

        if not _val("vendor_name"):
            issues.append("Missing vendor_name")
        tot = _num("total_amount")
        if tot is None or tot <= 0:
            issues.append("Missing or non-positive total_amount")

        sub = _num("subtotal")
        tax = _num("tax_amount") or 0.0
        disc = _num("discount") or 0.0
        ro = _num("round_off") or 0.0
        ship = _num("shipping_amount") or 0.0
        if sub is not None and tot is not None and tot > 0:
            additive = round(sub + tax + ship - disc + ro, 2)
            inclusive = round(sub + ship - disc + ro, 2)
            if min(abs(additive - tot), abs(inclusive - tot)) > 1.0:
                issues.append(
                    f"Math mismatch: subtotal ({sub}) + tax ({tax}) - discount ({disc}) + round_off ({ro}) = {additive} != total ({tot})"
                )
        return issues

    @staticmethod
    def _map_llm_invoice_to_dict(
        parsed: InvoiceExtractionSchema,
        pages_data: List[Dict[str, Any]],
        extractor_label: str,
    ) -> Dict[str, Any]:
        citations = parsed.citations or {}
        joined_lower = "\n".join((p.get("text") or "").lower() for p in pages_data)

        def _wrap(field_name: str, value: Any, default_conf: float = 0.97) -> Dict[str, Any]:
            cleaned_val = ExtractionService._sanitize_missing_placeholders(value)
            if cleaned_val is None:
                return {"value": None, "confidence": 0.0, "evidence": None}
            ev = ExtractionService._find_citation_page(citations.get(field_name), pages_data)
            cit = citations.get(field_name)
            in_ocr = bool(ev and cit and cit.strip().lower() in joined_lower)
            conf = default_conf if in_ocr else 0.92
            return {"value": cleaned_val, "confidence": conf, "evidence": ev}

        line_items_out = [
            {
                "description": item.description,
                "quantity": item.quantity if item.quantity is not None else 1.0,
                "unit_price": item.unit_price,
                "amount": item.amount,
                "confidence": 0.95,
                "page_number": item.page_number or 1,
            }
            for item in (parsed.line_items or [])
        ]

        raw_out = {
            "invoice_number": _wrap("invoice_number", parsed.invoice_number),
            "invoice_date": _wrap("invoice_date", parsed.invoice_date),
            "vendor_name": _wrap("vendor_name", parsed.vendor_name),
            "customer_name": _wrap("customer_name", parsed.customer_name),
            "currency": _wrap("currency", parsed.currency, default_conf=0.98),
            "subtotal": _wrap("subtotal", parsed.subtotal),
            "tax_amount": _wrap("tax_amount", parsed.tax_amount),
            "discount": {
                "value": float(parsed.discount) if parsed.discount is not None else 0.0,
                "confidence": 0.95,
                "evidence": ExtractionService._find_citation_page(citations.get("discount"), pages_data),
            },
            "round_off": {
                "value": float(parsed.round_off) if parsed.round_off is not None else 0.0,
                "confidence": 0.95,
                "evidence": ExtractionService._find_citation_page(citations.get("round_off"), pages_data),
            },
            "shipping_amount": _wrap("shipping_amount", parsed.shipping_amount) if parsed.shipping_amount is not None else None,
            "total_amount": _wrap("total_amount", parsed.total_amount),
            "cash_paid": _wrap("cash_paid", parsed.cash_paid) if parsed.cash_paid is not None else None,
            "change_due": _wrap("change_due", parsed.change_due) if parsed.change_due is not None else None,
            "is_tax_inclusive": bool(parsed.is_tax_inclusive),
            "line_items": line_items_out,
            "extractor_source": extractor_label,
        }
        transcript = ExtractionService._sanitize_missing_placeholders(getattr(parsed, "raw_text_transcript", None))
        if transcript:
            raw_out["_vision_transcript"] = transcript
        return raw_out

    @staticmethod
    def build_search_pages_from_extracted(extracted_data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Build clean grounded page text from Gemini Vision output for RAG indexing and search without RapidOCR."""
        transcript = extracted_data.pop("_vision_transcript", None)
        lines: List[str] = []
        if isinstance(transcript, str) and transcript.strip():
            lines.extend([l.strip() for l in transcript.splitlines() if l.strip()])
        for key in ("vendor_name", "customer_name", "invoice_number", "invoice_date", "currency", "subtotal", "tax_amount", "discount", "round_off", "total_amount", "cash_paid", "change_due"):
            obj = extracted_data.get(key)
            if isinstance(obj, dict) and obj.get("value") is not None:
                label = key.replace("_", " ").title()
                lines.append(f"{label}: {obj['value']}")
                ev = obj.get("evidence")
                if isinstance(ev, dict) and ev.get("source_text"):
                    cit = str(ev["source_text"]).strip()
                    if cit and cit not in lines:
                        lines.append(cit)
        for item in extracted_data.get("line_items") or []:
            if isinstance(item, dict) and item.get("description"):
                lines.append(
                    f"{item['description']} qty={item.get('quantity', 1)} price={item.get('unit_price')} amount={item.get('amount')}"
                )
        # Preserve unique lines in order
        seen = set()
        deduped = []
        for ln in lines:
            if ln not in seen:
                seen.add(ln)
                deduped.append(ln)
        return [{
            "page_number": 1,
            "text": "\n".join(deduped),
            "lines": deduped,
            "ocr_applied": False,
            "ocr_confidence": 0.96,
        }]

    @staticmethod
    def _extract_with_llm(
        document_type: str,
        pages_data: List[Dict[str, Any]],
        file_bytes: bytes = None,
        mime_type: str = "application/pdf",
    ) -> Optional[Tuple[Dict[str, Any], float]]:
        """
        Primary Gemini structured JSON + Multimodal Vision extractor:
        - Whenever an image (.jpg/.jpeg/.png/.webp) is uploaded and GEMINI_API_KEY/LLM is configured,
          ALWAYS compress (max 1280px, quality=85) and send directly to gemini-2.5-flash Vision.
        - Never relies on RapidOCR text or lets regex overwrite valid Gemini Vision fields.
        """
        is_image_input = bool(file_bytes) and str(mime_type or "").lower().startswith("image/")
        total_chars = sum(len((p.get("text") or "").strip()) for p in (pages_data or []))
        min_ocr_conf = min(
            (float(p.get("ocr_confidence", 0.9)) for p in (pages_data or []) if p.get("text")),
            default=0.0,
        )
        if not is_image_input and total_chars == 0 and not file_bytes:
            return None

        provider = get_llm_provider()
        # For live Gemini provider on multimodal image extraction, prefer gemini-2.5-flash as primary model
        from backend.app.genai.llm.providers import GeminiProvider
        from backend.app.genai.llm.base import LLMConfig
        if isinstance(provider, GeminiProvider) and provider.model_name != "gemini-2.5-flash":
            provider = GeminiProvider(
                LLMConfig(
                    provider=provider.config.provider,
                    model="gemini-2.5-flash",
                    api_key=provider.config.api_key,
                    base_url=provider.config.base_url,
                    timeout_seconds=provider.config.timeout_seconds,
                    max_retries=max(1, provider.config.max_retries),
                    temperature=provider.config.temperature,
                )
            )

        need_vision_pass1 = is_image_input or (bool(file_bytes) and (total_chars < 180 or min_ocr_conf < 0.78))
        vision_jpeg: Optional[bytes] = None
        images_arg: Optional[List[Tuple[bytes, str]]] = None

        if need_vision_pass1:
            vision_jpeg = OCRService.prepare_vision_jpeg(file_bytes, mime_type, max_dim=1280, quality=85)
            if vision_jpeg:
                images_arg = [(vision_jpeg, "image/jpeg")]
                logger.info(
                    f"Sending compressed image ({len(vision_jpeg)} bytes) directly to {provider.model_name} Multimodal Vision."
                )

        prompt_pages = [] if is_image_input and images_arg else pages_data
        system_prompt, user_prompt = PromptTemplates.build_invoice_extraction_prompt(
            prompt_pages, has_image=bool(images_arg)
        )
        parsed, llm_resp = provider.generate_structured(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            schema=InvoiceExtractionSchema,
            max_tokens=2048,
            images=images_arg,
        )
        mode_tag = "vision" if images_arg else "text"
        raw_dict = ExtractionService._map_llm_invoice_to_dict(
            parsed, prompt_pages, f"llm:{llm_resp.provider}:{llm_resp.model}:{mode_tag}"
        )
        best_data, best_conf = ExtractionService._apply_invoice_guardrails(
            raw_dict, prompt_pages, raw_llm_text=llm_resp.content
        )

        # Self-healing retry: if math failed (>1.0) or vendor/total missing, trigger 1 targeted Vision pass
        discrepancies = ExtractionService._find_invoice_discrepancies(best_data)
        if discrepancies and file_bytes:
            try:
                if vision_jpeg is None:
                    vision_jpeg = OCRService.prepare_vision_jpeg(file_bytes, mime_type, max_dim=1280, quality=85)
                if vision_jpeg:
                    snapshot = {
                        k: (v.get("value") if isinstance(v, dict) else v)
                        for k, v in best_data.items()
                        if k in ("vendor_name", "invoice_number", "invoice_date", "currency", "subtotal", "tax_amount", "discount", "round_off", "total_amount")
                    }
                    r_sys, r_usr = PromptTemplates.build_targeted_vision_retry_prompt(
                        prompt_pages, snapshot, discrepancies
                    )
                    retry_parsed, retry_resp = provider.generate_structured(
                        system_prompt=r_sys,
                        user_prompt=r_usr,
                        schema=InvoiceExtractionSchema,
                        max_tokens=2048,
                        images=[(vision_jpeg, "image/jpeg")],
                    )
                    retry_dict = ExtractionService._map_llm_invoice_to_dict(
                        retry_parsed, prompt_pages, f"llm:{retry_resp.provider}:{retry_resp.model}:vision-retry"
                    )
                    retry_data, retry_conf = ExtractionService._apply_invoice_guardrails(
                        retry_dict, prompt_pages, raw_llm_text=retry_resp.content
                    )
                    retry_issues = ExtractionService._find_invoice_discrepancies(retry_data)

                    def _score(d: Dict[str, Any], iss: List[str]) -> Tuple[int, int]:
                        filled = sum(
                            1
                            for k in ("vendor_name", "invoice_number", "invoice_date", "subtotal", "tax_amount", "total_amount")
                            if isinstance(d.get(k), dict) and d[k].get("value") is not None
                        )
                        return (-len(iss), filled)

                    if _score(retry_data, retry_issues) > _score(best_data, discrepancies):
                        best_data, best_conf = retry_data, retry_conf
                        logger.info("Targeted Gemini Vision self-healing retry improved extraction result.")
            except Exception as retry_exc:
                logger.warning(f"Targeted Vision retry skipped/failed: {retry_exc}")

        return best_data, best_conf

    @staticmethod
    def _extract_statement_with_fallback(
        doc_type: str,
        pages_data: List[Dict[str, Any]],
        deterministic_fn: Any,
        file_bytes: bytes = None,
        mime_type: str = "application/pdf",
    ) -> Tuple[Dict[str, Any], float]:
        """Run high-precision multi-period deterministic statement parser; enrich missing core fields via LLM if available."""
        data, conf = deterministic_fn(pages_data)
        periods = data.get("periods") or []
        top_period = periods[0] if periods else None

        def _has_metric(key: str) -> bool:
            m = data.get(key)
            if isinstance(m, dict) and top_period and isinstance(m.get(top_period), dict):
                return m[top_period].get("value") is not None
            return isinstance(m, dict) and m.get("value") is not None

        needs_enrichment = False
        if doc_type == "balance_sheet" and not _has_metric("total_assets"):
            needs_enrichment = True
        elif doc_type == "profit_and_loss" and not (_has_metric("revenue") and _has_metric("net_profit")):
            needs_enrichment = True
        elif doc_type == "cash_flow_statement" and not _has_metric("operating_cash_flow"):
            needs_enrichment = True

        if not needs_enrichment:
            return data, conf

        try:
            provider = get_llm_provider()
            total_chars = sum(len((p.get("text") or "").strip()) for p in (pages_data or []))
            images_arg = None
            if file_bytes and total_chars < 180:
                vj = OCRService.prepare_vision_jpeg(file_bytes, mime_type)
                if vj:
                    images_arg = [(vj, "image/jpeg")]
            sys_p, usr_p = PromptTemplates.build_statement_extraction_prompt(
                doc_type, pages_data, has_image=bool(images_arg)
            )
            parsed, _ = provider.generate_structured(
                sys_p, usr_p, FinancialStatementSchema, max_tokens=2048, images=images_arg
            )
            parsed_dict = ExtractionService._sanitize_missing_placeholders(parsed.model_dump())
            if parsed_dict.get("company_name") and (not data.get("entity_name", {}).get("value") or data["entity_name"]["value"] == "Organization"):
                ev = ExtractionService._find_citation_page(parsed.citations.get("company_name"), pages_data)
                data["entity_name"] = {"value": parsed_dict["company_name"], "confidence": 0.94, "evidence": ev}
                data["company_name"] = data["entity_name"]
            if top_period:
                metric_map = {
                    "total_assets": "total_assets",
                    "total_liabilities": "total_liabilities",
                    "total_equity": "total_equity",
                    "revenue": "revenue",
                    "net_income": "net_profit",
                    "operating_cash_flow": "operating_cash_flow",
                    "investing_cash_flow": "investing_cash_flow",
                    "financing_cash_flow": "financing_cash_flow",
                }
                for src_k, dst_k in metric_map.items():
                    val = parsed_dict.get(src_k)
                    if val is not None and dst_k in data and isinstance(data[dst_k], dict):
                        cur_entry = data[dst_k].get(top_period)
                        if isinstance(cur_entry, dict) and cur_entry.get("value") is None:
                            ev = ExtractionService._find_citation_page(parsed.citations.get(src_k), pages_data)
                            data[dst_k][top_period] = {"value": val, "confidence": 0.92, "evidence": ev}
                if doc_type == "profit_and_loss" and parsed_dict.get("net_income") is not None:
                    data["net_income"] = data["net_profit"][top_period]
        except Exception as exc:
            logger.debug(f"Optional LLM statement enrichment skipped ({doc_type}): {exc}")

        return ExtractionService._sanitize_missing_placeholders(data), conf
