import io
import json
import os
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.agents.workflow import FinancialAgentWorkflow
from backend.app.core.config import settings
from backend.app.core.database import Base, ensure_schema_migrations, get_db
from backend.app.genai.document_chunking.chunker import DocumentChunker
from backend.app.genai.embeddings.embedder import EmbeddingService
from backend.app.genai.financial_analysis.calculator import DeterministicFinancialAnalyzer
from backend.app.genai.financial_analysis.comparison import MultiDocumentComparisonService
from backend.app.genai.llm.base import (
    BaseLLMProvider,
    LLMConfig,
    LLMInvalidResponseError,
    LLMNotConfiguredError,
    LLMRateLimitError,
    LLMResponse,
    LLMTimeoutError,
    LLMUnavailableError,
)
from backend.app.genai.llm.factory import get_llm_provider, get_llm_status
from backend.app.genai.llm.providers import GeminiProvider, OpenAICompatibleProvider
from backend.app.genai.rag.pipeline import RAGPipeline
from backend.app.main import app
from backend.app.models.document import DocumentRecord
from backend.app.services.anomaly_service import AnomalyDetectionService
from backend.app.services.document_validation_service import (
    DocumentValidationError,
    DocumentValidationService,
)
from backend.app.services.financial_validation_service import FinancialValidationService
from backend.app.services.ocr_service import OCRService


# ---------------------------------------------------------------------------
# Isolated Test DB Fixture (never pollutes doc_intelligence.db)
# ---------------------------------------------------------------------------
@pytest.fixture()
def test_db(tmp_path):
    db_file = tmp_path / "test_genai.db"
    test_engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False},
    )
    ensure_schema_migrations(test_engine)
    TestingSession = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()
        test_engine.dispose()


@pytest.fixture()
def api_client(test_db):
    def override_get_db():
        try:
            yield test_db
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as client:
        yield client
    app.dependency_overrides.clear()


class MockLLMProvider(BaseLLMProvider):
    """Deterministic in-memory LLM provider for offline automated tests."""

    def __init__(self, content: str = "", fail_with: Exception = None, responses: list = None):
        self._mock_content = content
        self._responses = list(responses) if responses else None
        self._fail_with = fail_with
        self.calls = 0
        self.images_seen = []
        super().__init__(
            LLMConfig(
                provider="mock-cloud",
                model="mock-model-v1",
                api_key="test-key-not-real",
                max_retries=1,
            )
        )

    def _send_request(self, system_prompt: str, user_prompt: str, json_mode: bool = False, max_tokens: int = 1200, images=None) -> LLMResponse:
        self.calls += 1
        self.images_seen.append(images)
        if self._fail_with is not None:
            raise self._fail_with
        out = self._responses.pop(0) if self._responses else self._mock_content
        return LLMResponse(
            content=out,
            provider="mock-cloud",
            model="mock-model-v1",
            usage={"total_tokens": 42},
        )


