"""Connection pool management for PostgreSQL databases."""

import logging
import threading
from typing import Any, Dict, List, Optional

from psycopg2 import pool

from .config import DatabaseConfig, get_db_config, normalize_client, normalize_environment

logger = logging.getLogger(__name__)


class ConnectionPoolManager:
    """Manages multiple database connection pools.

    Each client/environment pair gets its own ThreadedConnectionPool.
    Connections are validated before use and automatically replaced if unhealthy.
    """

    def __init__(self, min_conn: int = 1, max_conn: int = 5, timeout: int = 30):
        self._pools: Dict[str, pool.ThreadedConnectionPool] = {}
        self._lock = threading.Lock()
        self._min_conn = min_conn
        self._max_conn = max_conn
        self._timeout = timeout

    def _get_pool_key(self, client: str, environment: str) -> str:
        """Generate a unique key for the pool using __ separator."""
        client = normalize_client(client)
        environment = normalize_environment(environment)
        return f"{client}__{environment}"

    def _validate_connection(self, conn) -> bool:
        """Check if connection is still valid."""
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
            return True
        except Exception:
            return False

    def get_or_create_pool(
        self,
        client: str,
        environment: str,
        config: DatabaseConfig
    ) -> pool.ThreadedConnectionPool:
        """Get existing pool or create new one."""
        key = self._get_pool_key(client, environment)

        with self._lock:
            if key not in self._pools:
                logger.info(f"Creating connection pool for {key}")
                self._pools[key] = pool.ThreadedConnectionPool(
                    minconn=self._min_conn,
                    maxconn=self._max_conn,
                    host=config.host,
                    port=config.port,
                    user=config.user,
                    password=config.password,
                    database=config.database,
                    connect_timeout=self._timeout,
                    options="-c statement_timeout=60000",  # 60s query timeout
                )
            return self._pools[key]

    def execute_query(
        self,
        client: str,
        environment: str,
        sql: str,
        params: Optional[tuple] = None,
        fetch: bool = True
    ) -> Dict[str, Any]:
        """Execute a query using pooled connection."""
        config = get_db_config(client, environment)
        if not config:
            return {
                "success": False,
                "error": (
                    f"No configuration found for {client}/{environment}. "
                    f"Check environment variables "
                    f"MDB_PG_{normalize_client(client)}__{normalize_environment(environment)}_*"
                ),
                "rows": [],
                "columns": []
            }

        try:
            pool_obj = self.get_or_create_pool(client, environment, config)
        except Exception as e:
            logger.error(f"Failed to create pool: {e}")
            return {
                "success": False,
                "error": f"Failed to create connection pool: {str(e)}",
                "rows": [],
                "columns": []
            }

        conn = None

        try:
            conn = pool_obj.getconn()

            # Validate connection health
            if not self._validate_connection(conn):
                logger.warning("Connection unhealthy, getting new one")
                pool_obj.putconn(conn, close=True)
                conn = pool_obj.getconn()

            with conn.cursor() as cur:
                cur.execute(sql, params)

                if fetch and cur.description:
                    columns = [desc[0] for desc in cur.description]
                    rows = cur.fetchall()
                    return {
                        "success": True,
                        "columns": columns,
                        "rows": [dict(zip(columns, row)) for row in rows],
                        "row_count": len(rows)
                    }
                else:
                    # Read-only server — never commit, always rollback
                    conn.rollback()
                    return {
                        "success": True,
                        "rows_affected": cur.rowcount,
                        "message": "Query executed successfully"
                    }

        except Exception as e:
            if conn:
                try:
                    conn.rollback()
                except Exception:
                    pass
            logger.error(f"Query error: {e}")
            return {
                "success": False,
                "error": str(e),
                "rows": [],
                "columns": []
            }
        finally:
            if conn:
                try:
                    pool_obj.putconn(conn)
                except Exception:
                    pass

    def list_pools(self) -> List[Dict[str, Any]]:
        """List all active connection pools."""
        with self._lock:
            result = []
            for key in self._pools.keys():
                parts = key.split("__", 1)
                client = parts[0] if parts else key
                environment = parts[1] if len(parts) > 1 else ""
                result.append({
                    "key": key,
                    "client": client,
                    "environment": environment,
                    "min_connections": self._min_conn,
                    "max_connections": self._max_conn,
                })
            return result

    def close_pool(self, client: str, environment: str) -> bool:
        """Close a specific connection pool."""
        key = self._get_pool_key(client, environment)

        with self._lock:
            if key in self._pools:
                try:
                    self._pools[key].closeall()
                except Exception as e:
                    logger.warning(f"Error closing pool {key}: {e}")
                del self._pools[key]
                logger.info(f"Closed pool: {key}")
                return True
            return False

    def close_all(self):
        """Close all connection pools."""
        with self._lock:
            for key, pool_obj in list(self._pools.items()):
                try:
                    pool_obj.closeall()
                    logger.info(f"Closed pool: {key}")
                except Exception as e:
                    logger.warning(f"Error closing pool {key}: {e}")
            self._pools.clear()
