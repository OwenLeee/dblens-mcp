"""Tests for config.py — normalization, aliases, discovery, and validation."""

import os
import pytest

from multi_db_mcp.config import (
    normalize_client,
    normalize_environment,
    get_db_config,
    get_mongo_config,
    validate_identifier,
    discover_configured_databases,
    list_configured_databases,
    list_configured_mongo_databases,
    list_all_configured_databases,
    _extract_database_from_uri,
    get_pool_config,
    get_mongo_pool_config,
)


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------

class TestNormalizeClient:
    def test_uppercase(self):
        assert normalize_client("acme") == "ACME"

    def test_hyphen_to_underscore(self):
        assert normalize_client("my-app") == "MY_APP"

    def test_already_uppercase(self):
        assert normalize_client("ACME") == "ACME"

    def test_mixed_case(self):
        assert normalize_client("My_App") == "MY_APP"


class TestNormalizeEnvironment:
    def test_uppercase(self):
        assert normalize_environment("prod") == "PROD"

    def test_already_uppercase(self):
        assert normalize_environment("QA") == "QA"


# ---------------------------------------------------------------------------
# Identifier validation
# ---------------------------------------------------------------------------

class TestValidateIdentifier:
    def test_valid_simple(self):
        assert validate_identifier("users") == "users"

    def test_valid_with_underscore(self):
        assert validate_identifier("user_accounts") == "user_accounts"

    def test_valid_with_numbers(self):
        assert validate_identifier("table1") == "table1"

    def test_valid_starts_with_underscore(self):
        assert validate_identifier("_private") == "_private"

    def test_invalid_starts_with_number(self):
        with pytest.raises(ValueError, match="Invalid"):
            validate_identifier("1table")

    def test_invalid_semicolon(self):
        with pytest.raises(ValueError, match="Invalid"):
            validate_identifier("users; DROP TABLE")

    def test_invalid_single_quote(self):
        with pytest.raises(ValueError, match="Invalid"):
            validate_identifier("users'")

    def test_invalid_space(self):
        with pytest.raises(ValueError, match="Invalid"):
            validate_identifier("user accounts")

    def test_empty_string(self):
        with pytest.raises(ValueError, match="Invalid"):
            validate_identifier("")

    def test_custom_label_in_error(self):
        with pytest.raises(ValueError, match="schema"):
            validate_identifier("bad;input", label="schema")


# ---------------------------------------------------------------------------
# Database config loading
# ---------------------------------------------------------------------------

class TestGetDbConfig:
    def test_found(self, sample_pg_env):
        config = get_db_config("ACME", "PROD")
        assert config is not None
        assert config.host == "db.acme.com"
        assert config.port == 5432
        assert config.user == "readonly"
        assert config.database == "acme_prod"

    def test_case_insensitive(self, sample_pg_env):
        config = get_db_config("acme", "prod")
        assert config is not None
        assert config.host == "db.acme.com"

    def test_missing_host(self, clean_env):
        config = get_db_config("MISSING", "PROD")
        assert config is None

    def test_missing_user(self, monkeypatch, clean_env):
        monkeypatch.setenv("MDB_PG_PARTIAL__PROD_HOST", "host.example.com")
        monkeypatch.setenv("MDB_PG_PARTIAL__PROD_DATABASE", "mydb")
        # Missing USER and PASSWORD
        config = get_db_config("PARTIAL", "PROD")
        assert config is None


class TestGetMongoConfig:
    def test_found(self, sample_mongo_env):
        config = get_mongo_config("ACME", "PROD")
        assert config is not None
        assert "cluster.mongodb.net" in config.uri
        assert config.database == "acme_prod"

    def test_missing(self, clean_env):
        config = get_mongo_config("MISSING", "PROD")
        assert config is None

    def test_database_from_uri(self, sample_mongo_env):
        config = get_mongo_config("ACME", "QA")
        assert config.database == "acme_qa"


# ---------------------------------------------------------------------------
# URI parsing
# ---------------------------------------------------------------------------

class TestExtractDatabaseFromUri:
    def test_standard_uri(self):
        uri = "mongodb+srv://user:pass@cluster.mongodb.net/mydb"
        assert _extract_database_from_uri(uri) == "mydb"

    def test_uri_with_options(self):
        uri = "mongodb+srv://user:pass@cluster.mongodb.net/mydb?retryWrites=true"
        assert _extract_database_from_uri(uri) == "mydb"

    def test_no_database(self):
        uri = "mongodb+srv://user:pass@cluster.mongodb.net/"
        assert _extract_database_from_uri(uri) is None

    def test_no_path(self):
        uri = "mongodb+srv://user:pass@cluster.mongodb.net"
        assert _extract_database_from_uri(uri) is None


# ---------------------------------------------------------------------------
# Dynamic discovery
# ---------------------------------------------------------------------------

class TestDiscoverConfiguredDatabases:
    def test_discovers_pg(self, sample_pg_env):
        pg, mongo = discover_configured_databases()
        assert len(pg) == 2
        clients = {db["client"] for db in pg}
        assert clients == {"ACME"}
        envs = {db["environment"] for db in pg}
        assert envs == {"PROD", "QA"}

    def test_discovers_mongo(self, sample_mongo_env):
        pg, mongo = discover_configured_databases()
        assert len(pg) == 0
        assert len(mongo) == 2

    def test_discovers_mixed(self, sample_mixed_env):
        pg, mongo = discover_configured_databases()
        assert len(pg) == 2
        assert len(mongo) == 2

    def test_empty_when_no_env(self, clean_env):
        pg, mongo = discover_configured_databases()
        assert len(pg) == 0
        assert len(mongo) == 0

    def test_ignores_incomplete_pg(self, monkeypatch, clean_env):
        """HOST set but no USER/PASSWORD/DATABASE — should not appear."""
        monkeypatch.setenv("MDB_PG_PARTIAL__PROD_HOST", "host.example.com")
        pg, _ = discover_configured_databases()
        assert len(pg) == 0

    def test_list_all(self, sample_mixed_env):
        all_dbs = list_all_configured_databases()
        assert len(all_dbs) == 4  # 2 PG + 2 Mongo


# ---------------------------------------------------------------------------
# Pool config
# ---------------------------------------------------------------------------

class TestPoolConfig:
    def test_defaults(self, clean_env):
        config = get_pool_config()
        assert config.min_connections == 1
        assert config.max_connections == 5
        assert config.connection_timeout == 30

    def test_from_env(self, monkeypatch, clean_env):
        monkeypatch.setenv("MDB_PG_POOL_MIN", "2")
        monkeypatch.setenv("MDB_PG_POOL_MAX", "10")
        monkeypatch.setenv("MDB_PG_POOL_TIMEOUT", "60")
        config = get_pool_config()
        assert config.min_connections == 2
        assert config.max_connections == 10
        assert config.connection_timeout == 60


class TestMongoPoolConfig:
    def test_defaults(self, clean_env):
        config = get_mongo_pool_config()
        assert config.server_selection_timeout == 5000
        assert config.connect_timeout == 10000
        assert config.socket_timeout == 60000
