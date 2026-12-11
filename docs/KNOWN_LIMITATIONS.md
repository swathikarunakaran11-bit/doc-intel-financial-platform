# DocIntel GenAI 2.0 — Known Limitations (`KNOWN_LIMITATIONS.md`)

1. **Cloud LLM Credentials Required for Generative Synthesis**:
   - In environments without `GEMINI_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY`, or `ANTHROPIC_API_KEY`, generative endpoints (`/summarize`, `/qa/ask`, `/explain-discrepancies`, comparison LLM narratives, and LangGraph LLM synthesis) return explicit `LLM_NOT_CONFIGURED` notices rather than fabricating responses. Deterministic OCR, financial validation, financial ratios, deterministic comparisons, RAG indexing/retrieval, and Isolation Forest anomaly detection continue to operate offline.

2. **RapidOCR Layout & Character Recognition Limits**:
   - RapidOCR on complex multi-column corporate PDFs can occasionally introduce OCR character typos (e.g., `,` instead of `.`, or misspelled labels) or merge adjacent columns. Deterministic regex rules handle common patterns, and human review is flagged when math checks fail or confidence drops below `0.80`.

3. **Page Limit Constraint**:
   - `DocumentValidationService` enforces `MAX_PAGE_LIMIT = 3` pages per uploaded document (matching the original platform specification) to maintain fast CPU-only OCR latency.

4. **Anomaly Detection Evaluation Scope**:
   - `AnomalyDetectionService` uses unsupervised `IsolationForest` across mixed document types (`invoice`, `balance_sheet`, `profit_and_loss`, `cash_flow_statement`). Because no labelled fraud dataset is included in the repository, precision/recall/F1 accuracy metrics are not claimed, and outliers indicate statistical variance only—not proof of fraud.

5. **SQLite Concurrency & Vector Search Scale**:
   - `SQLiteHybridVectorStore` performs in-process cosine + lexical scoring over chunks stored in SQLite. This is ideal for single-node CPU development (12 GB RAM) and hundreds of documents, but should be migrated to PostgreSQL (`pgvector`) or Qdrant for multi-user production scale.

6. **Header-Based Owner Scoping**:
   - Document and chat scoping uses `X-User-Id` (defaulting to `"default"`) and optional bearer token (`APP_AUTH_TOKEN`). Full OAuth2/JWT user management and RBAC are recommended before multi-tenant production deployment.
