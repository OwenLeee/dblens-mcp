"""MongoDB connection management with lazy client initialization."""

import logging
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from bson import ObjectId
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, OperationFailure, ServerSelectionTimeoutError

from .config import get_mongo_config, normalize_client, normalize_environment

logger = logging.getLogger(__name__)

# Aggregation stages that write data. Blocked anywhere in the pipeline, including
# nested sub-pipelines ($facet, $lookup, $unionWith, ...), so mongo_aggregate stays
# read-only regardless of the database user's permissions.
WRITE_STAGES = ("$out", "$merge")


def _find_write_stage(value: Any) -> Optional[str]:
    """Recursively search a pipeline structure for a write stage key."""
    if isinstance(value, dict):
        for key, sub in value.items():
            if key in WRITE_STAGES:
                return key
            found = _find_write_stage(sub)
            if found:
                return found
    elif isinstance(value, (list, tuple)):
        for item in value:
            found = _find_write_stage(item)
            if found:
                return found
    return None


def validate_read_only_pipeline(pipeline: Any) -> tuple[bool, str]:
    """Validate that an aggregation pipeline is read-only.

    Blocks the write stages $out and $merge at any nesting depth.

    Returns:
        Tuple of (is_valid, error_message). error_message is "" when valid.
    """
    if not isinstance(pipeline, (list, tuple)):
        return False, "Pipeline must be a list of stage documents"

    stage = _find_write_stage(pipeline)
    if stage:
        return False, (
            f"Write stage {stage} is not allowed. "
            "Only read-only aggregation pipelines are permitted."
        )
    return True, ""


