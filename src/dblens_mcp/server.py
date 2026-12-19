"""DBLens MCP server — read-only PostgreSQL and MongoDB access for AI agents."""

import atexit
import logging
import os
import signal
from typing import Any, Dict, List

from fastmcp import FastMCP

from dblens_mcp.config import (
    CLIENT_ALIASES,
    ENVIRONMENT_ALIASES,
    _enrich_mongo_entries,
    discover_configured_databases,
    get_mongo_pool_config,
    get_pool_config,
    validate_identifier,
    validate_read_only_sql,
)
from dblens_mcp.mongo_manager import MongoConnectionManager
from dblens_mcp.pool_manager import ConnectionPoolManager
from dblens_mcp.schema_cache import PersistentSchemaCache

# Load .env file if present
try:
    from dotenv import load_dotenv
    env_path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), '.env')
    if os.path.exists(env_path):
        load_dotenv(env_path)
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Initialize PostgreSQL pool manager
pool_config = get_pool_config()
pool_manager = ConnectionPoolManager(
    min_conn=pool_config.min_connections,
    max_conn=pool_config.max_connections,
    timeout=pool_config.connection_timeout
)
logger.info(
    f"PostgreSQL pool manager initialized "
    f"(pool: {pool_config.min_connections}-{pool_config.max_connections} connections)"
)

# Initialize MongoDB connection manager
mongo_config = get_mongo_pool_config()
mongo_manager = MongoConnectionManager(
    server_selection_timeout=mongo_config.server_selection_timeout,
    connect_timeout=mongo_config.connect_timeout,
    socket_timeout=mongo_config.socket_timeout,
)
logger.info("MongoDB connection manager initialized")

# Initialize schema cache
schema_cache = PersistentSchemaCache()
logger.info("Schema cache initialized")


# Graceful shutdown — close all database connections on exit
def _shutdown():
    logger.info("Shutting down — closing all connections")
    pool_manager.close_all()
    mongo_manager.close_all()


atexit.register(_shutdown)
signal.signal(signal.SIGTERM, lambda *_: _shutdown())

# Create MCP server
mcp = FastMCP(
    name="dblens-mcp",
    instructions=(
        "DBLens MCP — read-only PostgreSQL and MongoDB access for AI agents. "
        "Supports connection pooling for PostgreSQL and lazy connections for MongoDB. "
        "Use 'query' for PostgreSQL, 'mongo_query' for MongoDB."
    )
)


# =============================================================================
# PostgreSQL Tools
# =============================================================================

@mcp.tool
def query(
    client: str,
    environment: str,
    sql: str,
) -> dict:
    """Execute a read-only SQL query on a PostgreSQL database.

    Uses persistent connection pooling for faster execution.
    Only SELECT queries are allowed (including CTEs / WITH...SELECT).

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        sql: SQL query to execute (SELECT or WITH...SELECT only)

    Returns:
        Query results with columns and rows, or error message
    """
    if pool_manager is None:
        return {"success": False, "error": "Pool manager not initialized"}

    is_valid, result = validate_read_only_sql(sql)
    if not is_valid:
        return {"success": False, "error": result}

    return pool_manager.execute_query(client, environment, result)


@mcp.tool
def list_connections() -> dict:
    """List all active PostgreSQL database connection pools.

    Returns:
        List of active pools with their configuration
    """
    if pool_manager is None:
        return {"success": False, "pools": []}

    return {
        "success": True,
        "type": "postgresql",
        "pools": pool_manager.list_pools()
    }


@mcp.tool
def list_databases() -> dict:
    """List all configured database connections (PostgreSQL and MongoDB).

    Databases are automatically discovered from environment variables.

    Returns:
        List of available client/environment combinations for both database types
    """
    pg, mongo = discover_configured_databases()
    mongo_enriched = _enrich_mongo_entries(mongo)
    all_dbs = pg + mongo_enriched

    # Extract unique clients and environments from discovered databases
    clients = sorted(set(db["client"] for db in all_dbs))
    environments = sorted(set(db["environment"] for db in all_dbs))

    return {
        "success": True,
        "databases": all_dbs,
        "postgresql": pg,
        "mongodb": mongo_enriched,
        "discovered_clients": clients,
        "discovered_environments": environments,
        "client_aliases": CLIENT_ALIASES,
        "environment_aliases": ENVIRONMENT_ALIASES,
    }


@mcp.tool
def disconnect(client: str, environment: str) -> dict:
    """Close a specific PostgreSQL database connection pool.

    Args:
        client: Client code
        environment: Environment

    Returns:
        Success status
    """
    if pool_manager is None:
        return {"success": False, "error": "Pool manager not initialized"}

    closed = pool_manager.close_pool(client, environment)
    return {
        "success": closed,
        "message": f"Pool {'closed' if closed else 'not found'}: {client}/{environment}"
    }


