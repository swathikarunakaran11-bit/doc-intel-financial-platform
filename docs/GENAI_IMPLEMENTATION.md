# DocIntel GenAI 2.0 — GenAI & Agentic Implementation (`GENAI_IMPLEMENTATION.md`)

## 1. Module Layout (`backend/app/genai/`)

- `llm/`:
  - `base.py`: `BaseLLMProvider`, `LLMConfig`, `LLMResponse`, typed errors (`LLMNotConfiguredError`, `LLMRateLimitError`, `LLMTimeoutError`, `LLMInvalidResponseError`, `LLMUnavailableError`), bounded retry loop, and strict Pydantic `generate_structured()` JSON validation.
  - `providers.py`: `GeminiProvider`, `OpenAICompatibleProvider` (OpenAI, Groq, OpenRouter), and `AnthropicProvider` implemented over `httpx`.
  - `factory.py`: `get_llm_provider()` and non-sensitive `get_llm_status()`. Returns explicit setup guidance (`HTTP 503 LLM_NOT_CONFIGURED`) if no API key is configured.
- `prompts/templates.py`: Versioned grounded prompt templates enforcing zero fabricated figures, explicit `MISSING` markers, and `[document_name, p.X]` citations.
- `document_chunking/chunker.py`: Page-aware recursive splitter (`RAG_CHUNK_SIZE=700`, `RAG_CHUNK_OVERLAP=120`) producing OCR text chunks plus a structured-fields summary chunk.
- `embeddings/embedder.py`: `EmbeddingService` using `all-MiniLM-L6-v2` on CPU (with deterministic 384-dim hashed n-gram fallback only if the model is unavailable).
- `retrieval/vector_store.py`: `SQLiteHybridVectorStore` combining normalized cosine similarity (`0.72`) and lexical token/numeric overlap (`0.28`) with relevance thresholding (`RAG_MIN_SCORE=0.15`) and `owner_id` scoping.
- `rag/pipeline.py`: `RAGPipeline` supporting lazy indexing of legacy documents, context character budgeting (`RAG_MAX_CONTEXT_CHARS=6000`), and verified source references derived from actual retrieved chunks.
- `summarization/summarizer.py`: `SummarizationService` generating typed summaries per financial document category and combining LLM-reported and deterministically detected `missing_fields`.
- `question_answering/qa_service.py`: `DocumentQAService` persisting multi-turn chat history and verified citations in SQLite.
- `financial_analysis/`:
  - `calculator.py`: `DeterministicFinancialAnalyzer` outputting `input_values`, `calculation`, `expected_result`, `actual_result`, `difference`, `validation_status`, plus deterministic financial ratios.
  - `comparison.py`: `MultiDocumentComparisonService` calculating exact Python numerical deltas & percent changes across 2+ documents before optional LLM explanation.
  - `discrepancy.py`: `DiscrepancyExplanationService` explaining deterministic validation failures and NOT_APPLICABLE checks.

## 2. ML Anomaly Detection (`backend/app/services/anomaly_service.py`)

- Uses Scikit-learn `IsolationForest` + `StandardScaler` on 6 extracted numeric features (`primary_amount`, `secondary_amount`, `expense_or_tax_ratio`, `entity_frequency`, `validation_fail_count`, `confidence_gap`).
- Enforces `MIN_SAMPLES = 5` and finite input checks; returns `status="insufficient_data"` when fewer than 5 documents exist.
- Includes explicit disclaimer that statistical outlier detection is not proof of fraud and claims no classification accuracy without a labelled dataset.

## 3. LangGraph Agentic Workflow (`backend/app/agents/`)

- `workflow.py` defines a compiled `langgraph.graph.StateGraph` with typed `AgentWorkflowState`:
  - `SupervisorAgent` (`supervisor`): Routes tasks, checks `error`, enforces `max_steps` loop guard (`14`).
  - `DocumentProcessingAgent` (`document_processing`): Validates authorized docs and ensures RAG chunk indexing.
  - `ExtractionAgent` (`extraction`): Inspects extracted fields, confidence, and missing fields.
  - `ValidationAgent` (`validation`): Calls `DeterministicFinancialAnalyzer`.
  - `AnomalyDetectionAgent` (`anomaly_detection`): Runs `AnomalyDetectionService`.
  - `FinancialAnalysisAgent` (`financial_analysis`): Retrieves RAG evidence and runs LLM synthesis (with graceful `not_configured` handling and bounded retries).
  - `ReportingAgent` (`reporting`): Compiles final audit JSON and sets `human_review_required = True` (`NEEDS_REVIEW`) when validation fails, ML flags an outlier, confidence `< 0.80`, or LLM errors occur.
- `tools.py` validates every tool call with Pydantic schemas and records timing and status in `logs`.
- Human-in-the-Loop review is exposed at `POST /api/v1/agents/runs/{run_id}/review` (`APPROVED` | `REJECTED`).