class MongoConnectionManager:
    """Manages MongoDB client connections with lazy initialization.

    Clients are created on first use and reused for subsequent queries.
    Failed connections are automatically removed so the next attempt creates
    a fresh client.
    """

    def __init__(
        self,
        server_selection_timeout: int = 5000,
        connect_timeout: int = 10000,
        socket_timeout: int = 60000,
    ):
        self._clients: Dict[str, MongoClient] = {}
        self._lock = threading.Lock()
        self._server_selection_timeout = server_selection_timeout
        self._connect_timeout = connect_timeout
        self._socket_timeout = socket_timeout

    @staticmethod
    def _serialize_documents(documents: List[Dict]) -> List[Dict]:
        """Recursively convert BSON types (ObjectId, datetime, etc.) to JSON-safe types."""
        def convert(value):
            if isinstance(value, ObjectId):
                return str(value)
            elif isinstance(value, datetime):
                return value.isoformat()
            elif isinstance(value, bytes):
                return value.hex()
            elif isinstance(value, dict):
                return {k: convert(v) for k, v in value.items()}
            elif isinstance(value, list):
                return [convert(v) for v in value]
            return value

        return [convert(doc) for doc in documents]

    def _get_client_key(self, client: str, environment: str) -> str:
        """Generate a unique key for the client connection using __ separator."""
        client = normalize_client(client)
        environment = normalize_environment(environment)
        return f"{client}__{environment}"

    def get_client(self, client: str, environment: str) -> Optional[MongoClient]:
        """Get or create a MongoDB client for the specified client/environment."""
        config = get_mongo_config(client, environment)
        if not config:
            return None

        key = self._get_client_key(client, environment)

        with self._lock:
            if key not in self._clients:
                logger.info(f"Creating MongoDB client for {key}")
                try:
                    self._clients[key] = MongoClient(
                        config.uri,
                        serverSelectionTimeoutMS=self._server_selection_timeout,
                        connectTimeoutMS=self._connect_timeout,
                        socketTimeoutMS=self._socket_timeout,
                    )
                except Exception as e:
                    logger.error(f"Failed to create MongoDB client for {key}: {e}")
                    return None
            return self._clients[key]

    def execute_find(
        self,
        client: str,
        environment: str,
        collection: str,
        filter: Dict[str, Any] = None,
        projection: Dict[str, Any] = None,
        sort: List[tuple] = None,
        limit: int = 100,
        skip: int = 0,
        database: str = None,
    ) -> Dict[str, Any]:
        """Execute a find query on a MongoDB collection.

        Args:
            client: Client code
            environment: Environment
            collection: Collection name
            filter: Query filter (default: {})
            projection: Fields to include/exclude
            sort: Sort specification as list of (field, direction) tuples
            limit: Maximum documents to return (default: 100, max: 1000)
            skip: Number of documents to skip
            database: Database name (optional, uses default from URI if not specified)

        Returns:
            Query results with documents and metadata
        """
        config = get_mongo_config(client, environment)
        if not config:
            return {
                "success": False,
                "error": (
                    f"No MongoDB configuration found for {client}/{environment}. "
                    f"Check environment variable "
                    f"MDB_MONGO_{normalize_client(client)}__{normalize_environment(environment)}_URI"
                ),
                "documents": [],
            }

        mongo_client = self.get_client(client, environment)
        if not mongo_client:
            return {
                "success": False,
                "error": f"Failed to connect to MongoDB for {client}/{environment}",
                "documents": [],
            }

        try:
            db_name = database or config.database
            db = mongo_client[db_name]
            coll = db[collection]

            query_filter = filter or {}
            cursor = coll.find(query_filter, projection)

            if sort:
                cursor = cursor.sort(sort)

            limit = min(limit, 1000)
            cursor = cursor.skip(skip).limit(limit)

            documents = self._serialize_documents(list(cursor))

            return {
                "success": True,
                "database": db_name,
                "collection": collection,
                "count": len(documents),
                "documents": documents,
            }

        except (ConnectionFailure, ServerSelectionTimeoutError) as e:
            logger.error(f"MongoDB connection error: {e}")
            self.close_client(client, environment)
            return {
                "success": False,
                "error": f"MongoDB connection failed: {str(e)}",
                "documents": [],
            }
        except OperationFailure as e:
            logger.error(f"MongoDB operation error: {e}")
            return {
                "success": False,
                "error": f"MongoDB operation failed: {str(e)}",
                "documents": [],
            }
        except Exception as e:
            logger.error(f"MongoDB query error: {e}")
            return {
                "success": False,
                "error": str(e),
                "documents": [],
            }

    def execute_aggregate(
        self,
        client: str,
        environment: str,
        collection: str,
        pipeline: List[Dict[str, Any]],
        database: str = None,
    ) -> Dict[str, Any]:
        """Execute a read-only aggregation pipeline on a MongoDB collection.

        Pipelines containing $out or $merge (at any depth) are rejected.
        """
        is_valid, error = validate_read_only_pipeline(pipeline)
        if not is_valid:
            return {
                "success": False,
                "error": error,
                "documents": [],
            }

        config = get_mongo_config(client, environment)
        if not config:
            return {
                "success": False,
                "error": f"No MongoDB configuration found for {client}/{environment}",
                "documents": [],
            }

        mongo_client = self.get_client(client, environment)
        if not mongo_client:
            return {
                "success": False,
                "error": f"Failed to connect to MongoDB for {client}/{environment}",
                "documents": [],
            }

        try:
            db_name = database or config.database
            db = mongo_client[db_name]
            coll = db[collection]

            cursor = coll.aggregate(pipeline)
            documents = self._serialize_documents(list(cursor))

            return {
                "success": True,
                "database": db_name,
                "collection": collection,
                "count": len(documents),
                "documents": documents,
            }

        except (ConnectionFailure, ServerSelectionTimeoutError) as e:
            logger.error(f"MongoDB connection error: {e}")
            self.close_client(client, environment)
            return {
                "success": False,
                "error": f"MongoDB connection failed: {str(e)}",
                "documents": [],
            }
        except OperationFailure as e:
            logger.error(f"MongoDB aggregation error: {e}")
            return {
                "success": False,
                "error": f"MongoDB operation failed: {str(e)}",
                "documents": [],
            }
        except Exception as e:
            logger.error(f"MongoDB aggregation error: {e}")
            return {
                "success": False,
                "error": str(e),
                "documents": [],
            }

    def list_collections(
        self,
        client: str,
        environment: str,
        database: str = None,
    ) -> Dict[str, Any]:
        """List all collections in a MongoDB database."""
        config = get_mongo_config(client, environment)
        if not config:
            return {
                "success": False,
                "error": f"No MongoDB configuration found for {client}/{environment}",
                "collections": [],
            }

        mongo_client = self.get_client(client, environment)
        if not mongo_client:
            return {
                "success": False,
                "error": f"Failed to connect to MongoDB for {client}/{environment}",
                "collections": [],
            }

        try:
            db_name = database or config.database
            db = mongo_client[db_name]

            collections = []
            for coll_name in db.list_collection_names():
                try:
                    stats = db.command("collStats", coll_name)
                    collections.append({
                        "name": coll_name,
                        "count": stats.get("count", 0),
                        "size_bytes": stats.get("size", 0),
                        "storage_size": stats.get("storageSize", 0),
                    })
                except Exception:
                    collections.append({
                        "name": coll_name,
                        "count": None,
                        "size_bytes": None,
                        "storage_size": None,
                    })

            return {
                "success": True,
                "database": db_name,
                "count": len(collections),
                "collections": sorted(collections, key=lambda x: x["name"]),
            }

        except Exception as e:
            logger.error(f"Error listing collections: {e}")
            return {
                "success": False,
                "error": str(e),
                "collections": [],
            }

    def get_collection_schema(
        self,
        client: str,
        environment: str,
        collection: str,
        sample_size: int = 100,
        database: str = None,
    ) -> Dict[str, Any]:
        """Infer schema from a MongoDB collection by sampling documents.

        Analyzes sampled documents to determine field names, types, and frequencies.
        """
        config = get_mongo_config(client, environment)
        if not config:
            return {
                "success": False,
                "error": f"No MongoDB configuration found for {client}/{environment}",
                "schema": {},
            }

        mongo_client = self.get_client(client, environment)
        if not mongo_client:
            return {
                "success": False,
                "error": f"Failed to connect to MongoDB for {client}/{environment}",
                "schema": {},
            }

        try:
            db_name = database or config.database
            db = mongo_client[db_name]
            coll = db[collection]

            pipeline = [{"$sample": {"size": min(sample_size, 1000)}}]
            try:
                documents = list(coll.aggregate(pipeline))
            except OperationFailure:
                documents = list(coll.find().limit(sample_size))

            if not documents:
                return {
                    "success": True,
                    "database": db_name,
                    "collection": collection,
                    "sampled": 0,
                    "schema": {},
                    "message": "Collection is empty or no accessible documents",
                }

            schema = self._analyze_schema(documents)

            return {
                "success": True,
                "database": db_name,
                "collection": collection,
                "sampled": len(documents),
                "schema": schema,
            }

        except Exception as e:
            logger.error(f"Error getting collection schema: {e}")
            return {
                "success": False,
                "error": str(e),
                "schema": {},
            }

    def _analyze_schema(self, documents: List[Dict]) -> Dict[str, Any]:
        """Analyze schema from a list of documents.

        Returns a dict mapping field paths to type info with frequencies.
        """
        field_info = {}
        total_docs = len(documents)

        def analyze_value(value, path: str = ""):
            if value is None:
                return "null"
            elif isinstance(value, bool):
                return "boolean"
            elif isinstance(value, int):
                return "integer"
            elif isinstance(value, float):
                return "double"
            elif isinstance(value, str):
                return "string"
            elif isinstance(value, list):
                if value:
                    elem_types = set(analyze_value(v) for v in value[:10])
                    return f"array<{'/'.join(sorted(elem_types))}>"
                return "array"
            elif isinstance(value, dict):
                return "object"
            else:
                return type(value).__name__

        def process_document(doc: Dict, prefix: str = ""):
            for key, value in doc.items():
                field_path = f"{prefix}{key}" if not prefix else f"{prefix}.{key}"

                if field_path not in field_info:
                    field_info[field_path] = {
                        "types": {},
                        "count": 0,
                    }

                value_type = analyze_value(value, field_path)
                field_info[field_path]["count"] += 1
                field_info[field_path]["types"][value_type] = \
                    field_info[field_path]["types"].get(value_type, 0) + 1

                # Recurse into nested objects (limited depth)
                if isinstance(value, dict) and prefix.count(".") < 3:
                    process_document(value, field_path)

        for doc in documents:
            process_document(doc)

        schema = {}
        for field, info in sorted(field_info.items()):
            types = info["types"]
            primary_type = max(types.keys(), key=lambda t: types[t])
            frequency = round(info["count"] / total_docs * 100, 1)

            schema[field] = {
                "type": primary_type,
                "frequency": f"{frequency}%",
            }
            if len(types) > 1:
                schema[field]["other_types"] = {
                    t: c for t, c in types.items() if t != primary_type
                }

        return schema

    def test_connection(
        self,
        client: str,
        environment: str,
    ) -> Dict[str, Any]:
        """Test MongoDB connection for a client/environment."""
        config = get_mongo_config(client, environment)
        if not config:
            return {
                "success": False,
                "connected": False,
                "error": (
                    f"No MongoDB configuration found for {client}/{environment}. "
                    f"Check environment variable "
                    f"MDB_MONGO_{normalize_client(client)}__{normalize_environment(environment)}_URI"
                ),
            }

        mongo_client = self.get_client(client, environment)
        if not mongo_client:
            return {
                "success": False,
                "connected": False,
                "error": f"Failed to create MongoDB client for {client}/{environment}",
            }

        try:
            mongo_client.admin.command("ping")
            server_info = mongo_client.server_info()

            return {
                "success": True,
                "connected": True,
                "client": normalize_client(client),
                "environment": normalize_environment(environment),
                "database": config.database,
                "version": server_info.get("version", "unknown"),
            }

        except (ConnectionFailure, ServerSelectionTimeoutError) as e:
            logger.error(f"MongoDB connection test failed: {e}")
            self.close_client(client, environment)
            return {
                "success": False,
                "connected": False,
                "error": f"Connection failed: {str(e)}",
            }
        except Exception as e:
            logger.error(f"MongoDB connection test error: {e}")
            return {
                "success": False,
                "connected": False,
                "error": str(e),
            }

    def list_clients(self) -> List[Dict[str, Any]]:
        """List all active MongoDB client connections."""
        with self._lock:
            result = []
            for key in self._clients.keys():
                parts = key.split("__", 1)
                client = parts[0] if parts else key
                environment = parts[1] if len(parts) > 1 else ""
                result.append({
                    "key": key,
                    "client": client,
                    "environment": environment,
                })
            return result

    def close_client(self, client: str, environment: str) -> bool:
        """Close a specific MongoDB client connection."""
        key = self._get_client_key(client, environment)

        with self._lock:
            if key in self._clients:
                try:
                    self._clients[key].close()
                except Exception as e:
                    logger.warning(f"Error closing MongoDB client {key}: {e}")
                del self._clients[key]
                logger.info(f"Closed MongoDB client: {key}")
                return True
            return False

    def close_all(self):
        """Close all MongoDB client connections."""
        with self._lock:
            for key, client in list(self._clients.items()):
                try:
                    client.close()
                    logger.info(f"Closed MongoDB client: {key}")
                except Exception as e:
                    logger.warning(f"Error closing MongoDB client {key}: {e}")
            self._clients.clear()