def _create_sample_invoice_png() -> bytes:
    img = Image.new("RGB", (600, 320), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 20), "ACME CLOUD SERVICES INC", fill=(0, 0, 0))
    draw.text((20, 55), "Invoice Number: INV-9001", fill=(0, 0, 0))
    draw.text((20, 85), "Invoice Date: 2026-01-15", fill=(0, 0, 0))
    draw.text((20, 115), "Bill To: Beta Retail Corp", fill=(0, 0, 0))
    draw.text((20, 155), "Subtotal: $100.00", fill=(0, 0, 0))
    draw.text((20, 185), "Sales Tax: $10.00", fill=(0, 0, 0))
    draw.text((20, 215), "Total Amount: $110.00", fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _seed_sample_doc(
    db,
    name="inv_sample_1.pdf",
    doc_type="invoice",
    owner_id="default",
    total_amount=110.0,
    tax_amount=10.0,
    vendor="Acme Supplies",
    val_status="PASS",
    pages_text=None,
) -> DocumentRecord:
    extracted = {
        "invoice_number": {"value": "INV-100", "confidence": 0.96},
        "invoice_date": {"value": "2026-01-10", "confidence": 0.95},
        "vendor_name": {"value": vendor, "confidence": 0.95},
        "customer_name": {"value": "Global Buyer LLC", "confidence": 0.94},
        "currency": {"value": "USD", "confidence": 0.99},
        "subtotal": {"value": total_amount - tax_amount, "confidence": 0.98},
        "tax_amount": {"value": tax_amount, "confidence": 0.98},
        "discount": {"value": 0.0, "confidence": 0.95},
        "total_amount": {"value": total_amount, "confidence": 0.99},
        "line_items": [{"description": "Cloud Hosting", "quantity": 1, "unit_price": total_amount - tax_amount, "amount": total_amount - tax_amount}],
    }
    checks = [{"name": "invoice_total_check", "status": val_status, "variance": 0.0 if val_status == "PASS" else 25.0}]
    rec = DocumentRecord(
        owner_id=owner_id,
        document_name=name,
        document_type=doc_type,
        file_type="application/pdf",
        file_size=1024,
        page_count=1,
        processing_status="PASS",
        overall_confidence=0.95,
        file_validation={"file_type": "application/pdf", "is_supported": True, "is_readable": True, "page_count": 1, "status": "PASS"},
        extracted_data=extracted,
        validation_results={"checks": checks, "overall_status": val_status, "issues": [] if val_status == "PASS" else ["Total mismatch"]},
        processing_metadata={"ocr_used": False, "processed_at": "2026-01-10T00:00:00Z", "processing_time_ms": 25},
        pages_text=pages_text or [{"page_number": 1, "text": f"Invoice from {vendor}. Total Amount USD {total_amount}. Tax USD {tax_amount}.", "ocr_applied": False}],
    )
    db.add(rec)
    db.commit()
    db.refresh(rec)
    return rec


# ---------------------------------------------------------------------------
# 1. Document Processing & Validation Tests
# ---------------------------------------------------------------------------
def test_document_validation_valid_pdf_and_image():
    pdf_path = Path("dataset/Dataset/Balance Sheet/Consolidated Balance Sheet 2025.pdf")
    if pdf_path.exists():
        res = DocumentValidationService.validate_file(pdf_path.name, pdf_path.read_bytes(), "application/pdf")
        assert res["status"] == "PASS"
        assert res["file_type"] == "application/pdf"

    png_bytes = _create_sample_invoice_png()
    img_res = DocumentValidationService.validate_file("invoice_test.png", png_bytes, "image/png")
    assert img_res["status"] == "PASS"
    assert img_res["file_type"] == "image/png"


def test_document_validation_invalid_and_corrupted():
    with pytest.raises(DocumentValidationError) as exc_invalid:
        DocumentValidationService.validate_file("malware.exe", b"MZ...", "application/octet-stream")
    assert exc_invalid.value.code == "UNSUPPORTED_FILE_TYPE"

    with pytest.raises(DocumentValidationError) as exc_corrupt:
        DocumentValidationService.validate_file("broken.pdf", b"%PDF-corrupted-bytes", "application/pdf")
    assert exc_corrupt.value.code == "CORRUPTED_FILE"


def test_ocr_output_on_image():
    png_bytes = _create_sample_invoice_png()
    pages = OCRService.extract_text_with_pages(png_bytes, "image/png", "invoice_test.png")
    assert len(pages) == 1
    assert pages[0]["ocr_applied"] is True
    assert "ACME" in pages[0]["text"].upper() or len(pages[0]["lines"]) > 0


# ---------------------------------------------------------------------------
# 2. Deterministic Financial Engine & Multi-Doc Comparison Tests
# ---------------------------------------------------------------------------
def test_financial_engine_all_statement_types():
    validator = FinancialValidationService(tolerance=0.05)

    # Invoice FAIL detection
    inv_res = validator.validate("invoice", {"subtotal": 100.0, "tax_amount": 10.0, "discount": 0.0, "total_amount": 150.0})
    assert inv_res["overall_status"] == "FAIL"

    # P&L PASS
    pnl_res = validator.validate("profit_and_loss", {
        "periods": ["FY2025"],
        "revenue": {"FY2025": {"value": 1000.0}},
        "other_income": {"FY2025": {"value": 50.0}},
        "total_income": {"FY2025": {"value": 1050.0}},
        "cost_of_sales": {"FY2025": {"value": 600.0}},
        "operating_expenses": {"FY2025": {"value": 100.0}},
        "total_expenditure": {"FY2025": {"value": 700.0}},
        "profit_before_tax": {"FY2025": {"value": 350.0}},
    })
    assert pnl_res["overall_status"] == "PASS"

    # Cash Flow PASS
    cf_res = validator.validate("cash_flow_statement", {
        "periods": ["FY2025"],
        "operating_cash_flow": {"FY2025": {"value": 500.0}},
        "investing_cash_flow": {"FY2025": {"value": -200.0}},
        "financing_cash_flow": {"FY2025": {"value": -50.0}},
        "net_change_in_cash": {"FY2025": {"value": 250.0}},
        "opening_cash": {"FY2025": {"value": 100.0}},
        "closing_cash": {"FY2025": {"value": 350.0}},
    })
    assert cf_res["overall_status"] == "PASS"

    # Deterministic Analyzer Ratios
    analyzer = DeterministicFinancialAnalyzer()
    bs_analysis = analyzer.analyze("balance_sheet", {
        "periods": ["FY2025"],
        "total_assets": {"FY2025": {"value": 1000.0}},
        "total_liabilities": {"FY2025": {"value": 400.0}},
        "total_equity": {"FY2025": {"value": 600.0}},
    })
    ratio_names = {r["name"] for r in bs_analysis["ratios"]}
    assert "debt_to_equity_ratio_FY2025" in ratio_names
    assert "equity_to_assets_percent_FY2025" in ratio_names


def test_deterministic_multi_document_comparison(test_db):
    d1 = _seed_sample_doc(test_db, name="inv_a.pdf", total_amount=110.0, tax_amount=10.0)
    d2 = _seed_sample_doc(test_db, name="inv_b.pdf", total_amount=220.0, tax_amount=20.0)

    service = MultiDocumentComparisonService()
    res = service.compare_documents(test_db, [d1.id, d2.id], owner_id="default", include_llm_explanation=False)
    rows = {r["metric"]: r for r in res["deterministic_comparison"]["metric_comparisons"]}
    assert rows["total_amount"]["absolute_difference"] == 110.0
    assert rows["total_amount"]["percent_change"] == 100.0


# ---------------------------------------------------------------------------
# 3. GenAI LLM Configuration, Parsing, Timeout & Fallback Tests
# ---------------------------------------------------------------------------
def test_llm_missing_api_key_handling(monkeypatch):
    monkeypatch.setattr(settings, "LLM_PROVIDER", "auto")
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "")
    monkeypatch.setattr(settings, "GROQ_API_KEY", "")
    monkeypatch.setattr(settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(settings, "OPENROUTER_API_KEY", "")

    status = get_llm_status()
    assert status["configured"] is False
    assert "GEMINI_API_KEY" in status["setup_message"]

    with pytest.raises(LLMNotConfiguredError):
        get_llm_provider()


def test_llm_response_parsing_and_invalid_output():
    # Markdown-fenced valid JSON
    fenced = '```json\n{"executive_summary": "Valid summary.", "key_fields": {"total": 100}, "observations": [], "missing_fields": [], "validation_note": "PASS", "citations": ["doc.pdf p.1"]}\n```'
    provider = MockLLMProvider(fenced)
    from backend.app.genai.summarization.summarizer import DocumentSummarySchema
    parsed, _ = provider.generate_structured("sys", "usr", DocumentSummarySchema)
    assert parsed.executive_summary == "Valid summary."

    # Invalid non-JSON output
    bad_provider = MockLLMProvider("Sorry, I cannot return JSON right now.")
    with pytest.raises(LLMInvalidResponseError):
        bad_provider.generate_structured("sys", "usr", DocumentSummarySchema)


def test_llm_timeout_and_retry_failure():
    # Timeout triggers bounded retries (1 initial + 1 retry = 2 calls)
    timeout_provider = MockLLMProvider("", fail_with=LLMTimeoutError("Timed out"))
    with pytest.raises(LLMTimeoutError):
        timeout_provider.generate("sys", "usr")
    assert timeout_provider.calls == 2

    # Rate limit triggers retry then raises
    rl_provider = MockLLMProvider("", fail_with=LLMRateLimitError("429"))
    with pytest.raises(LLMRateLimitError):
        rl_provider.generate("sys", "usr")
    assert rl_provider.calls == 2

    # Real GeminiProvider timeout via mocked httpx.Client.post
    gem = GeminiProvider(LLMConfig(provider="gemini", model="gemini-3.5-flash-lite", api_key="dummy", max_retries=0))
    with patch("httpx.Client.post", side_effect=httpx.TimeoutException("read timeout")):
        with pytest.raises(LLMTimeoutError):
            gem.generate("sys", "usr")


# ---------------------------------------------------------------------------
# 4. RAG Chunking, Embeddings, Retrieval & Scoping Tests
# ---------------------------------------------------------------------------
def test_rag_chunking_embeddings_retrieval_and_no_match(test_db):
    chunker = DocumentChunker(chunk_size=200, chunk_overlap=40)
    pages = [{"page_number": 1, "text": "Revenue for FY2025 was 450,000 USD. Operating expenses totaled 210,000 USD. " * 4}]
    chunks = chunker.chunk_document("doc-1", "pnl_2025.pdf", "profit_and_loss", pages, owner_id="userA")
    assert len(chunks) >= 2
    assert all(c.page_number == 1 and c.owner_id == "userA" for c in chunks)

    embedder = EmbeddingService()
    vecs = embedder.embed_texts(["Total revenue is 450000 USD", "Operating expenses"])
    assert len(vecs) == 2
    assert len(vecs[0]) == 384

    doc = _seed_sample_doc(
        test_db,
        name="hdfc_bs_test.pdf",
        doc_type="balance_sheet",
        owner_id="userA",
        pages_text=[{"page_number": 1, "text": "HDFC Bank Limited Consolidated Balance Sheet. Total Assets as at March 31, 2025: 4,392,417.42 crore INR.", "ocr_applied": True}],
    )
    rag = RAGPipeline()
    indexed = rag.index_document(test_db, doc, doc.pages_text)
    assert indexed >= 1

    # Relevant search for owner userA succeeds with source reference
    hits = rag.retrieve(test_db, "What are the total assets for HDFC Bank?", owner_id="userA", min_score=0.1)
    assert len(hits) >= 1
    assert hits[0].document_name == "hdfc_bs_test.pdf"
    assert hits[0].page_number == 1

    # Different owner cannot access userA's chunks
    other_hits = rag.retrieve(test_db, "HDFC Bank total assets", owner_id="userB", min_score=0.1)
    assert other_hits == []

    # High relevance threshold -> no relevant document found
    ans = rag.answer_question(test_db, "Unrelated quantum astrophysics question", owner_id="userA", min_score=0.99)
    assert ans["answered_from_context"] is False
    assert ans["sources"] == []


# ---------------------------------------------------------------------------
# 5. ML Anomaly Detection & LangGraph Agentic AI Tests
# ---------------------------------------------------------------------------
def test_ml_isolation_forest_insufficient_and_sufficient(test_db):
    ml = AnomalyDetectionService()
    # Insufficient data (< 5 docs)
    _seed_sample_doc(test_db, name="only_one.pdf", total_amount=100.0)
    res_low = ml.analyze_corpus(test_db, owner_id="default")
    assert res_low["status"] == "insufficient_data"
    assert "NOT proof of fraud" in res_low["disclaimer"]

    # Add 5 more normal docs + 1 extreme outlier
    for i in range(5):
        _seed_sample_doc(test_db, name=f"norm_{i}.pdf", total_amount=100.0 + i * 5, tax_amount=10.0)
    outlier = _seed_sample_doc(test_db, name="huge_outlier.pdf", total_amount=950000.0, tax_amount=10.0, val_status="FAIL")

    res_ok = ml.analyze_corpus(test_db, owner_id="default", target_document_id=outlier.id)
    assert res_ok["status"] == "analyzed"
    assert res_ok["sample_count"] == 7
    assert res_ok["target_result"] is not None
    assert "anomaly_score" in res_ok["target_result"]
    assert res_ok["target_result"]["is_anomaly"] is True


def test_langgraph_agent_workflow_execution_and_hitl(test_db):
    bad_doc = _seed_sample_doc(test_db, name="failing_inv.pdf", total_amount=500.0, tax_amount=10.0, val_status="FAIL")
    # Introduce a real arithmetic mismatch so ValidationAgent triggers FAIL & HITL review
    bad_extracted = dict(bad_doc.extracted_data)
    bad_extracted["subtotal"] = {"value": 400.0, "confidence": 0.98}
    bad_doc.extracted_data = bad_extracted
    test_db.commit()
    mock_agent_json = json.dumps({
        "analysis_summary": "Validation failed on failing_inv.pdf due to invoice total variance.",
        "findings": ["invoice_total_check failed"],
        "recommendations": ["Verify tax and line items manually"],
        "citations": ["failing_inv.pdf p.1"],
    })
    mock_provider = MockLLMProvider(mock_agent_json)

    with patch("backend.app.agents.workflow.get_llm_provider", return_value=mock_provider):
        wf = FinancialAgentWorkflow(test_db)
        run = wf.run(
            request_text="Audit failing_inv.pdf for discrepancies",
            document_ids=[bad_doc.id],
            owner_id="default",
        )

    assert run["status"] == "NEEDS_REVIEW"
    assert run["human_review_required"] is True
    assert run["human_review_status"] == "PENDING"
    assert any(l.get("agent") == "SupervisorAgent" for l in run["logs"])
    assert any(l.get("tool") == "validate_financials" and l.get("status") == "SUCCESS" for l in run["logs"])
    assert "failing_inv.pdf" in run["report"]["financial_analysis"]["analysis_summary"]

    # Human-in-the-Loop approval
    reviewed = FinancialAgentWorkflow.submit_human_review(
        test_db, run["run_id"], owner_id="default", decision="APPROVED", notes="Verified discrepancy"
    )
    assert reviewed["status"] == "COMPLETED"
    assert reviewed["human_review_status"] == "APPROVED"


def test_langgraph_error_handling_no_docs(test_db):
    wf = FinancialAgentWorkflow(test_db)
    run = wf.run(request_text="Analyze missing docs", document_ids=["nonexistent-id"], owner_id="default")
    assert run["status"] == "FAILED"
    assert run["human_review_required"] is True


# ---------------------------------------------------------------------------
# 6. End-to-End FastAPI Endpoint Tests (Mocked LLM)
# ---------------------------------------------------------------------------
def test_api_endpoints_end_to_end(api_client, test_db):
    # Health & GenAI status
    assert api_client.get("/health").status_code == 200
    status_res = api_client.get("/api/v1/genai/status")
    assert status_res.status_code == 200
    assert "configured" in status_res.json()

    # Upload real generated invoice image (non-blocking 202 + job status polling, offline fallback mock)
    png_bytes = _create_sample_invoice_png()
    with patch("backend.app.services.extraction_service.get_llm_provider", side_effect=LLMNotConfiguredError()):
        up_res = api_client.post(
            "/api/v1/documents/process",
            files={"file": ("e2e_invoice.png", png_bytes, "image/png")},
            data={"document_type": "invoice"},
        )
        assert up_res.status_code == 202
        job_payload = up_res.json()
        job_id = job_payload["job_id"]
        doc_id = job_payload["document_id"]

        import time as _time
        final_job = None
        for _ in range(120):
            poll_res = api_client.get(f"/api/v1/documents/jobs/{job_id}")
            assert poll_res.status_code == 200
            final_job = poll_res.json()
            if final_job["status"] in ("completed", "failed"):
                break
            _time.sleep(0.25)

    assert final_job is not None and final_job["status"] == "completed", f"Job did not complete: {final_job}"
    assert final_job["progress_percent"] == 100
    assert final_job["result"]["processing_metadata"]["rag_chunks_indexed"] >= 1

    # Retrieve document
    get_res = api_client.get("/api/v1/documents/e2e_invoice.png")
    assert get_res.status_code == 200
    assert get_res.json()["processing_status"] == "PASS"

    # Summary endpoint with mocked LLM
    summary_mock = MockLLMProvider(json.dumps({
        "executive_summary": "Invoice INV-9001 from ACME CLOUD SERVICES INC for $110.00.",
        "key_fields": {"vendor": "ACME CLOUD SERVICES INC", "total_amount": 110.0},
        "observations": ["Tax is 10.00"],
        "missing_fields": [],
        "validation_note": "PASS",
        "citations": ["e2e_invoice.png p.1"],
    }))
    with patch("backend.app.genai.summarization.summarizer.get_llm_provider", return_value=summary_mock):
        sum_res = api_client.post(f"/api/v1/documents/{doc_id}/summarize", json={"force_refresh": True})
    assert sum_res.status_code == 200
    assert "INV-9001" in sum_res.json()["executive_summary"]

    # Q&A endpoint with mocked LLM
    qa_mock = MockLLMProvider(json.dumps({
        "answer": "The invoice total is $110.00 [e2e_invoice.png, p.1].",
        "answered_from_context": True,
        "missing_information": [],
        "cited_sources": [{"document_name": "e2e_invoice.png", "page_number": 1, "excerpt": "Total Amount: $110.00"}],
    }))
    with patch("backend.app.genai.rag.pipeline.get_llm_provider", return_value=qa_mock):
        qa_res = api_client.post("/api/v1/qa/ask", json={"question": "What is the total amount?", "document_ids": [doc_id]})
    assert qa_res.status_code == 200
    qa_data = qa_res.json()
    assert "$110.00" in qa_data["answer"]
    assert len(qa_data["sources"]) >= 1
    assert qa_data["sources"][0]["document_name"] == "e2e_invoice.png"

    # Compare endpoint
    d2 = _seed_sample_doc(test_db, name="e2e_inv_2.pdf", total_amount=220.0, tax_amount=20.0)
    cmp_res = api_client.post("/api/v1/documents/compare", json={"document_ids": [doc_id, d2.id], "include_llm_explanation": False})
    assert cmp_res.status_code == 200
    assert "metric_comparisons" in cmp_res.json()["deterministic_comparison"]

    # Agent endpoint
    agent_mock = MockLLMProvider(json.dumps({
        "analysis_summary": "Audit complete.",
        "findings": ["Checked invoice"],
        "recommendations": ["No issues"],
        "citations": ["e2e_invoice.png p.1"],
    }))
    with patch("backend.app.agents.workflow.get_llm_provider", return_value=agent_mock):
        ag_res = api_client.post("/api/v1/agents/analyze", json={"request_text": "Audit this invoice", "document_ids": [doc_id]})
    assert ag_res.status_code == 200
    assert ag_res.json()["status"] in ("COMPLETED", "NEEDS_REVIEW")

    # Cleanup test upload artifact
    uploaded_test_file = Path("storage/uploads/e2e_invoice.png")
    if uploaded_test_file.exists():
        uploaded_test_file.unlink()


def test_real_invoice_image_background_job(api_client):
    sample_jpg = Path("dataset/Dataset/Invoices/X51005806685.jpg")
    if not sample_jpg.exists():
        pytest.skip("Sample dataset image X51005806685.jpg not found locally")

    with patch("backend.app.services.extraction_service.get_llm_provider", side_effect=LLMNotConfiguredError()):
        with sample_jpg.open("rb") as f:
            up_res = api_client.post(
                "/api/v1/documents/process",
                files={"file": ("X51005806685.jpg", f.read(), "image/jpeg")},
                data={"document_type": "invoice"},
            )
        assert up_res.status_code == 202
        job_id = up_res.json()["job_id"]

        import time as _time
        final_job = None
        for _ in range(180):
            poll_res = api_client.get(f"/api/v1/documents/jobs/{job_id}")
            assert poll_res.status_code == 200
            final_job = poll_res.json()
            if final_job["status"] in ("completed", "failed"):
                break
            _time.sleep(0.25)

    assert final_job is not None and final_job["status"] == "completed", f"Real invoice job failed: {final_job}"
    res_doc = final_job["result"]
    assert res_doc["processing_status"] == "PASS"
    assert res_doc["processing_metadata"]["ocr_used"] is True
    assert res_doc["processing_metadata"]["rag_chunks_indexed"] >= 1
    assert res_doc["extracted_data"].get("total_amount") is not None

    uploaded = Path("storage/uploads/X51005806685.jpg")
    if uploaded.exists():
        uploaded.unlink()


def test_receipt_heuristic_excludes_thank_you_phone_and_picks_rightmost_tax_column():
    from backend.app.services.extraction_service import ExtractionService
    from backend.app.services.financial_validation_service import FinancialValidationService

    ocr_lines = [
        "Thank You, Please come again.",
        "Goods Sold Are Not Returnable.",
        "For feedback or complaint, please call:",
        "011-3194 0284",
        "Segi Cash & Carry Sdn.Bhd",
        "(317041W)",
        "GST Reg. No. : 001951645696",
        "Invoice No",
        ": 47735",
        "Date",
        ":04 Jan 201701:15pm",
        "Total Incl. GST:RM",
        "20.05",
        "Cash:RM",
        "50.00",
        "Change:RM",
        "29.95",
        "GST Summary",
        "GST Code",
        "Anount(RM) Tax(RM)",
        "16.42",
        "S @6.0%",
        "0.99V",
        "2.64",
        "Z @0.0%",
        "0.00",
    ]
    pages_data = [{"page_number": 1, "text": "\n".join(ocr_lines), "lines": ocr_lines, "ocr_applied": True}]
    with patch("backend.app.services.extraction_service.get_llm_provider", side_effect=LLMNotConfiguredError()):
        extracted, _ = ExtractionService.extract_document_data("invoice", pages_data)

    assert extracted["vendor_name"]["value"] == "Segi Cash & Carry Sdn.Bhd"
    assert extracted["invoice_number"]["value"] == "47735"
    assert extracted["invoice_date"]["value"] == "2017-01-04"
    assert extracted["currency"]["value"] == "MYR"
    assert extracted["tax_amount"]["value"] == 0.99
    assert extracted["total_amount"]["value"] == 20.05
    assert extracted["subtotal"]["value"] == 19.06
    assert extracted["subtotal"].get("derived") is True
    assert extracted["cash_paid"]["value"] == 50.0
    assert extracted["change_due"]["value"] == 29.95

    val = FinancialValidationService().validate("invoice", extracted)
    assert val["overall_status"] == "PASS"

    # Also verify inline row layout picks rightmost Tax(RM) column (0.99 instead of 16.42)
    inline_lines = [
        "Thank You. Please come again",
        "Tel: 03-4131 8972",
        "ABC Trading Sdn Bhd",
        "INV-No. : INV-2026-099",
        "Date : 15/03/2026",
        "TOTAL : 17.41",
        "GST Summary",
        "Amount(RM) Tax(RM)",
        "SR 6% 16.42 0.99",
    ]
    inline_pages = [{"page_number": 1, "text": "\n".join(inline_lines), "lines": inline_lines, "ocr_applied": True}]
    with patch("backend.app.services.extraction_service.get_llm_provider", side_effect=LLMNotConfiguredError()):
        inline_ext, _ = ExtractionService.extract_document_data("invoice", inline_pages)

    assert inline_ext["vendor_name"]["value"] == "ABC Trading Sdn Bhd"
    assert inline_ext["invoice_number"]["value"] == "INV-2026-099"
    assert inline_ext["invoice_date"]["value"] == "2026-03-15"
    assert inline_ext["tax_amount"]["value"] == 0.99
    assert inline_ext["subtotal"]["value"] == 16.42
    assert inline_ext["subtotal"].get("derived") is True


def test_gemini_primary_structured_extraction_and_guardrails():
    from backend.app.services.extraction_service import ExtractionService
    from backend.app.services.financial_validation_service import FinancialValidationService

    pages_data = [{
        "page_number": 1,
        "text": (
            "AMANO MALAYSIA SDN BHD\nGST Reg No: 001234567890\n"
            "Tax Invoice\nInvoice No: AM-2025-881\nDate: 30/04/2017\n"
            "Total Incl. GST: RM 17.00\nGST 6%: RM 0.96\nThank You"
        ),
        "lines": [
            "AMANO MALAYSIA SDN BHD", "GST Reg No: 001234567890",
            "Tax Invoice", "Invoice No: AM-2025-881", "Date: 30/04/2017",
            "Total Incl. GST: RM 17.00", "GST 6%: RM 0.96", "Thank You",
        ],
        "ocr_applied": True,
    }]

    llm_mock = MockLLMProvider(json.dumps({
        "vendor_name": "AMANO MALAYSIA SDN BHD",
        "invoice_number": "AM-2025-881",
        "invoice_date": "30/04/2017",
        "customer_name": None,
        "currency": "RM",
        "subtotal": None,
        "tax_amount": 0.96,
        "discount": 0.0,
        "total_amount": 17.00,
        "is_tax_inclusive": True,
        "line_items": [{"description": "Parking Fee", "quantity": 1, "unit_price": 16.04, "amount": 16.04, "page_number": 1}],
        "citations": {
            "vendor_name": "AMANO MALAYSIA SDN BHD",
            "invoice_number": "Invoice No: AM-2025-881",
            "invoice_date": "Date: 30/04/2017",
            "tax_amount": "GST 6%: RM 0.96",
            "total_amount": "Total Incl. GST: RM 17.00",
        },
    }))

    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=llm_mock):
        ext, conf = ExtractionService.extract_document_data("invoice", pages_data)

    assert llm_mock.calls == 1
    assert ext["extractor_source"].startswith("llm:")
    assert ext["vendor_name"]["value"] == "AMANO MALAYSIA SDN BHD"
    assert ext["invoice_number"]["value"] == "AM-2025-881"
    assert ext["invoice_date"]["value"] == "2017-04-30"
    assert ext["currency"]["value"] == "MYR"
    assert ext["tax_amount"]["value"] == 0.96
    assert ext["total_amount"]["value"] == 17.00
    assert ext["subtotal"]["value"] == 16.04
    assert ext["subtotal"].get("derived") is True
    assert ext["vendor_name"]["evidence"]["source_text"] == "AMANO MALAYSIA SDN BHD"
    assert conf >= 0.85

    val = FinancialValidationService().validate("invoice", ext)
    assert val["overall_status"] == "PASS"

    # Verify sanity guardrails reject bad tax_amount (equals invoice_number / exceeds total / >2 decimals)
    bad_llm = MockLLMProvider(json.dumps({
        "vendor_name": "Thank You",
        "invoice_number": "389772",
        "invoice_date": "2026-02-01",
        "currency": "INR",
        "subtotal": 200.0,
        "tax_amount": 389772.0,
        "discount": 0.0,
        "total_amount": 100.0,
        "is_tax_inclusive": False,
        "line_items": [],
        "citations": {},
    }))
    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=bad_llm):
        bad_ext, _ = ExtractionService.extract_document_data("invoice", pages_data)

    assert bad_ext["vendor_name"]["value"] is None
    assert bad_ext["tax_amount"]["value"] is None
    assert bad_ext["subtotal"]["value"] is None

    # Verify >2 decimals tax rejected for MYR
    dec_llm = MockLLMProvider(json.dumps({
        "vendor_name": "Valid Store Sdn Bhd",
        "invoice_number": "INV-555",
        "invoice_date": "2026-02-01",
        "currency": "USD",
        "tax_amount": 1.234,
        "total_amount": 50.0,
        "is_tax_inclusive": False,
        "line_items": [],
        "citations": {},
    }))
    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=dec_llm):
        dec_ext, _ = ExtractionService.extract_document_data("invoice", pages_data)
    assert dec_ext["tax_amount"]["value"] is None


