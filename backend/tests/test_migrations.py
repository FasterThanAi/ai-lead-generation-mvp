"""Unchanged schemas skip the slow check; changed or forced ones run it."""
from sqlalchemy import inspect

from app.db import migrations
from app.db.database import Base, engine


def _count_runs(monkeypatch):
    runs = []
    monkeypatch.setattr(migrations, "COLUMN_MIGRATIONS", (lambda _engine: runs.append(1),))
    monkeypatch.setattr(migrations, "_embedding_ready", lambda: True)
    migrations.run_migrations(force=True)
    runs.clear()
    return runs


def test_unchanged_schema_is_skipped_unless_forced(client, monkeypatch):
    runs = _count_runs(monkeypatch)
    migrations.run_migrations()
    assert runs == []
    migrations.run_migrations(force=True)
    assert runs == [1]


def test_changed_fingerprint_runs_once(client, monkeypatch):
    runs = _count_runs(monkeypatch)
    monkeypatch.setattr(migrations, "schema_fingerprint", lambda: "f" * 64)
    migrations.run_migrations()
    migrations.run_migrations()
    assert runs == [1]


def test_failed_pgvector_setup_is_retried(client, monkeypatch):
    runs = _count_runs(monkeypatch)
    monkeypatch.setattr(migrations, "schema_fingerprint", lambda: "e" * 64)
    monkeypatch.setattr(migrations, "_embedding_ready", lambda: False)
    migrations.run_migrations()
    migrations.run_migrations()
    assert runs == [1, 1]


def test_empty_database_is_created(client):
    Base.metadata.drop_all(bind=engine)
    migrations.run_migrations()
    assert "leads" in inspect(engine).get_table_names()
