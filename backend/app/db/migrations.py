"""Schema bootstrap and additive migrations.

Run once per deploy via ``python -m app.cli migrate`` (Render pre-deploy command,
Docker entrypoint) or automatically at startup when RUN_MIGRATIONS_ON_STARTUP is
true. On PostgreSQL a transaction-scoped advisory lock serialises concurrent
runs so several replicas booting together cannot race on DDL.

The full check costs ~100 round trips, which is most of a cold start when the
database is far away. A fingerprint of the schema code is stored after each
successful run so an unchanged deploy needs a single query at boot.
"""
import hashlib
import logging
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Column, Integer, String, Table, delete, insert, select, text
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import settings
from app.db import (
    database_utils,
    models,  # noqa: F401 - registers every table on Base.metadata
)
from app.db.database import Base, engine
from app.db.database_utils import (
    ensure_call_columns,
    ensure_company_knowledge_columns,
    ensure_company_knowledge_embedding_columns,
    ensure_discovery_columns,
    ensure_email_draft_columns,
    ensure_email_extraction_job_columns,
    ensure_knowledge_document_columns,
    ensure_lead_ai_scoring_columns,
    ensure_lead_call_columns,
    ensure_lead_discovery_source_columns,
    ensure_lead_research_columns,
    ensure_lead_research_job_columns,
    ensure_lead_scoring_job_columns,
    ensure_opportunity_columns,
    ensure_reply_response_draft_columns,
)

logger = logging.getLogger(__name__)
MIGRATION_LOCK_ID = 7_413_902_221

schema_state = Table(
    "schema_state",
    Base.metadata,
    Column("id", Integer, primary_key=True, autoincrement=False),
    Column("fingerprint", String(64), nullable=False),
)

COLUMN_MIGRATIONS = (
    ensure_email_draft_columns,
    ensure_email_extraction_job_columns,
    ensure_lead_research_job_columns,
    ensure_lead_scoring_job_columns,
    ensure_lead_ai_scoring_columns,
    ensure_lead_research_columns,
    ensure_lead_discovery_source_columns,
    ensure_lead_call_columns,
    ensure_opportunity_columns,
    ensure_discovery_columns,
    ensure_call_columns,
    ensure_reply_response_draft_columns,
    ensure_company_knowledge_columns,
    ensure_knowledge_document_columns,
    ensure_company_knowledge_embedding_columns,
)

# Indexes for the hottest filters (campaign lists, status tabs, dedupe lookups).
INDEXES = (
    ("ix_leads_campaign_status", "leads", "campaign_id, status"),
    ("ix_leads_email", "leads", "email"),
    ("ix_leads_website", "leads", "website"),
    ("ix_leads_created_at", "leads", "created_at"),
    ("ix_email_drafts_status", "email_drafts", "status"),
    ("ix_email_drafts_campaign_status", "email_drafts", "campaign_id, status"),
    ("ix_email_drafts_sent_at", "email_drafts", "sent_at"),
    ("ix_follow_up_drafts_status", "follow_up_drafts", "status"),
    ("ix_reply_response_drafts_status", "reply_response_drafts", "status"),
)


@contextmanager
def _migration_lock():
    if engine.dialect.name != "postgresql":
        yield
        return
    with engine.connect() as connection:
        connection.execute(text("SELECT pg_advisory_lock(:id)"), {"id": MIGRATION_LOCK_ID})
        try:
            yield
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:id)"), {"id": MIGRATION_LOCK_ID})
            connection.commit()


def schema_fingerprint() -> str:
    """Changes whenever the models, migration code or embedding size change."""
    digest = hashlib.sha256(str(settings.EMBEDDING_DIMENSION).encode())
    for source in (models.__file__, database_utils.__file__, __file__):
        digest.update(Path(source).read_bytes())
    return digest.hexdigest()


def _is_current(fingerprint: str) -> bool:
    try:
        with engine.connect() as connection:
            return connection.execute(select(schema_state.c.fingerprint)).scalar() == fingerprint
    except SQLAlchemyError:
        return False  # first run: the table does not exist yet


def _embedding_ready() -> bool:
    """pgvector setup only logs its failures; keep retrying it on each boot until it works."""
    if engine.dialect.name != "postgresql":
        return True
    with engine.connect() as connection:
        column_type = connection.execute(text(
            "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
            "WHERE attrelid = to_regclass('company_knowledge') AND attname = 'embedding' AND NOT attisdropped"
        )).scalar()
    return column_type is not None and column_type.endswith(f"vector({settings.EMBEDDING_DIMENSION})")


def run_migrations(force: bool = False) -> None:
    fingerprint = schema_fingerprint()
    if not force and _is_current(fingerprint):
        logger.info("Database schema unchanged; skipping migrations.")
        return

    with _migration_lock():
        Base.metadata.create_all(bind=engine)
        for migration in COLUMN_MIGRATIONS:
            migration(engine)
        with engine.begin() as connection:
            for name, table, columns in INDEXES:
                connection.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})"))
        if _embedding_ready():
            with engine.begin() as connection:
                connection.execute(delete(schema_state))
                connection.execute(insert(schema_state).values(id=1, fingerprint=fingerprint))
    logger.info("Database schema is up to date.")