def test_universal_3_tier_router_vision_retry_and_auto_detection():
    from backend.app.services.extraction_service import ExtractionService
    from backend.app.services.financial_validation_service import FinancialValidationService

    # 1. WEBP upload validation + compressed JPEG preparation (< 350 KB)
    img = Image.new("RGB", (1600, 1100), "white")
    ImageDraw.Draw(img).text((20, 20), "Shankar Enterprises\nTax Invoice SCI/25-26/3331", fill="black")
    webp_buf = io.BytesIO()
    img.save(webp_buf, format="WEBP")
    webp_bytes = webp_buf.getvalue()
    val_webp = DocumentValidationService.validate_file("gst_bill.webp", webp_bytes, "image/webp")
    assert val_webp["file_type"] == "image/webp"
    assert val_webp["status"] == "PASS"

    jpeg_compressed = OCRService.prepare_vision_jpeg(webp_bytes, "image/webp")
    assert jpeg_compressed is not None and len(jpeg_compressed) < 350 * 1024

    # 2. Universal Auto-Detection overrides default 'invoice' on clear statement inputs
    bs_pages = [{"page_number": 1, "text": "HDFC Bank Limited\nConsolidated Balance Sheet\nCapital and Liabilities\nTotal Assets\n4,392,417.42", "lines": []}]
    assert ExtractionService.detect_document_type(bs_pages, "invoice") == "balance_sheet"
    cf_pages = [{"page_number": 1, "text": "Consolidated Cash Flow Statement\nOperating Activities 500\nInvesting Activities -100", "lines": []}]
    assert ExtractionService.detect_document_type(cf_pages, "auto") == "cash_flow_statement"

    # 3. Smart Vision Trigger + Self-Healing targeted Vision Retry + placeholder null sanitization
    # Pass 1 receives high-char text without image, returns math discrepancy; Pass 2 retries with compressed JPEG!
    indian_gst_text = (
        "SHANKAR ENTERPRISES\nGSTIN: 29ABCDE1234F1Z5\nTax Invoice\n"
        "Invoice No: SCI/25-26/3331\nDate: 12-03-2026\n"
        "Taxable Value: 1000.00\nCGST 9%: 90.00\nSGST 9%: 90.00\nRound Off: -0.40\nGrand Total: 1179.60\n"
        + ("Item line detail padding\n" * 6)
    )
    pages_data = [{
        "page_number": 1,
        "text": indian_gst_text,
        "lines": indian_gst_text.splitlines(),
        "ocr_applied": True,
        "ocr_confidence": 0.91,
    }]
    pass1_bad = json.dumps({
        "vendor_name": "Shankar Enterprises",
        "invoice_number": "SCI/25-26/3331",
        "invoice_date": "12-03-2026",
        "customer_name": "MISSING",
        "currency": "USD",
        "subtotal": 1000.0,
        "tax_amount": 90.0,   # missed SGST -> 1090 != 1179.60 triggers Vision retry!
        "discount": 0.0,
        "round_off": -0.40,
        "total_amount": 1179.60,
        "is_tax_inclusive": False,
        "line_items": [],
        "citations": {"vendor_name": "SHANKAR ENTERPRISES"},
    })
    pass2_healed = json.dumps({
        "vendor_name": "Shankar Enterprises",
        "invoice_number": "SCI/25-26/3331",
        "invoice_date": "12-03-2026",
        "customer_name": "N/A",
        "currency": "INR",
        "subtotal": 1000.0,
        "tax_amount": 180.0,  # CGST 90 + SGST 90
        "discount": 0.0,
        "round_off": -0.40,
        "total_amount": 1179.60,
        "is_tax_inclusive": False,
        "line_items": [],
        "citations": {"vendor_name": "SHANKAR ENTERPRISES", "invoice_number": "Invoice No: SCI/25-26/3331"},
    })
    pdf_buf = io.BytesIO()
    img.save(pdf_buf, format="PDF")
    pdf_bytes = pdf_buf.getvalue()
    mock_retry_llm = MockLLMProvider(responses=[pass1_bad, pass2_healed])
    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=mock_retry_llm):
        ext, _ = ExtractionService.extract_document_data("auto", pages_data, file_bytes=pdf_bytes, mime_type="application/pdf")

    assert mock_retry_llm.calls == 2
    assert mock_retry_llm.images_seen[0] is None
    assert mock_retry_llm.images_seen[1] is not None
    assert ext["currency"]["value"] == "INR"
    assert ext["invoice_number"]["value"] == "SCI/25-26/3331"
    assert ext["customer_name"]["value"] is None  # 'MISSING' / 'N/A' sanitized to actual null
    assert ext["tax_amount"]["value"] == 180.0
    assert ext["round_off"]["value"] == -0.40
    assert FinancialValidationService().validate("invoice", ext)["overall_status"] == "PASS"

    # 4. Sparse/skewed OCR (< 180 chars or conf < 0.78) triggers Tier-2 Vision on Pass 1 directly
    sparse_pages = [{"page_number": 1, "text": "Blur scan...", "lines": ["Blur scan..."], "ocr_applied": True, "ocr_confidence": 0.62}]
    mock_vision_first = MockLLMProvider(responses=[pass2_healed])
    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=mock_vision_first):
        ext2, _ = ExtractionService.extract_document_data("invoice", sparse_pages, file_bytes=webp_bytes, mime_type="image/webp")
    assert mock_vision_first.calls == 1
    assert mock_vision_first.images_seen[0] is not None
    assert ext2["currency"]["value"] == "INR"


