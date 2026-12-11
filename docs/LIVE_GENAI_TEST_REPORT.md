# DocIntel GenAI 2.0 — Live Gemini API Integration Verification (`LIVE_GENAI_TEST_REPORT.md`)

**Execution Date**: `2026-12-11`  
**Server Startup**: `py -3.13 run.py` (`http://127.0.0.1:8000`)  
**Live Cloud Provider & Model**: `gemini` / `gemini-3.5-flash-lite` (no mocks used for live integration checks)

> **Model Discovery Note**: Initial live calls against `gemini-2.0-flash` and `gemini-2.5-flash` returned HTTP `404` from Google's Gemini API stating those models are no longer available to new users. Querying `/v1beta/models` confirmed `gemini-3.5-flash-lite` is active (`200 OK`), so `DEFAULT_MODELS["gemini"]` in `backend/app/genai/llm/factory.py`, `.env.example`, and `LLM_MODEL` in `.env` were updated to `gemini-3.5-flash-lite` (without modifying or exposing `GEMINI_API_KEY`).

---

## 1. Live Integration Verification Matrix

| Step | Verification Check | Status | Observed Result |
| :---: | :--- | :---: | :--- |
| 1 | `GEMINI_API_KEY` loaded from root `.env` (without printing/exposing key) | **PASS** | `KEY_LOADED: True`, `IS_PLACEHOLDER: False`, `LEN: 53`. Secret value was never printed or logged. |
| 2 | `GET /api/v1/genai/status` confirms `configured: true` | **PASS** | `200 OK` — `{"configured": true, "provider": "gemini", "model": "gemini-3.5-flash-lite", "embedding_model": "all-MiniLM-L6-v2", "indexed_chunks": 81, "owner_id": "default"}`. |
| 3 | Upload & process HDFC Bank FY2025 PDF (`Consolidated Balance Sheet 2025.pdf`) | **PASS** | `POST /api/v1/documents/process` returned `200 OK` (`document_id: 84142717-656e-47e7-a4d7-21e5268443c4`, `processing_status: PASS`, `ocr_used: true`, `116` RapidOCR lines, `entity_name: "HDFC Bank Limited"`, `total_assets.FY2025: 4392417.42`, `validation.overall_status: "PASS"`, `rag_chunks_indexed: 5`). |
| 4 | Live Gemini document summarization (`POST /api/v1/documents/{id}/summarize`) | **PASS** | `200 OK` in `3,843 ms` (`provider: gemini`, `model: gemini-3.5-flash-lite`). Returned accurate grounded JSON summary (`FY2025` assets `4,392,417.42` crore, liabilities `3,874,433.22` crore, equity `517,984.20` crore; `FY2024` assets `4,030,194.26` crore, equity `453,752.53` crore; `citations: ["Consolidated Balance Sheet 2025.pdf p.1"]`). |
| 5 | RAG-based financial Q&A with source citations (`POST /api/v1/qa/ask`) | **PASS** | Question: `"What are the total assets and total equity of HDFC Bank in FY2025?"` → `200 OK` in `3,565 ms`. Answer: `"For FY2025 (as at March 31, 2025), HDFC Bank's total assets are INR 4,392,417.42 crore and total equity is INR 517,984.20 crore [Consolidated Balance Sheet 2025.pdf, p.1]."` Returned `4` verified retrieved source chunks (`page_number: 1`, top hybrid score `0.7765`). |
| 6a | Unrelated question (retrieval threshold refusal) | **PASS** | Question: `"What is the quantum fusion reactor temperature?"` → `200 OK`, `answered_from_context: false`, `retrieved_chunks_count: 0`, `sources: []`, `llm_used: false`. Clearly stated no relevant passages met the retrieval threshold. |
| 6b | Unanswerable entity-mentioning question (grounded LLM refusal) | **PASS** | Question: `"What is the HDFC Bank Managing Director personal mobile phone number and home address?"` → `200 OK` in `2,458 ms`, `answered_from_context: false`, `answer: "The personal mobile phone number and home address of the HDFC Bank Managing Director are not available in the document."`, `missing_information` listed both items. |
| 7a | Invalid API key handling (live Gemini REST call) | **PASS** | `GeminiProvider` caught real HTTP `400` from `generativelanguage.googleapis.com` and raised `LLMInvalidResponseError` (`code="LLM_INVALID_RESPONSE"`, HTTP `502`, `key_leaked=False`). |
| 7b | Timeout handling (live `GeminiProvider`, `timeout_seconds=0.001`) | **PASS** | Caught `httpx.TimeoutException` and raised `LLMTimeoutError` (`code="LLM_TIMEOUT"`, HTTP `504`, `key_leaked=False`). |
| 7c | Secret safety in server logs | **PASS** | Checked full captured `run.py` stdout/stderr: `REAL_KEY_IN_SERVER_LOGS: False`. Zero API keys or sensitive financial field dumps appeared in logs. |
| 8 | Post-edit automated regression suite (`py -3.13 -m pytest -q`) | **PASS** | `23 passed in 68.25s (0:01:08)` across `tests/test_platform.py` and `tests/test_genai_platform.py`. |
