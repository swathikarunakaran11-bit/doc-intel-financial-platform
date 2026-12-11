# Production CPU-optimized container for Hugging Face Spaces (Docker) & Render
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    HF_HOME=/app/.cache/huggingface

WORKDIR /app

# Install minimal system dependencies for OpenCV / RapidOCR / healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Install CPU-only PyTorch first to avoid ~2.5GB CUDA bloat in cloud containers
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu torch

# Install Python requirements
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pre-cache lightweight CPU embedding model (all-MiniLM-L6-v2)
RUN mkdir -p /app/.cache/huggingface && \
    python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2', device='cpu')"

# Copy application source code & pre-indexed SQLite DB
COPY backend ./backend
COPY frontend ./frontend
COPY scripts ./scripts
COPY run.py .
COPY pytest.ini .
COPY doc_intelligence.db .
COPY storage ./storage

# Ensure non-root cloud container UIDs (e.g., HF Spaces UID 1000) can write DB & uploads
RUN chmod -R a+rwX /app/storage /app/doc_intelligence.db /app/.cache

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD curl -f http://localhost:${PORT}/health || exit 1

CMD ["python", "run.py"]
