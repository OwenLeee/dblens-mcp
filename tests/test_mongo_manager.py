"""Tests for MongoDB connection manager."""

from unittest.mock import MagicMock, patch
import pytest

from dblens_mcp.mongo_manager import MongoConnectionManager, validate_read_only_pipeline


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

    @patch("dblens_mcp.mongo_manager.get_mongo_config")
    def test_get_client_no_config(self, mock_config):
        mock_config.return_value = None
        client = self.manager.get_client("MISSING", "PROD")
        assert client is None

    @patch("dblens_mcp.mongo_manager.get_mongo_config")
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


class TestValidateReadOnlyPipeline:
    """Test that aggregation pipelines with write stages are rejected."""

    # --- Allowed pipelines ---

    def test_read_only_pipeline(self):
        pipeline = [
            {"$match": {"status": "active"}},
            {"$group": {"_id": "$category", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 10},
        ]
        assert validate_read_only_pipeline(pipeline) == (True, "")

    def test_empty_pipeline(self):
        assert validate_read_only_pipeline([])[0] is True

    def test_merge_objects_not_blocked(self):
        pipeline = [{"$project": {"x": {"$mergeObjects": ["$a", "$b"]}}}]
        assert validate_read_only_pipeline(pipeline)[0] is True

    def test_out_as_string_value_not_blocked(self):
        pipeline = [{"$match": {"note": "$out"}}]
        assert validate_read_only_pipeline(pipeline)[0] is True

    def test_read_only_nested_pipelines(self):
        pipeline = [
            {"$lookup": {"from": "orders", "pipeline": [{"$match": {"x": 1}}], "as": "o"}},
            {"$facet": {"a": [{"$count": "n"}]}},
            {"$unionWith": {"coll": "other", "pipeline": [{"$limit": 1}]}},
        ]
        assert validate_read_only_pipeline(pipeline)[0] is True

    # --- Blocked: top level ---

    @pytest.mark.parametrize("stage", [
        {"$out": "target"},
        {"$out": {"db": "other", "coll": "target"}},
        {"$merge": "target"},
        {"$merge": {"into": "target", "whenMatched": "replace"}},
    ])
    def test_top_level_write_stage(self, stage):
        valid, error = validate_read_only_pipeline([{"$match": {}}, stage])
        assert valid is False
        assert next(iter(stage)) in error
        assert "not allowed" in error

    # --- Blocked: nested ---

    def test_out_in_facet(self):
        pipeline = [{"$facet": {"a": [{"$match": {}}, {"$out": "x"}]}}]
        valid, error = validate_read_only_pipeline(pipeline)
        assert valid is False
        assert "$out" in error

    def test_merge_in_lookup_pipeline(self):
        pipeline = [{"$lookup": {
            "from": "orders", "as": "o",
            "pipeline": [{"$merge": {"into": "x"}}],
        }}]
        valid, error = validate_read_only_pipeline(pipeline)
        assert valid is False
        assert "$merge" in error

    def test_out_in_union_with_pipeline(self):
        pipeline = [{"$unionWith": {"coll": "other", "pipeline": [{"$out": "x"}]}}]
        valid, error = validate_read_only_pipeline(pipeline)
        assert valid is False
        assert "$out" in error

    def test_deeply_nested(self):
        pipeline = [{"$facet": {"a": [{"$lookup": {
            "from": "o", "as": "o",
            "pipeline": [{"$unionWith": {"coll": "u", "pipeline": [{"$merge": "x"}]}}],
        }}]}}]
        assert validate_read_only_pipeline(pipeline)[0] is False

    def test_non_list_pipeline_rejected(self):
        valid, error = validate_read_only_pipeline({"$out": "x"})
        assert valid is False
        assert "list" in error


class TestExecuteAggregateReadOnly:
    """execute_aggregate must reject write stages before touching the database."""

    def setup_method(self):
        self.manager = MongoConnectionManager()

    @patch("dblens_mcp.mongo_manager.get_mongo_config")
    def test_out_rejected_without_db_call(self, mock_config):
        result = self.manager.execute_aggregate("ACME", "PROD", "users", [{"$out": "x"}])
        assert result["success"] is False
        assert "$out" in result["error"]
        assert result["documents"] == []
        mock_config.assert_not_called()

    @patch("dblens_mcp.mongo_manager.get_mongo_config")
    def test_nested_merge_rejected_without_db_call(self, mock_config):
        pipeline = [{"$facet": {"a": [{"$merge": {"into": "x"}}]}}]
        result = self.manager.execute_aggregate("ACME", "PROD", "users", pipeline)
        assert result["success"] is False
        assert "$merge" in result["error"]
        mock_config.assert_not_called()

    @patch("dblens_mcp.mongo_manager.get_mongo_config")
    def test_read_only_pipeline_runs(self, mock_config):
        mock_config.return_value = MagicMock(uri="mongodb://x", database="acme")
        fake_client = MagicMock()
        fake_coll = fake_client.__getitem__.return_value.__getitem__.return_value
        fake_coll.aggregate.return_value = [{"_id": "a", "count": 2}]
        with patch.object(self.manager, "get_client", return_value=fake_client):
            result = self.manager.execute_aggregate(
                "ACME", "PROD", "users", [{"$group": {"_id": "$k", "count": {"$sum": 1}}}]
            )
        assert result["success"] is True
        assert result["documents"] == [{"_id": "a", "count": 2}]
