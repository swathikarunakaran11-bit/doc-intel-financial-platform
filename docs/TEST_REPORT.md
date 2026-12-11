# DocIntel GenAI 2.0 — Verification & Test Report (`TEST_REPORT.md`)

## 1. Automated Pytest Suite

Command executed after final code edit:

```bash
py -3.13 -m pytest -q
```

Observed result:

```text
.......................                                                  [100%]
23 passed in 39.93s
```

### Coverage Summary

- **`tests/test_platform.py` (10 passed)**:
  - `/health` endpoint, `/` dashboard HTML, `/api/v1/documents` listing, `/view/{document_name}` HTML, `/api/v1/documents/{document_name}` JSON retrieval.
  - Deterministic Balance Sheet equality and Invoice line-item math validations.
  - Invalid `document_type` rejection (`400 INVALID_DOCUMENT_TYPE`).
  - Real RapidOCR + extraction on `dataset/Dataset/Balance Sheet/Consolidated Balance Sheet 2025.pdf` (`4392417.42`, `HDFC Bank Limited`).
- **`tests/test_genai_platform.py` (13 passed — mocked LLM HTTP calls for offline determinism)**:
  - Document validation (valid PDF, valid PNG, unsupported `.exe`, corrupted PDF) and RapidOCR PNG extraction.
  - Deterministic Financial Engine across Invoice (`FAIL` detection), Profit & Loss (`PASS`), Cash Flow (`PASS`), Balance Sheet ratios, and multi-document deterministic comparison.
  - Cloud LLM integration: missing API key (`LLMNotConfiguredError`), fenced JSON parsing, invalid non-JSON error (`LLMInvalidResponseError`), bounded retry on timeout & rate-limit (`LLMTimeoutError`, `LLMRateLimitError`), and `httpx` timeout handling on `GeminiProvider`.
  - RAG pipeline: chunking with overlap, `all-MiniLM-L6-v2` CPU embeddings (384-dim), hybrid retrieval with source references, owner scoping (`userA` vs `userB`), and empty-context rejection at high threshold.
  - ML Anomaly Detection: `IsolationForest` `insufficient_data` guard (`< 5` samples) and outlier flagging on 7-document corpus with statistical disclaimer.
  - LangGraph 7-agent workflow: Supervisor routing, tool execution logging, ValidationAgent math check triggering `NEEDS_REVIEW`, Human-in-the-Loop approval (`APPROVED` -> `COMPLETED`), and missing-document error handling.
  - FastAPI end-to-end API flow (`/health`, `/api/v1/genai/status`, `/api/v1/documents/process`, `/api/v1/documents/{name}`, `/api/v1/documents/{id}/summarize`, `/api/v1/qa/ask`, `/api/v1/documents/compare`, `/api/v1/agents/analyze`).

## 2. Live Uvicorn Server Verification

Executed against live `uvicorn backend.app.main:app`:

- `GET /health` -> `200 OK` (`version: 2.0.0`, `database: connected`)
- `GET /` -> `200 OK` (72,102 bytes HTML)
- `GET /api/v1/genai/status` -> `200 OK` (`configured: false`, `embedding_model: all-MiniLM-L6-v2`)
- `POST /api/v1/documents/process` (`X00016469619.jpg`) -> `200 OK`, `PASS`, `ocr_used: True`, `5,836 ms`, `rag_chunks_indexed: 2`
- `POST /api/v1/documents/process` (`Consolidated Balance Sheet 2025.pdf`) -> `200 OK`, `PASS`, `ocr_used: True`, `9,143 ms`, `rag_chunks_indexed: 5`
- `GET /view/Consolidated%20Balance%20Sheet%202025.pdf` -> `200 OK`
- `POST /api/v1/documents/compare` (2 balance sheets) -> `200 OK`, `4` deterministic comparison rows, `llm_status: not_configured`
- `POST /api/v1/ml/anomalies/scan` -> `200 OK`, `status: analyzed`, `sample_count: 17`, `anomaly_count: 4`
- `POST /api/v1/agents/analyze` -> `200 OK`, `status: COMPLETED`, `human_review_status: NOT_REQUIRED`, `17` execution log events (`SKIPPED_LLM_NOT_CONFIGURED` cleanly recorded in `FinancialAnalysisAgent`)
- `POST /api/v1/qa/ask` (no API key in environment) -> `503 LLM_NOT_CONFIGURED` with explicit setup instructions (no fabricated response)

## 3. What Remains Unverified Live

- Live cloud LLM API responses (`GeminiProvider`, `OpenAICompatibleProvider`, `AnthropicProvider`) were **not** exercised against external cloud endpoints because no API keys (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `ANTHROPIC_API_KEY`) are set in this environment. Cloud LLM parsing, retries, and timeout behavior were verified with mocked HTTP/provider responses in `pytest`.
