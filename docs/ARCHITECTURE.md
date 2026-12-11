# DocIntel GenAI 2.0 — System Architecture (`ARCHITECTURE.md`)

## 1. High-Level Architecture

DocIntel GenAI 2.0 preserves the existing FastAPI + SQLAlchemy + Jinja2 split-screen platform while introducing a modular GenAI, CPU-friendly RAG, Scikit-learn ML, and LangGraph multi-agent architecture designed to run smoothly on CPU-only hardware (Intel Core i7-6600U, 12 GB RAM).

```mermaid
flowchart TB
    UI["Frontend UI (Jinja2 + Dark CSS)<br/>Dashboard / Split Inspector / RAG Chat / Comparison / Agent HITL"]
    API["FastAPI REST API (/api/v1)<br/>documents.py | genai.py | agents.py"]
    Sec["Security & Owner Scoping<br/>X-User-Id + Optional Bearer Token"]

    subgraph Pipeline["Document Ingestion & Deterministic Core"]
        Val["DocumentValidationService<br/>MIME, Size, PDF/Image Integrity"]
        OCR["OCRService<br/>pypdf + pypdfium2 + RapidOCR (ONNX)"]
        Ext["ExtractionService<br/>Structured Fields & Line Items"]
        Math["FinancialValidationService &<br/>DeterministicFinancialAnalyzer"]
    end

    subgraph GenAI["GenAI & RAG Module (backend/app/genai/)"]
        Chunk["DocumentChunker<br/>Page-aware + Overlap"]
        Emb["EmbeddingService<br/>all-MiniLM-L6-v2 (CPU)"]
        VS["SQLiteHybridVectorStore<br/>Dense Cosine + Lexical Overlap"]
        LLM["Cloud LLM Adapter<br/>Gemini | OpenAI | Groq | OpenRouter | Anthropic"]
        Services["Summarizer | DocumentQAService |<br/>MultiDocComparison | DiscrepancyExplainer"]
    end

    subgraph ML_Agents["ML & LangGraph Agentic Layer"]
        ML["AnomalyDetectionService<br/>Scikit-learn IsolationForest"]
        LG["FinancialAgentWorkflow (LangGraph)<br/>Supervisor -> 6 Specialized Agents + HITL"]
    end

    DB[("SQLite (doc_intelligence.db)<br/>documents, document_chunks,<br/>chat_history, agent_runs")]

    UI --> API --> Sec
    Sec --> Pipeline
    Sec --> GenAI
    Sec --> ML_Agents
    Pipeline --> DB
    Pipeline --> Chunk --> Emb --> VS --> DB
    Services --> VS
    Services --> LLM
    LG --> Math
    LG --> ML
    LG --> VS
    LG --> LLM
    LG --> DB
```

## 2. Database Schema

Existing `documents` table is preserved and safely migrated via `ensure_schema_migrations()` in `backend/app/core/database.py`:
- `documents`: `id`, `owner_id`, `document_name`, `document_type`, `file_type`, `file_size`, `page_count`, `processing_status`, `overall_confidence`, `file_validation`, `extracted_data`, `validation_results`, `processing_metadata`, `pages_text`, `genai_summary`, `anomaly_results`, `agent_status`, timestamps.
- `document_chunks`: `id`, `document_id` (FK CASCADE), `owner_id`, `document_name`, `document_type`, `chunk_index`, `page_number`, `content`, `metadata_json`, `embedding_json`, `embedding_model`, `created_at`.
- `chat_history`: `id`, `session_id`, `owner_id`, `document_ids_json`, `role`, `content`, `citations_json`, `metadata_json`, `created_at`.
- `agent_runs`: `id`, `owner_id`, `request_text`, `document_ids_json`, `status`, `current_node`, `state_json`, `logs_json`, `human_review_required`, `human_review_status`, `human_review_notes`, `final_report_json`, `created_at`, `updated_at`.

## 3. Hardware & CPU Optimization Choices

- **Cloud LLM APIs**: Zero local GPU LLM weights; uses `httpx` REST adapters.
- **CPU Embeddings**: `sentence-transformers/all-MiniLM-L6-v2` (384-dim, loaded on CPU from local cache with `local_files_only=True` first).
- **Zero-Docker Vector Store**: Hybrid SQLite vector store avoids running an external Qdrant server process on 12 GB RAM while supporting cosine + lexical hybrid retrieval and strict `owner_id` filtering.
