from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker
from backend.app.core.config import settings

# For SQLite, check_same_thread needs to be False
connect_args = {"check_same_thread": False} if settings.DATABASE_URL.startswith("sqlite") else {}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    echo=False
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_schema_migrations(target_engine=engine) -> None:
    """Create missing tables and safely add new columns to existing SQLite tables."""
    Base.metadata.create_all(bind=target_engine)
    if not str(target_engine.url).startswith("sqlite"):
        return

    new_doc_columns = {
        "owner_id": "VARCHAR(64) NOT NULL DEFAULT 'default'",
        "pages_text": "JSON NOT NULL DEFAULT '[]'",
        "genai_summary": "JSON",
        "anomaly_results": "JSON",
        "agent_status": "JSON",
    }
    with target_engine.begin() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(documents)")).fetchall()}
        for col_name, col_def in new_doc_columns.items():
            if col_name not in cols:
                conn.execute(text(f"ALTER TABLE documents ADD COLUMN {col_name} {col_def}"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
