"""Tests for PostgreSQL pool manager."""

from unittest.mock import MagicMock, patch, PropertyMock
import pytest

from multi_db_mcp.pool_manager import ConnectionPoolManager


class TestConnectionPoolManager:
    """Test PostgreSQL connection pool management."""

    def setup_method(self):
        self.manager = ConnectionPoolManager(min_conn=1, max_conn=3, timeout=10)

    def test_pool_key_uses_double_underscore(self):
        key = self.manager._get_pool_key("acme", "prod")
        assert key == "ACME__PROD"

    def test_pool_key_normalizes(self):
        key = self.manager._get_pool_key("my-app", "qa")
        assert key == "MY_APP__QA"

    @patch("multi_db_mcp.pool_manager.get_db_config")
    def test_execute_query_no_config(self, mock_config):
        """Returns error when no config found."""
        mock_config.return_value = None
        result = self.manager.execute_query("MISSING", "PROD", "SELECT 1")
        assert result["success"] is False
        assert "No configuration found" in result["error"]
        assert "MDB_PG_" in result["error"]

    @patch("multi_db_mcp.pool_manager.get_db_config")
    @patch("multi_db_mcp.pool_manager.pool.ThreadedConnectionPool")
    def test_execute_query_success(self, mock_pool_class, mock_config):
        """Returns rows on successful query."""
        mock_config.return_value = MagicMock(
            host="localhost", port=5432, user="test",
            password="test", database="testdb"
        )

        # Mock connection and cursor
        mock_cursor = MagicMock()
        mock_cursor.description = [("id",), ("name",)]
        mock_cursor.fetchall.return_value = [(1, "Alice"), (2, "Bob")]

        mock_conn = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        mock_pool = MagicMock()
        mock_pool.getconn.return_value = mock_conn
        mock_pool_class.return_value = mock_pool

        result = self.manager.execute_query("ACME", "PROD", "SELECT id, name FROM users")

        assert result["success"] is True
        assert result["row_count"] == 2
        assert result["columns"] == ["id", "name"]
        assert result["rows"][0] == {"id": 1, "name": "Alice"}

    @patch("multi_db_mcp.pool_manager.get_db_config")
    @patch("multi_db_mcp.pool_manager.pool.ThreadedConnectionPool")
    def test_execute_query_with_params(self, mock_pool_class, mock_config):
        """Passes params to cursor.execute."""
        mock_config.return_value = MagicMock(
            host="localhost", port=5432, user="test",
            password="test", database="testdb"
        )

        mock_cursor = MagicMock()
        mock_cursor.description = [("count",)]
        mock_cursor.fetchall.return_value = [(5,)]

        mock_conn = MagicMock()
        mock_conn.cursor.return_value.__enter__ = MagicMock(return_value=mock_cursor)
        mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

        mock_pool = MagicMock()
        mock_pool.getconn.return_value = mock_conn
        mock_pool_class.return_value = mock_pool

        params = ("%user%",)
        self.manager.execute_query("ACME", "PROD", "SELECT count(*) FROM t WHERE name LIKE %s", params=params)

        # execute is called twice: once for health validation (SELECT 1),
        # once for the actual query
        assert mock_cursor.execute.call_count == 2
        actual_call = mock_cursor.execute.call_args_list[1]
        assert actual_call[0][1] == params

    def test_list_pools_empty(self):
        assert self.manager.list_pools() == []

    def test_close_pool_not_found(self):
        assert self.manager.close_pool("MISSING", "PROD") is False

    def test_close_all_empty(self):
        self.manager.close_all()  # Should not raise
