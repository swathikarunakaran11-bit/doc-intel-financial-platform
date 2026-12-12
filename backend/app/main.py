import os
import threading
from pathlib import Path
from fastapi import FastAPI, Request, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from sqlalchemy.orm import Session

from backend.app.core.config import settings
from backend.app.core.database import engine, ensure_schema_migrations, get_db
from backend.app.api.routes import documents, genai, agents
from backend.app.genai.financial_analysis.calculator import DeterministicFinancialAnalyzer
from backend.app.genai.llm.factory import get_llm_status
from backend.app.genai.retrieval.vector_store import SQLiteHybridVectorStore
from backend.app.services.document_service import DocumentService
from backend.app.services.document_validation_service import DocumentValidationError
from backend.app.services.ocr_service import OCRService

# Initialize & safely migrate Database tables
ensure_schema_migrations(engine)

app = FastAPI(
    title=settings.PROJECT_NAME,
    version=settings.VERSION,
    description=(
        "DocIntel GenAI 2.0 — Agentic AI-powered Financial Document Intelligence Platform featuring "
        "Hybrid RapidOCR, Cloud LLM adapters, CPU-friendly RAG with source citations, deterministic "
        "financial calculations, Isolation Forest anomaly detection, and LangGraph multi-agent workflows."
    ),
    docs_url="/docs",
    redoc_url="/redoc"
)

# CORS Setup
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Base directories
BASE_DIR = Path(__file__).resolve().parent.parent.parent
TEMPLATES_DIR = BASE_DIR / "frontend" / "templates"
STATIC_DIR = BASE_DIR / "frontend" / "static"

TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)
(STATIC_DIR / "css").mkdir(parents=True, exist_ok=True)
(STATIC_DIR / "js").mkdir(parents=True, exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# Include API Routers (register specific GenAI & Agent routes before wildcard document_name:path)
app.include_router(genai.router, prefix=settings.API_V1_PREFIX, tags=["GenAI, RAG & ML"])
app.include_router(agents.router, prefix=settings.API_V1_PREFIX, tags=["Agentic AI (LangGraph)"])
app.include_router(documents.router, prefix=settings.API_V1_PREFIX, tags=["Documents"])


@app.on_event("startup")
def prewarm_ocr_worker():
    # Pre-warm RapidOCR singleton on a background thread so /health stays instant
    threading.Thread(target=OCRService.prewarm, daemon=True, name="ocr-prewarm").start()


@app.get("/health", include_in_schema=False)
def root_health_check(db: Session = Depends(get_db)):
    return documents.health_check(db)


# -----------------------------------------------------------------------------
# Frontend Web Routes
# -----------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def dashboard_view(request: Request, db: Session = Depends(get_db)):
    """Serves the main interactive dashboard."""
    service = DocumentService(db)
    docs_data = service.list_documents(limit=100)
    llm_status = get_llm_status()
    indexed_chunks = SQLiteHybridVectorStore().count_chunks(db=db)
    return templates.TemplateResponse(
        request=request,
        name="dashboard.html",
        context={
            "documents": docs_data["items"],
            "total": docs_data["total"],
            "version": settings.VERSION,
            "llm_status": llm_status,
            "indexed_chunks": indexed_chunks,
        }
    )


@app.get("/view/{document_name:path}", response_class=HTMLResponse, include_in_schema=False)
def document_detail_view(request: Request, document_name: str, db: Session = Depends(get_db)):
    """Serves the detailed document result inspector view."""
    service = DocumentService(db)
    doc_data = service.get_latest_by_name(document_name)
    if not doc_data:
        raise HTTPException(status_code=404, detail="Document not found")

    calc_analysis = DeterministicFinancialAnalyzer().analyze(
        document_type=doc_data["document_type"],
        extracted_data=doc_data.get("extracted_data") or {},
    )
    llm_status = get_llm_status()

    return templates.TemplateResponse(
        request=request,
        name="document_result.html",
        context={
            "doc": doc_data,
            "document_name": document_name,
            "version": settings.VERSION,
            "llm_status": llm_status,
            "ratios": calc_analysis.get("ratios", []),
        }
    )


@app.get("/raw-file/{document_name:path}", include_in_schema=False)
def serve_raw_file(document_name: str):
    """Serves the original document (PDF or image) safely for split-screen preview."""
    safe_name = Path(document_name).name
    if not safe_name or safe_name != document_name and "/" in document_name and ".." in document_name:
        raise HTTPException(status_code=400, detail="Invalid document path")

    up_dir = (BASE_DIR / "storage" / "uploads").resolve()
    up_path = (up_dir / safe_name).resolve()
    if str(up_path).startswith(str(up_dir)) and up_path.is_file():
        media_type = "application/pdf" if safe_name.lower().endswith(".pdf") else "image/jpeg"
        return FileResponse(str(up_path), media_type=media_type)

    dataset_dir = (BASE_DIR / "dataset").resolve()
    if dataset_dir.exists():
        for root, _, files in os.walk(dataset_dir):
            if safe_name in files:
                found_path = (Path(root) / safe_name).resolve()
                if str(found_path).startswith(str(dataset_dir)) and found_path.is_file():
                    media_type = "application/pdf" if safe_name.lower().endswith(".pdf") else "image/jpeg"
                    return FileResponse(str(found_path), media_type=media_type)

    raise HTTPException(status_code=404, detail="Source document file not found")


# -----------------------------------------------------------------------------
# Global Exception Handlers
# -----------------------------------------------------------------------------
@app.exception_handler(DocumentValidationError)
async def validation_exception_handler(request: Request, exc: DocumentValidationError):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message}}
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": "HTTP_ERROR", "message": str(exc.detail)}}
    )


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("backend.app.main:app", host="0.0.0.0", port=8000, reload=True)
