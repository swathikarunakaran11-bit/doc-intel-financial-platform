# Default production container optimized for Render Free Tier (512 MB RAM)
# Omits torch/sentence-transformers and uses the built-in hashed-ngram-384d CPU embedder.
# For full SentenceTransformer (all-MiniLM-L6-v2) deployments on 2 GB+ RAM hosts, use Dockerfile.full.
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    EMBEDDING_MODEL=hashed-ngram-384d \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1 \
    MALLOC_TRIM_THRESHOLD_=100000

WORKDIR /app

# Minimal OS libs for OpenCV / RapidOCR / healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Install slim Python dependencies (fits comfortably under 512 MB RAM)
COPY requirements-render.txt .
RUN pip install --no-cache-dir -r requirements-render.txt

# Copy application source & pre-seeded SQLite DB
COPY backend ./backend
COPY frontend ./frontend
COPY scripts ./scripts
COPY run.py .
COPY doc_intelligence.db .
COPY storage ./storage

RUN chmod -R a+rwX /app/storage /app/doc_intelligence.db

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD sh -c "curl -f http://localhost:${PORT}/health || exit 1"

CMD ["python", "run.py"]
