# ⚡ DocIntel GenAI 2.0 — Agentic Financial Document Intelligence Platform

[![GitHub Repository](https://img.shields.io/badge/GitHub-doc--intel--financial--platform-181717?logo=github)](https://github.com/swathikarunakaran11-bit/doc-intel-financial-platform)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-Render%20Cloud-10b981)](https://doc-intel-financial-platform.onrender.com/)
[![Swagger Docs](https://img.shields.io/badge/API%20Docs-Swagger%20UI-6366f1)](https://doc-intel-financial-platform.onrender.com/docs)

An **Agentic AI & GenAI-powered Financial Document Intelligence Platform** built for automated ingestion, RapidOCR extraction, grounded RAG Q&A with citations, deterministic Python financial validation, Scikit-learn Isolation Forest anomaly detection, and stateful LangGraph multi-agent workflows across **Invoices**, **Balance Sheets**, **Profit & Loss Statements**, and **Cash Flow Statements**.

Engineered specifically to run on **CPU-only hardware** (cloud LLM APIs + lightweight CPU embeddings + ONNX RapidOCR).

---

## 🌐 Live Project Links

- **Live Demo Dashboard (Render)**: https://doc-intel-financial-platform.onrender.com/
- **Live Swagger API Docs**: https://doc-intel-financial-platform.onrender.com/docs
- **Live Health Check**: https://doc-intel-financial-platform.onrender.com/health
- **GitHub Repository**: https://github.com/swathikarunakaran11-bit/doc-intel-financial-platform
- **Local Development URL**: `http://127.0.0.1:8000/` (`py -3.13 run.py`)

*(Note: Render Free Tier instances spin down after inactivity, so the first request may take ~30–50 seconds to cold-start.)*

---

## 🚀 Core Capabilities

1. **Zero-Binary-Dependency Hybrid OCR**: `pypdf` native parser + `pypdfium2` + `rapidocr-onnxruntime` (ONNX Runtime) for scanned PDFs and invoice images.
2. **Cloud LLM Provider Adapter (`backend/app/genai/llm/`)**: Configurable support for **Gemini** (`gemini-3.5-flash-lite`), **OpenAI**, **Groq**, **OpenRouter**, and **Anthropic** with retry/timeout/rate-limit handling and strict Pydantic JSON validation.
3. **CPU-Friendly RAG (`backend/app/genai/rag/`)**: Page-aware overlapping chunking, `all-MiniLM-L6-v2` embeddings (with zero-PyTorch `hashed-ngram-384d` fallback for 512 MB RAM containers), SQLite hybrid dense + lexical search, relevance thresholding (`RAG_MIN_SCORE=0.25`), owner scoping, and source `[document, p.X]` citations.
4. **Deterministic Financial Engine & Multi-Doc Comparison**: Python accounting invariant checks (`Assets = Liabilities + Equity`, invoice totals, P&L margins, Cash Flow reconciliation), financial ratios, and exact multi-document numerical deltas explained by the LLM.
5. **ML Anomaly Detection (`IsolationForest`)**: Scikit-learn outlier detection with insufficient-data guards (`MIN_SAMPLES=5`) and explicit statistical non-fraud disclaimers.
6. **Stateful LangGraph 7-Agent Workflow (`backend/app/agents/`)**: Supervisor-routed orchestration (`DocumentProcessing`, `Extraction`, `Validation`, `AnomalyDetection`, `FinancialAnalysis`, `Reporting`) with execution traces and Human-in-the-Loop review (`APPROVED` / `REJECTED`).

---

## ☁️ Cloud Deployment (Render Free Tier)

This repository includes two Docker configurations:
- **`Dockerfile`** *(also mirrored as `Dockerfile.render`, used by `render.yaml`)*: Slim CPU container omitting `torch`/`sentence-transformers` so the app fits inside **Render Free Tier (512 MB RAM)** using the built-in `hashed-ngram-384d` CPU embedder alongside RapidOCR, Gemini, Isolation Forest, and LangGraph.
- **`Dockerfile.full` + `requirements.txt`**: Full container with `all-MiniLM-L6-v2` neural embeddings (recommended for `2 GB+` RAM hosts).

### Deploy / Update on Render
1. Connect `https://github.com/swathikarunakaran11-bit/doc-intel-financial-platform` on **Render** (`render.yaml` Blueprint or Web Service using **`Dockerfile.render`**).
2. In Render **Environment Variables**, set:
   - `GEMINI_API_KEY` = `<your-gemini-api-key>`
   - `LLM_PROVIDER` = `gemini`
   - `LLM_MODEL` = `gemini-3.5-flash-lite`
3. Deploy and verify `https://doc-intel-financial-platform.onrender.com/health` and `/api/v1/genai/status`.

---

## 🛠️ Local Quickstart

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure environment
cp .env.example .env
# Edit .env and set GEMINI_API_KEY=<your-key>

# 3. Start the server
python run.py
```

Open **`http://127.0.0.1:8000/`** (Dashboard) or **`http://127.0.0.1:8000/docs`** (Swagger API Docs).

---

## 🧪 Verification & Documentation

Run the automated test suite (23 unit & integration tests with mocked LLM calls):
```bash
pytest -q
```

Detailed engineering & verification reports are in `docs/`:
- [docs/PROJECT_AUDIT.md](docs/PROJECT_AUDIT.md)
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)
- [docs/GENAI_IMPLEMENTATION.md](docs/GENAI_IMPLEMENTATION.md)
- [docs/RAG_EVALUATION.md](docs/RAG_EVALUATION.md)
- [docs/TEST_REPORT.md](docs/TEST_REPORT.md)
- [docs/LIVE_GENAI_TEST_REPORT.md](docs/LIVE_GENAI_TEST_REPORT.md)
- [docs/KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md)
