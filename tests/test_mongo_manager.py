"""Tests for MongoDB connection manager."""

from unittest.mock import MagicMock, patch
import pytest

from multi_db_mcp.mongo_manager import MongoConnectionManager


class TestMongoConnectionManager:
    """Test MongoDB connection management."""

    def setup_method(self):
        self.manager = MongoConnectionManager(
            server_selection_timeout=1000,
            connect_timeout=1000,
            socket_timeout=1000,
        )

    def test_client_key_uses_double_underscore(self):
        key = self.manager._get_client_key("acme", "prod")
        assert key == "ACME__PROD"

    @patch("multi_db_mcp.mongo_manager.get_mongo_config")
    def test_get_client_no_config(self, mock_config):
        mock_config.return_value = None
        client = self.manager.get_client("MISSING", "PROD")
        assert client is None

    @patch("multi_db_mcp.mongo_manager.get_mongo_config")
    def test_execute_find_no_config(self, mock_config):
        mock_config.return_value = None
        result = self.manager.execute_find("MISSING", "PROD", "users")
        assert result["success"] is False
        assert "MDB_MONGO_" in result["error"]

    def test_list_clients_empty(self):
        assert self.manager.list_clients() == []

    def test_close_client_not_found(self):
        assert self.manager.close_client("MISSING", "PROD") is False

    def test_close_all_empty(self):
        self.manager.close_all()  # Should not raise


class TestAnalyzeSchema:
    """Test MongoDB schema inference."""

    def setup_method(self):
        self.manager = MongoConnectionManager()

    def test_simple_documents(self):
        docs = [
            {"_id": "1", "name": "Alice", "age": 30},
            {"_id": "2", "name": "Bob", "age": 25},
        ]
        schema = self.manager._analyze_schema(docs)

        assert "_id" in schema
        assert schema["_id"]["type"] == "string"
        assert schema["name"]["type"] == "string"
        assert schema["age"]["type"] == "integer"
        assert schema["name"]["frequency"] == "100.0%"

    def test_mixed_types(self):
        docs = [
            {"value": 1},
            {"value": "text"},
            {"value": 1},
        ]
        schema = self.manager._analyze_schema(docs)
        assert schema["value"]["type"] == "integer"  # Most common
        assert "other_types" in schema["value"]
        assert "string" in schema["value"]["other_types"]

    def test_nested_objects(self):
        docs = [
            {"user": {"name": "Alice", "email": "a@example.com"}},
        ]
        schema = self.manager._analyze_schema(docs)
        assert "user" in schema
        assert schema["user"]["type"] == "object"
        assert "user.name" in schema
        assert schema["user.name"]["type"] == "string"

    def test_array_types(self):
        docs = [
            {"tags": ["python", "mcp"]},
        ]
        schema = self.manager._analyze_schema(docs)
        assert "tags" in schema
        assert "array" in schema["tags"]["type"]

    def test_null_values(self):
        docs = [
            {"name": "Alice"},
            {"name": None},
        ]
        schema = self.manager._analyze_schema(docs)
        assert schema["name"]["type"] == "string"
        assert "other_types" in schema["name"]
        assert "null" in schema["name"]["other_types"]

    def test_optional_fields(self):
        docs = [
            {"name": "Alice", "email": "a@example.com"},
            {"name": "Bob"},
        ]
        schema = self.manager._analyze_schema(docs)
        assert schema["name"]["frequency"] == "100.0%"
        assert schema["email"]["frequency"] == "50.0%"

    def test_empty_documents(self):
        schema = self.manager._analyze_schema([{}, {}])
        assert schema == {}

    def test_boolean_type(self):
        docs = [{"active": True}, {"active": False}]
        schema = self.manager._analyze_schema(docs)
        assert schema["active"]["type"] == "boolean"
