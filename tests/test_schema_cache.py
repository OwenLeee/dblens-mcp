"""Tests for schema cache — file-based caching with TTL."""

import json
from datetime import datetime, timedelta
import pytest

from multi_db_mcp.schema_cache import PersistentSchemaCache, CACHE_TTL_HOURS


class TestPersistentSchemaCache:
    """Test file-based schema caching."""

    def setup_method(self):
        # Will be initialized with tmp_cache_dir in each test
        self.cache = None

    def _make_cache(self, tmp_cache_dir):
        self.cache = PersistentSchemaCache(cache_dir=tmp_cache_dir)
        return self.cache

    def test_set_and_get(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        data = {"columns": [{"name": "id", "type": "uuid"}], "pk": ["id"]}

        cache.set_table("ACME", "PROD", "users", data)
        result = cache.get_table("ACME", "PROD", "users")

        assert result is not None
        assert result["columns"][0]["name"] == "id"
        assert result["pk"] == ["id"]

    def test_get_nonexistent(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        result = cache.get_table("ACME", "PROD", "nonexistent")
        assert result is None

    def test_cache_ttl_not_expired(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        cache.set_table("ACME", "PROD", "users", {"columns": []})

        result = cache.get_table("ACME", "PROD", "users")
        assert result is not None

    def test_cache_ttl_expired(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)

        # Manually write an expired entry
        cache_file = cache._get_cache_file("ACME")
        expired_time = (datetime.now() - timedelta(hours=CACHE_TTL_HOURS + 1)).isoformat()
        data = {
            "PROD:users": {
                "data": {"columns": []},
                "cached_at": expired_time,
            }
        }
        with open(cache_file, "w") as f:
            json.dump(data, f)

        result = cache.get_table("ACME", "PROD", "users")
        assert result is None

    def test_invalidate_all_for_client(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        cache.set_table("ACME", "PROD", "users", {"columns": []})
        cache.set_table("ACME", "QA", "orders", {"columns": []})

        result = cache.invalidate("ACME")
        assert result is True

        assert cache.get_table("ACME", "PROD", "users") is None
        assert cache.get_table("ACME", "QA", "orders") is None

    def test_invalidate_specific_table(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        cache.set_table("ACME", "PROD", "users", {"columns": []})
        cache.set_table("ACME", "PROD", "orders", {"columns": []})

        cache.invalidate("ACME", table_or_collection="users")

        assert cache.get_table("ACME", "PROD", "users") is None
        assert cache.get_table("ACME", "PROD", "orders") is not None

    def test_invalidate_returns_false_when_empty(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        result = cache.invalidate("NONEXISTENT")
        assert result is False

    def test_mongo_cache_separate_file(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)

        pg_data = {"columns": [{"name": "id"}]}
        mongo_data = {"schema": {"name": {"type": "string"}}}

        cache.set_table("ACME", "PROD", "users", pg_data, db_type="postgresql")
        cache.set_table("ACME", "PROD", "users", mongo_data, db_type="mongodb")

        pg_result = cache.get_table("ACME", "PROD", "users", db_type="postgresql")
        mongo_result = cache.get_table("ACME", "PROD", "users", db_type="mongodb")

        assert pg_result["columns"][0]["name"] == "id"
        assert mongo_result["schema"]["name"]["type"] == "string"

    def test_corrupt_cache_file(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)

        # Write invalid JSON
        cache_file = cache._get_cache_file("ACME")
        with open(cache_file, "w") as f:
            f.write("not valid json{{{")

        # Should return None gracefully
        result = cache.get_table("ACME", "PROD", "users")
        assert result is None

    def test_get_stats(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        cache.set_table("ACME", "PROD", "users", {"columns": []})
        cache.set_table("ACME", "QA", "orders", {"columns": []})

        stats = cache.get_stats()
        assert stats["ttl_hours"] == CACHE_TTL_HOURS
        assert "ACME" in stats["clients"]
        assert stats["clients"]["ACME"]["postgresql"]["entries"] == 2

    def test_clear_all(self, tmp_cache_dir):
        cache = self._make_cache(tmp_cache_dir)
        cache.set_table("ACME", "PROD", "users", {"columns": []})
        cache.set_table("DEMO", "QA", "items", {"columns": []})

        cache.clear_all()

        assert cache.get_table("ACME", "PROD", "users") is None
        assert cache.get_table("DEMO", "QA", "items") is None
