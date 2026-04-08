"""Shared test fixtures for multi-db-mcp tests."""

import os
import pytest


@pytest.fixture
def clean_env(monkeypatch):
    """Remove all MDB_* env vars to start clean."""
    for key in list(os.environ.keys()):
        if key.startswith("MDB_"):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
def sample_pg_env(monkeypatch, clean_env):
    """Set up sample PostgreSQL env vars for testing."""
    monkeypatch.setenv("MDB_PG_ACME__PROD_HOST", "db.acme.com")
    monkeypatch.setenv("MDB_PG_ACME__PROD_PORT", "5432")
    monkeypatch.setenv("MDB_PG_ACME__PROD_USER", "readonly")
    monkeypatch.setenv("MDB_PG_ACME__PROD_PASSWORD", "secret")
    monkeypatch.setenv("MDB_PG_ACME__PROD_DATABASE", "acme_prod")

    monkeypatch.setenv("MDB_PG_ACME__QA_HOST", "qa.acme.com")
    monkeypatch.setenv("MDB_PG_ACME__QA_PORT", "5432")
    monkeypatch.setenv("MDB_PG_ACME__QA_USER", "readonly")
    monkeypatch.setenv("MDB_PG_ACME__QA_PASSWORD", "secret")
    monkeypatch.setenv("MDB_PG_ACME__QA_DATABASE", "acme_qa")


@pytest.fixture
def sample_mongo_env(monkeypatch, clean_env):
    """Set up sample MongoDB env vars for testing."""
    monkeypatch.setenv(
        "MDB_MONGO_ACME__PROD_URI",
        "mongodb+srv://user:pass@cluster.mongodb.net/acme_prod"
    )
    monkeypatch.setenv(
        "MDB_MONGO_ACME__QA_URI",
        "mongodb+srv://user:pass@cluster.mongodb.net/acme_qa"
    )


@pytest.fixture
def sample_mixed_env(sample_pg_env, sample_mongo_env):
    """Set up both PostgreSQL and MongoDB env vars."""
    pass


@pytest.fixture
def tmp_cache_dir(tmp_path):
    """Create a temporary cache directory for schema cache tests."""
    cache_dir = tmp_path / "cache" / "schema"
    cache_dir.mkdir(parents=True)
    return cache_dir