@mcp.tool
def test_connection(client: str, environment: str) -> dict:
    """Test PostgreSQL database connection for a client/environment.

    Creates or validates the connection pool and runs a simple query.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)

    Returns:
        Connection test result with database and user info
    """
    if pool_manager is None:
        return {"success": False, "error": "Pool manager not initialized"}

    result = pool_manager.execute_query(
        client,
        environment,
        "SELECT 1 as connected, current_database() as database, "
        "current_user as user, version() as version"
    )

    if result.get("success") and result.get("rows"):
        row = result["rows"][0]
        return {
            "success": True,
            "connected": True,
            "type": "postgresql",
            "client": client.upper(),
            "environment": environment.upper(),
            "database": row.get("database"),
            "user": row.get("user"),
            "version": row.get("version", "").split(",")[0],
        }
    return result


# =============================================================================
# PostgreSQL Schema Introspection Tools
# =============================================================================

@mcp.tool
def get_tables(
    client: str,
    environment: str,
    schema: str = "public",
    pattern: str = None,
) -> dict:
    """List PostgreSQL database tables with optional pattern filtering.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        schema: Database schema name (default: public)
        pattern: SQL LIKE pattern to filter table names (e.g., '%user%')

    Returns:
        List of tables with names, row estimates, and descriptions
    """
    if pool_manager is None:
        return {"success": False, "error": "Pool manager not initialized"}

    try:
        schema = validate_identifier(schema, "schema")
    except ValueError as e:
        return {"success": False, "error": str(e)}

    # Build query — pattern uses parameterized query for safety
    params = None
    if pattern:
        pattern_clause = "AND c.relname LIKE %s"
        params = (pattern,)
    else:
        pattern_clause = ""

    sql = f"""
        SELECT
            c.relname AS name,
            c.reltuples::bigint AS row_estimate,
            obj_description(c.oid) AS description
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = '{schema}'
          AND c.relkind = 'r'
          {pattern_clause}
        ORDER BY c.relname
    """

    result = pool_manager.execute_query(client, environment, sql, params=params)

    if result.get("success"):
        tables = []
        for row in result.get("rows", []):
            tables.append({
                "name": row["name"],
                "rows": row["row_estimate"],
                "desc": row["description"]
            })
        return {
            "success": True,
            "schema": schema,
            "count": len(tables),
            "tables": tables
        }
    return result


@mcp.tool
def get_table_schema(
    client: str,
    environment: str,
    table_name: str,
    schema: str = "public",
    include_indexes: bool = False,
) -> dict:
    """Get detailed column information for a PostgreSQL table.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        table_name: Name of the table
        schema: Database schema name (default: public)
        include_indexes: Include index information (default: False)

    Returns:
        Column details, primary key, and optionally indexes
    """
    if pool_manager is None:
        return {"success": False, "error": "Pool manager not initialized"}

    try:
        schema = validate_identifier(schema, "schema")
        table_name = validate_identifier(table_name, "table_name")
    except ValueError as e:
        return {"success": False, "error": str(e)}

    # Check cache first
    cached = schema_cache.get_table(client, environment, table_name, db_type="postgresql")
    if cached and not include_indexes:
        return {
            "success": True,
            "cached": True,
            "table": table_name,
            **cached
        }

    # Query column information
    columns_sql = f"""
        SELECT
            a.attname AS name,
            pg_catalog.format_type(a.atttypid, a.atttypmod) AS type,
            NOT a.attnotnull AS nullable,
            COALESCE(pg_get_expr(d.adbin, d.adrelid), '') AS default
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE n.nspname = '{schema}'
          AND c.relname = '{table_name}'
          AND a.attnum > 0
          AND NOT a.attisdropped
        ORDER BY a.attnum
    """

    columns_result = pool_manager.execute_query(client, environment, columns_sql)

    if not columns_result.get("success"):
        return columns_result

    # Query primary key
    pk_sql = f"""
        SELECT a.attname AS column_name
        FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = '{schema}'
          AND c.relname = '{table_name}'
          AND i.indisprimary
        ORDER BY array_position(i.indkey, a.attnum)
    """

    pk_result = pool_manager.execute_query(client, environment, pk_sql)
    primary_key = [row["column_name"] for row in pk_result.get("rows", [])]

    columns = []
    for row in columns_result.get("rows", []):
        col = {
            "name": row["name"],
            "type": row["type"],
        }
        if row["nullable"]:
            col["nullable"] = True
        if row["default"]:
            col["default"] = row["default"]
        columns.append(col)

    response = {
        "success": True,
        "cached": False,
        "table": table_name,
        "columns": columns,
        "pk": primary_key
    }

    if include_indexes:
        idx_sql = f"""
            SELECT
                i.relname AS name,
                am.amname AS method,
                array_agg(a.attname ORDER BY array_position(ix.indkey, a.attnum)) AS columns,
                ix.indisunique AS unique
            FROM pg_index ix
            JOIN pg_class t ON t.oid = ix.indrelid
            JOIN pg_class i ON i.oid = ix.indexrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_am am ON am.oid = i.relam
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ANY(ix.indkey)
            WHERE n.nspname = '{schema}'
              AND t.relname = '{table_name}'
              AND NOT ix.indisprimary
            GROUP BY i.relname, am.amname, ix.indisunique
            ORDER BY i.relname
        """

        idx_result = pool_manager.execute_query(client, environment, idx_sql)
        indexes = []
        for row in idx_result.get("rows", []):
            idx = {
                "name": row["name"],
                "cols": row["columns"],
            }
            if row["unique"]:
                idx["unique"] = True
            if row["method"] != "btree":
                idx["method"] = row["method"]
            indexes.append(idx)
        response["indexes"] = indexes

    # Cache the result (without indexes for consistency)
    cache_data = {
        "columns": columns,
        "pk": primary_key
    }
    schema_cache.set_table(client, environment, table_name, cache_data, db_type="postgresql")

    return response