def test_image_direct_vision_and_single_digit_decimal_guardrail():
    from backend.app.services.extraction_service import ExtractionService
    from backend.app.services.financial_validation_service import FinancialValidationService

    # 1. Image upload ALWAYS sends compressed image directly to Vision without relying on RapidOCR text
    img = Image.new("RGB", (600, 400), "white")
    ImageDraw.Draw(img).text((20, 20), "AMANO MALAYSIA SDN BHD\nTotal RM 3.00", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    jpg_bytes = buf.getvalue()

    noisy_ocr = [{"page_number": 1, "text": "GARBAGE OCR QTY 2 TABLE 5", "lines": ["GARBAGE OCR QTY 2 TABLE 5"], "ocr_applied": True, "ocr_confidence": 0.99}]
    amano_vision_json = json.dumps({
        "vendor_name": "AMANO MALAYSIA SDN BHD",
        "invoice_number": "0002300417000148",
        "invoice_date": "2017-04-30",
        "currency": "MYR",
        "subtotal": 2.83,
        "tax_amount": 0.17,
        "round_off": 0.0,
        "total_amount": 3.00,
        "citations": {"total_amount": "Total RM 3.00", "vendor_name": "AMANO MALAYSIA SDN BHD"},
    })
    mock_vis = MockLLMProvider(content=amano_vision_json)
    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=mock_vis):
        ext, _ = ExtractionService.extract_document_data("invoice", noisy_ocr, file_bytes=jpg_bytes, mime_type="image/jpeg")

    assert mock_vis.calls == 1
    assert mock_vis.images_seen[0] is not None
    assert ext["vendor_name"]["value"] == "AMANO MALAYSIA SDN BHD"
    assert ext["invoice_number"]["value"] == "0002300417000148"
    assert ext["currency"]["value"] == "MYR"
    assert ext["subtotal"]["value"] == 2.83
    assert ext["tax_amount"]["value"] == 0.17
    assert ext["total_amount"]["value"] == 3.0
    assert FinancialValidationService().validate("invoice", ext)["overall_status"] == "PASS"

    # 2. Single-digit integers (2, 3, 5) without decimal currency formatting are rejected
    unformatted_int_json = json.dumps({
        "vendor_name": "Sample Store",
        "invoice_number": "INV-101",
        "currency": "USD",
        "subtotal": 5,
        "tax_amount": 2,
        "total_amount": 3,
        "citations": {"subtotal": "Qty 5", "tax_amount": "Rate 2", "total_amount": "Item 3"},
    })
    mock_bad_ints = MockLLMProvider(content=unformatted_int_json)
    with patch("backend.app.services.extraction_service.get_llm_provider", return_value=mock_bad_ints):
        bad_ext, _ = ExtractionService.extract_document_data("invoice", [], file_bytes=jpg_bytes, mime_type="image/jpeg")

    assert bad_ext["subtotal"]["value"] is None
    assert bad_ext["tax_amount"]["value"] is None
    assert bad_ext["total_amount"]["value"] is None

    # 3. Also verify regex offline fallback rejects unformatted single-digit integers (2, 3, 5)
    regex_lines = ["ACME STORE", "Subtotal: 5", "Tax: 2", "Total: 3"]
    with patch("backend.app.services.extraction_service.get_llm_provider", side_effect=LLMNotConfiguredError()):
        reg_ext, _ = ExtractionService.extract_document_data("invoice", [{"page_number": 1, "text": "\n".join(regex_lines), "lines": regex_lines}])
    assert reg_ext["subtotal"]["value"] is None
    assert reg_ext["tax_amount"]["value"] is None
    assert reg_ext["total_amount"]["value"] is None
