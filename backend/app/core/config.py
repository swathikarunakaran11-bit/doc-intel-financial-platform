import os
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="allow")

    PROJECT_NAME: str = "DocIntel GenAI 2.0 — Agentic Financial Document Intelligence Platform"
    VERSION: str = "2.0.0"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: str = os.getenv("ENVIRONMENT", "development")
    DEBUG: bool = os.getenv("DEBUG", "True").lower() in ("true", "1")

    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./doc_intelligence.db")

    # File validation constraints
    MAX_PAGE_LIMIT: int = 3
    ALLOWED_MIME_TYPES: List[str] = ["application/pdf", "image/jpeg", "image/png", "image/webp"]
    ALLOWED_EXTENSIONS: List[str] = [".pdf", ".jpg", ".jpeg", ".png", ".webp"]
    MAX_FILE_SIZE_BYTES: int = 15 * 1024 * 1024  # 15 MB

    # Validation engine parameters
    NUMERICAL_TOLERANCE: float = 0.05

    # Cloud LLM API Configuration (never hardcode keys)
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "auto")
    LLM_MODEL: str = os.getenv("LLM_MODEL", "")
    LLM_BASE_URL: str = os.getenv("LLM_BASE_URL", "")
    LLM_TIMEOUT_SECONDS: float = float(os.getenv("LLM_TIMEOUT_SECONDS", "20"))
    LLM_MAX_RETRIES: int = int(os.getenv("LLM_MAX_RETRIES", "1"))
    LLM_TEMPERATURE: float = float(os.getenv("LLM_TEMPERATURE", "0.1"))

    # OCR Memory & Resolution Caps (Render Free Tier 512 MB safe)
    OCR_IMAGE_MAX_DIM: int = int(os.getenv("OCR_IMAGE_MAX_DIM", "850"))
    OCR_PDF_MAX_DIM: int = int(os.getenv("OCR_PDF_MAX_DIM", "960"))

    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")
    OPENAI_API_KEY: str = os.getenv("OPENAI_API_KEY", "")
    GROQ_API_KEY: str = os.getenv("GROQ_API_KEY", "")
    ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
    OPENROUTER_API_KEY: str = os.getenv("OPENROUTER_API_KEY", "")

    # RAG & CPU-Friendly Embeddings Configuration
    EMBEDDING_MODEL: str = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
    RAG_CHUNK_SIZE: int = int(os.getenv("RAG_CHUNK_SIZE", "700"))
    RAG_CHUNK_OVERLAP: int = int(os.getenv("RAG_CHUNK_OVERLAP", "120"))
    RAG_TOP_K: int = int(os.getenv("RAG_TOP_K", "5"))
    RAG_MIN_SCORE: float = float(os.getenv("RAG_MIN_SCORE", "0.25"))
    RAG_MAX_CONTEXT_CHARS: int = int(os.getenv("RAG_MAX_CONTEXT_CHARS", "6000"))

    # Security & Access Scoping
    APP_AUTH_TOKEN: str = os.getenv("APP_AUTH_TOKEN", "")
    DEFAULT_OWNER_ID: str = os.getenv("DEFAULT_OWNER_ID", "default")

    # Storage
    UPLOAD_DIR: str = os.getenv("UPLOAD_DIR", "./storage/uploads")


settings = Settings()