@mcp.tool
def get_relationships(
    client: str,
    environment: str,
    table_name: str = None,
    schema: str = "public",
) -> dict:
    """Get foreign key relationships for PostgreSQL tables.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        table_name: Optional table name to filter relationships
        schema: Database schema name (default: public)

    Returns:
        List of foreign key constraints showing how tables join
    """
    if pool_manager is None:
        return {"success": False, "error": "Pool manager not initialized"}

    try:
        schema = validate_identifier(schema, "schema")
        if table_name:
            table_name = validate_identifier(table_name, "table_name")
    except ValueError as e:
        return {"success": False, "error": str(e)}

    table_filter = ""
    if table_name:
        table_filter = (
            f"AND (tc.table_name = '{table_name}' "
            f"OR ccu.table_name = '{table_name}')"
        )

    sql = f"""
        SELECT
            tc.constraint_name AS name,
            tc.table_name AS from_table,
            kcu.column_name AS from_col,
            ccu.table_name AS to_table,
            ccu.column_name AS to_col
        FROM information_schema.table_constraints tc
        JOIN information_schema.key_column_usage kcu
            ON tc.constraint_name = kcu.constraint_name
            AND tc.table_schema = kcu.table_schema
        JOIN information_schema.constraint_column_usage ccu
            ON ccu.constraint_name = tc.constraint_name
            AND ccu.table_schema = tc.table_schema
        WHERE tc.constraint_type = 'FOREIGN KEY'
          AND tc.table_schema = '{schema}'
          {table_filter}
        ORDER BY tc.table_name, tc.constraint_name
    """

    result = pool_manager.execute_query(client, environment, sql)

    if result.get("success"):
        relationships = []
        for row in result.get("rows", []):
            relationships.append({
                "fk": row["name"],
                "from": f"{row['from_table']}.{row['from_col']}",
                "to": f"{row['to_table']}.{row['to_col']}"
            })
        return {
            "success": True,
            "schema": schema,
            "table": table_name,
            "count": len(relationships),
            "relationships": relationships
        }
    return result


@mcp.tool
def refresh_schema(
    client: str,
    environment: str = None,
) -> dict:
    """Force refresh cached schema for a client (PostgreSQL and MongoDB).

    Use this after database migrations or DDL changes to ensure
    cached schema information is up-to-date.

    Args:
        client: Client code
        environment: Optional, ignored (kept for API compatibility)

    Returns:
        Success status and message
    """
    invalidated = schema_cache.invalidate(client)

    return {
        "success": True,
        "message": (
            f"Schema cache {'invalidated' if invalidated else 'was not cached'} "
            f"for {client.upper()} (all environments)"
        ),
        "invalidated": invalidated
    }


# =============================================================================
# MongoDB Tools
# =============================================================================

@mcp.tool
def mongo_query(
    client: str,
    environment: str,
    collection: str,
    filter: Dict[str, Any] = None,
    projection: Dict[str, Any] = None,
    sort: List[tuple] = None,
    limit: int = 100,
    skip: int = 0,
    database: str = None,
) -> dict:
    """Execute a find query on a MongoDB collection.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        collection: Collection name to query
        filter: Query filter document (default: {} for all documents)
        projection: Fields to include/exclude (e.g., {"name": 1, "_id": 0})
        sort: Sort specification as list of [field, direction] pairs (1=asc, -1=desc)
        limit: Maximum documents to return (default: 100, max: 1000)
        skip: Number of documents to skip for pagination
        database: Database name (optional, uses default from URI)

    Returns:
        Query results with documents and metadata
    """
    if mongo_manager is None:
        return {"success": False, "error": "MongoDB manager not initialized"}

    return mongo_manager.execute_find(
        client=client,
        environment=environment,
        collection=collection,
        filter=filter,
        projection=projection,
        sort=sort,
        limit=limit,
        skip=skip,
        database=database,
    )


