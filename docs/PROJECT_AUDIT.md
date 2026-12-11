# DocIntel GenAI 2.0 — Repository Audit (`PROJECT_AUDIT.md`)

## 1. Initial Baseline State (Pre-Upgrade)

During the initial audit of `doc-intel-platform`, the following components were inspected:

- **Backend (`backend/app/`)**:
  - FastAPI application (`main.py`, `api/routes/documents.py`) with `POST /api/v1/documents/process`, `GET /api/v1/documents`, `GET /api/v1/documents/{document_name}`, `GET /health`, and HTML routes (`/`, `/view/{document_name}`, `/raw-file/{document_name}`).
  - OCR pipeline (`services/ocr_service.py`) using `pypdf` native text extraction with automatic fallback to `pypdfium2` + `rapidocr_onnxruntime` (ONNX Runtime).
  - Extraction pipeline (`services/extraction_service.py`) relying on deterministic regex and layout heuristics. Notably, `_extract_with_llm` was an empty placeholder returning `None`.
  - Financial validation (`services/financial_validation_service.py`) implementing deterministic checks for Invoices, Balance Sheets, Profit & Loss, and Cash Flow statements.
  - Persistence (`models/document.py`, `core/database.py`) using SQLAlchemy + SQLite (`doc_intelligence.db`) with 17 pre-existing document rows.
- **Frontend (`frontend/`)**:
  - Dark-mode Jinja2 dashboard (`dashboard.html`) and split-screen document inspector (`document_result.html`) with source preview, extracted fields, math checks, and raw JSON.
  - No GenAI summary, RAG Q&A chat, multi-document comparison, anomaly detection, or agentic workflow UI existed.
- **Baseline Test Execution**:
  - Running `pytest -q` under Python 3.13 initially produced **9 passed, 1 failed**: `tests/test_platform.py::test_balance_sheet_pdf_ocr_extraction` failed (`assert 2709921.85 == 4392417.42`) because RapidOCR read `4,392,417.42` as `4,392,417,42` (comma before the last two decimals) and `Contingent liabilties` (missing an `i`), causing `_extract_numbers_from_line` to fail on multi-comma decimals and the balance sheet fallback to pick up contingent liabilities.

## 2. Gaps Identified Against GenAI 2.0 Requirements

1. **No real LLM integration**: `_extract_with_llm` was a stub returning `None`; no provider abstraction, retry/timeout/rate-limit handling, or structured JSON validation existed.
2. **No RAG pipeline**: No chunking, CPU embedding generation, vector storage, hybrid retrieval, or source citations.
3. **No GenAI summarization, Q&A, comparison, or discrepancy explanation**: Missing dedicated `backend/app/genai/` module and API routes.
4. **No ML anomaly detection**: Scikit-learn `IsolationForest` was not integrated.
5. **No Agentic AI workflow**: `langgraph` and stateful multi-agent orchestration with human-in-the-loop review were absent.
6. **Security & scoping**: No `owner_id` scoping on documents/chat/agent runs, and `/raw-file/` needed explicit path-traversal hardening.

## 3. Baseline Fix Applied

- Updated `backend/app/services/extraction_service.py` (`_extract_numbers_from_line` and `_extract_balance_sheet`) to normalize OCR decimal commas (`4,392,417,42` -> `4392417.42`) and tolerate `contingent liabil` OCR spelling.
- Result: All 10/10 baseline tests in `tests/test_platform.py` passed (`10 passed`).
