---
title: DocIntel GenAI 2.0
emoji: 📊
colorFrom: indigo
colorTo: green
sdk: docker
app_port: 8000
pinned: false
license: mit
---

# ⚡ DocIntel GenAI 2.0 — Agentic Financial Document Intelligence Platform

[![GitHub Repository](https://img.shields.io/badge/GitHub-doc--intel--financial--platform-181717?logo=github)](https://github.com/swathikarunakaran11-bit/doc-intel-financial-platform)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-DocIntel%20GenAI%202.0-10b981)](https://toilet-accessible-social-tee.trycloudflare.com/)
[![Swagger Docs](https://img.shields.io/badge/API%20Docs-Swagger%20UI-6366f1)](https://toilet-accessible-social-tee.trycloudflare.com/docs)

An **Agentic AI & GenAI-powered Financial Document Intelligence Platform** built for automated ingestion, RapidOCR extraction, grounded RAG Q&A with citations, deterministic Python financial validation, Scikit-learn Isolation Forest anomaly detection, and stateful LangGraph multi-agent workflows across **Invoices**, **Balance Sheets**, **Profit & Loss Statements**, and **Cash Flow Statements**.

Engineered specifically to run on **CPU-only hardware** (cloud LLM APIs + local CPU `all-MiniLM-L6-v2` embeddings + ONNX RapidOCR).

---

## 🌐 Live Project Links

- **Live Demo Dashboard**: https://toilet-accessible-social-tee.trycloudflare.com/ *(Cloudflare Quick Tunnel — active while host server is running)*
- **Live Swagger API Docs**: https://toilet-accessible-social-tee.trycloudflare.com/docs
- **Live Health Check**: https://toilet-accessible-social-tee.trycloudflare.com/health
- **GitHub Repository**: https://github.com/swathikarunakaran11-bit/doc-intel-financial-platform
- **Local Development URL**: `http://127.0.0.1:8000/` (`py -3.13 run.py`)

---

## 🚀 Core Capabilities

1. **Zero-Binary-Dependency Hybrid OCR**: `pypdf` native parser + `pypdfium2` + `rapidocr-onnxruntime` (ONNX Runtime) for scanned PDFs and invoice images.
2. **Cloud LLM Provider Adapter (`backend/app/genai/llm/`)**: Configurable support for **Gemini** (`gemini-3.5-flash-lite`), **OpenAI**, **Groq**, **OpenRouter**, and **Anthropic** with retry/timeout/rate-limit handling and strict Pydantic JSON validation.
3. **CPU-Friendly RAG (`backend/app/genai/rag/`)**: Page-aware overlapping chunking, `all-MiniLM-L6-v2` embeddings, SQLite hybrid dense + lexical search, relevance thresholding (`RAG_MIN_SCORE=0.25`), owner scoping, and source `[document, p.X]` citations.
4. **Deterministic Financial Engine & Multi-Doc Comparison**: Python accounting invariant checks (`Assets = Liabilities + Equity`, invoice totals, P&L margins, Cash Flow reconciliation), financial ratios, and exact multi-document numerical deltas explained by the LLM.
5. **ML Anomaly Detection (`IsolationForest`)**: Scikit-learn outlier detection with insufficient-data guards (`MIN_SAMPLES=5`) and explicit statistical non-fraud disclaimers.
6. **Stateful LangGraph 7-Agent Workflow (`backend/app/agents/`)**: Supervisor-routed orchestration (`DocumentProcessing`, `Extraction`, `Validation`, `AnomalyDetection`, `FinancialAnalysis`, `Reporting`) with execution traces and Human-in-the-Loop review (`APPROVED` / `REJECTED`).

---

## 🌐 Live Public Demo Deployment

### Option 1: Hugging Face Docker Space (Recommended — Free 16 GB RAM CPU)
Because `sentence-transformers` + `torch` + `RapidOCR` exceeds Render's 512 MB free-tier RAM limit, **Hugging Face Spaces (Free CPU Basic: 16 GB RAM, 2 vCPU)** is the recommended free 24/7 host:
1. Create a new Space at `https://huggingface.co/new-space` with **SDK: Docker**.
2. Connect or push this repository (the YAML header at the top of `README.md` configures `sdk: docker` and `app_port: 8000` automatically).
3. In **Space Settings → Variables and secrets**, add Secret `GEMINI_API_KEY` (and optionally Variable `LLM_PROVIDER=gemini`, `LLM_MODEL=gemini-3.5-flash-lite`).
4. Hugging Face builds the [Dockerfile](Dockerfile) and publishes your permanent `https://huggingface.co/spaces/<username>/<space-name>` URL.

### Option 2: Render (`render.yaml`)
A [render.yaml](render.yaml) Blueprint is included (`runtime: docker`, `healthCheckPath: /health`). Note that Render's free tier (`512 MB` RAM) may OOM when loading `torch` + `all-MiniLM-L6-v2`; use a paid instance (`2 GB+` RAM) on Render when enabling dense neural embeddings.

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