@mcp.tool
def mongo_aggregate(
    client: str,
    environment: str,
    collection: str,
    pipeline: List[Dict[str, Any]],
    database: str = None,
) -> dict:
    """Execute a read-only aggregation pipeline on a MongoDB collection.

    Write stages ($out, $merge) are rejected, including inside nested
    sub-pipelines ($facet, $lookup, $unionWith).

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        collection: Collection name to aggregate
        pipeline: Aggregation pipeline stages (list of stage documents)
        database: Database name (optional, uses default from URI)

    Returns:
        Aggregation results with documents and metadata

    Example pipeline:
        [
            {"$match": {"status": "active"}},
            {"$group": {"_id": "$category", "count": {"$sum": 1}}},
            {"$sort": {"count": -1}},
            {"$limit": 10}
        ]
    """
    if mongo_manager is None:
        return {"success": False, "error": "MongoDB manager not initialized"}

    return mongo_manager.execute_aggregate(
        client=client,
        environment=environment,
        collection=collection,
        pipeline=pipeline,
        database=database,
    )


@mcp.tool
def mongo_list_collections(
    client: str,
    environment: str,
    database: str = None,
) -> dict:
    """List all collections in a MongoDB database.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        database: Database name (optional, uses default from URI)

    Returns:
        List of collection names with document counts and sizes
    """
    if mongo_manager is None:
        return {"success": False, "error": "MongoDB manager not initialized"}

    return mongo_manager.list_collections(
        client=client,
        environment=environment,
        database=database,
    )


@mcp.tool
def mongo_get_schema(
    client: str,
    environment: str,
    collection: str,
    sample_size: int = 100,
    database: str = None,
) -> dict:
    """Infer schema from a MongoDB collection by sampling documents.

    Analyzes sampled documents to determine field names, types, and frequencies.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)
        collection: Collection name to analyze
        sample_size: Number of documents to sample (default: 100, max: 1000)
        database: Database name (optional, uses default from URI)

    Returns:
        Inferred schema with field names, types, and frequencies
    """
    if mongo_manager is None:
        return {"success": False, "error": "MongoDB manager not initialized"}

    # Check cache first
    cached = schema_cache.get_table(client, environment, collection, db_type="mongodb")
    if cached:
        return {
            "success": True,
            "cached": True,
            "collection": collection,
            **cached
        }

    result = mongo_manager.get_collection_schema(
        client=client,
        environment=environment,
        collection=collection,
        sample_size=sample_size,
        database=database,
    )

    # Cache successful results
    if result.get("success"):
        cache_data = {
            "schema": result.get("schema", {}),
            "sampled": result.get("sampled", 0),
        }
        schema_cache.set_table(client, environment, collection, cache_data, db_type="mongodb")
        result["cached"] = False

    return result


@mcp.tool
def mongo_test_connection(
    client: str,
    environment: str,
) -> dict:
    """Test MongoDB connection for a client/environment.

    Args:
        client: Client code (as configured via environment variables)
        environment: Environment (as configured via environment variables)

    Returns:
        Connection test result with server info
    """
    if mongo_manager is None:
        return {"success": False, "error": "MongoDB manager not initialized"}

    result = mongo_manager.test_connection(client, environment)
    if result.get("success"):
        result["type"] = "mongodb"
    return result


@mcp.tool
def mongo_list_connections() -> dict:
    """List all active MongoDB client connections.

    Returns:
        List of active MongoDB clients
    """
    if mongo_manager is None:
        return {"success": False, "clients": []}

    return {
        "success": True,
        "type": "mongodb",
        "clients": mongo_manager.list_clients()
    }


@mcp.tool
def mongo_disconnect(client: str, environment: str) -> dict:
    """Close a specific MongoDB client connection.

    Args:
        client: Client code
        environment: Environment

    Returns:
        Success status
    """
    if mongo_manager is None:
        return {"success": False, "error": "MongoDB manager not initialized"}

    closed = mongo_manager.close_client(client, environment)
    return {
        "success": closed,
        "message": f"MongoDB client {'closed' if closed else 'not found'}: {client}/{environment}"
    }


def main():
    """Run the MCP server."""
    port = int(os.getenv("MCP_PORT", "8767"))
    host = os.getenv("MCP_HOST", "0.0.0.0")
    transport = os.getenv("MCP_TRANSPORT", "sse")

    logger.info(f"Starting DBLens MCP Server on {host}:{port} ({transport})")
    mcp.run(transport=transport, host=host, port=port)


if __name__ == "__main__":
    main()
