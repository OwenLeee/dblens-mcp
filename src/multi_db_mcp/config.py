"""Configuration management for PostgreSQL and MongoDB connections.

Supports dynamic discovery of configured databases from environment variables.
No hardcoded client or environment lists — everything is discovered at runtime.

Environment variable conventions:
    PostgreSQL: MDB_PG_{CLIENT}__{ENV}_{FIELD}
    MongoDB:    MDB_MONGO_{CLIENT}__{ENV}_URI

The double-underscore (__) separates client from environment, allowing both
to contain single underscores without ambiguity.
"""

import os
import re
from typing import Optional
from urllib.parse import urlparse

from pydantic import BaseModel


class DatabaseConfig(BaseModel):
    """PostgreSQL database connection configuration."""
    host: str
    port: int = 5432
    user: str
    password: str
    database: str


class MongoConfig(BaseModel):
    """MongoDB connection configuration."""
    uri: str
    database: str


class PoolConfig(BaseModel):
    """Connection pool configuration for PostgreSQL."""
    min_connections: int = 1
    max_connections: int = 5
    connection_timeout: int = 30


class MongoPoolConfig(BaseModel):
    """Connection configuration for MongoDB."""
    server_selection_timeout: int = 5000
    connect_timeout: int = 10000
    socket_timeout: int = 60000


# SQL identifier validation
_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def validate_identifier(name: str, label: str = "identifier") -> str:
    """Validate a SQL identifier (schema name, table name) against injection.

    Only allows standard PostgreSQL identifiers: letters, digits, underscores,
    starting with a letter or underscore.

    Args:
        name: The identifier to validate
        label: Human-readable label for error messages

    Returns:
        The validated identifier (unchanged)

    Raises:
        ValueError: If the identifier contains unsafe characters
    """
    if not name or not _IDENTIFIER_RE.match(name):
        raise ValueError(
            f"Invalid {label}: '{name}'. "
            f"Only letters, digits, and underscores are allowed, "
            f"starting with a letter or underscore."
        )
    return name


# ---------------------------------------------------------------------------
# SQL read-only validation
# ---------------------------------------------------------------------------

# Write keywords blocked in SQL queries (word-boundary match to avoid
# false positives on column names like created_on, updated_by, is_deleted)
_WRITE_KEYWORDS = ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE")


def validate_read_only_sql(sql: str) -> tuple[bool, str]:
    """Validate that a SQL statement is read-only.

    Allows SELECT and WITH...SELECT (CTEs). Blocks all write operations.
    Strips leading SQL comments before validation.

    Args:
        sql: The SQL statement to validate

    Returns:
        Tuple of (is_valid, error_message_or_cleaned_sql).
        If valid: (True, stripped_sql)
        If invalid: (False, error_message)
    """
    sql_stripped = sql.strip()
    if not sql_stripped:
        return False, "Empty query"

    # Strip leading SQL comments for validation
    sql_for_validation = sql_stripped
    while sql_for_validation.lstrip().startswith("--"):
        parts = sql_for_validation.lstrip().split("\n", 1)
        if len(parts) == 1:
            sql_for_validation = ""
            break
        sql_for_validation = parts[1]
    while sql_for_validation.lstrip().startswith("/*"):
        end = sql_for_validation.find("*/")
        if end == -1:
            break
        sql_for_validation = sql_for_validation[end + 2:]

    sql_upper = sql_for_validation.strip().upper()

    if not sql_upper:
        return False, "Query contains only comments"

    # Block multi-statement queries — semicolons allow write operations
    # after a valid SELECT (psycopg2 executes all statements in one call)
    if ";" in sql_stripped:
        return False, (
            "Semicolons are not allowed. "
            "Only single SELECT statements are permitted."
        )

    # Check for write keywords (word-boundary match to avoid false positives
    # on column names like created_at, updated_by, is_deleted)
    if any(re.search(rf'\b{kw}\b', sql_upper) for kw in _WRITE_KEYWORDS):
        return False, "Query contains write operations. Only read-only queries are allowed."

    if sql_upper.startswith("SELECT") or sql_upper.startswith("WITH"):
        return True, sql_stripped
    else:
        return False, (
            "Only SELECT queries are allowed for safety. "
            "Use direct database tools for write operations."
        )


# ---------------------------------------------------------------------------
# Aliases (loaded from environment variables)
# ---------------------------------------------------------------------------

def _load_aliases(env_var: str) -> dict[str, str]:
    """Load alias mappings from an environment variable.

    Format: KEY1:VALUE1,KEY2:VALUE2
    Example: MDB_CLIENT_ALIASES=MY-APP:MY_APP,OLD-NAME:NEW_NAME
    """
    raw = os.getenv(env_var, "")
    if not raw:
        return {}
    aliases = {}
    for pair in raw.split(","):
        parts = pair.strip().split(":", 1)
        if len(parts) == 2:
            aliases[parts[0].strip().upper()] = parts[1].strip().upper()
    return aliases


CLIENT_ALIASES = _load_aliases("MDB_CLIENT_ALIASES")
ENVIRONMENT_ALIASES = _load_aliases("MDB_ENV_ALIASES")


def normalize_client(client: str) -> str:
    """Normalize client name to standard format."""
    client_upper = client.upper().replace("-", "_")
    return CLIENT_ALIASES.get(client.upper(), client_upper)


def normalize_environment(environment: str) -> str:
    """Normalize environment name to standard format."""
    env_upper = environment.upper()
    return ENVIRONMENT_ALIASES.get(env_upper, env_upper)


# ---------------------------------------------------------------------------
# Database config loading
# ---------------------------------------------------------------------------

def get_db_config(client: str, environment: str) -> Optional[DatabaseConfig]:
    """Load PostgreSQL database config from environment variables.

    Environment variable naming convention:
        MDB_PG_{CLIENT}__{ENV}_{FIELD}

    Example:
        MDB_PG_ACME__PROD_HOST=db.example.com
        MDB_PG_ACME__PROD_PORT=5432
        MDB_PG_ACME__PROD_USER=readonly
        MDB_PG_ACME__PROD_PASSWORD=secret
        MDB_PG_ACME__PROD_DATABASE=acme_db
    """
    client = normalize_client(client)
    environment = normalize_environment(environment)

    prefix = f"MDB_PG_{client}__{environment}"

    host = os.getenv(f"{prefix}_HOST")
    if not host:
        return None

    user = os.getenv(f"{prefix}_USER")
    password = os.getenv(f"{prefix}_PASSWORD")
    database = os.getenv(f"{prefix}_DATABASE")

    if not all([user, password, database]):
        return None

    return DatabaseConfig(
        host=host,
        port=int(os.getenv(f"{prefix}_PORT", "5432")),
        user=user,
        password=password,
        database=database,
    )


def get_mongo_config(client: str, environment: str) -> Optional[MongoConfig]:
    """Load MongoDB config from environment variables.

    Environment variable naming convention:
        MDB_MONGO_{CLIENT}__{ENV}_URI

    Example:
        MDB_MONGO_ACME__PROD_URI=mongodb+srv://user:pass@cluster.mongodb.net/acme_db

    The database name is extracted from the URI path or defaults to the
    client name in lowercase.
    """
    client = normalize_client(client)
    environment = normalize_environment(environment)

    env_var = f"MDB_MONGO_{client}__{environment}_URI"
    uri = os.getenv(env_var)

    if not uri:
        return None

    database = _extract_database_from_uri(uri) or client.lower()

    return MongoConfig(
        uri=uri,
        database=database,
    )


def _extract_database_from_uri(uri: str) -> Optional[str]:
    """Extract database name from MongoDB URI.

    Handles both standard mongodb:// and mongodb+srv:// URIs.
    """
    try:
        parsed = urlparse(uri)
        if parsed.path and parsed.path != "/":
            db_name = parsed.path.lstrip("/").split("?")[0]
            if db_name:
                return db_name
    except Exception:
        pass

    match = re.search(r"mongodb(?:\+srv)?://[^/]+/([^?]+)", uri)
    if match:
        return match.group(1)

    return None


# ---------------------------------------------------------------------------
# Pool / connection config
# ---------------------------------------------------------------------------

def get_pool_config() -> PoolConfig:
    """Load PostgreSQL pool configuration from environment variables."""
    return PoolConfig(
        min_connections=int(os.getenv("MDB_PG_POOL_MIN", "1")),
        max_connections=int(os.getenv("MDB_PG_POOL_MAX", "5")),
        connection_timeout=int(os.getenv("MDB_PG_POOL_TIMEOUT", "30")),
    )


def get_mongo_pool_config() -> MongoPoolConfig:
    """Load MongoDB connection configuration from environment variables."""
    return MongoPoolConfig(
        server_selection_timeout=int(
            os.getenv("MDB_MONGO_SERVER_SELECTION_TIMEOUT", "5000")),
        connect_timeout=int(os.getenv("MDB_MONGO_CONNECT_TIMEOUT", "10000")),
        socket_timeout=int(os.getenv("MDB_MONGO_SOCKET_TIMEOUT", "60000")),
    )


# ---------------------------------------------------------------------------
# Dynamic database discovery
# ---------------------------------------------------------------------------

# Regex patterns for discovering configured databases from env vars.
# The double-underscore (__) separates CLIENT from ENVIRONMENT.
_PG_PATTERN = re.compile(
    r"^MDB_PG_([A-Z0-9_]+)__([A-Z0-9_]+)_(HOST|PORT|USER|PASSWORD|DATABASE)$"
)
_MONGO_PATTERN = re.compile(
    r"^MDB_MONGO_([A-Z0-9_]+)__([A-Z0-9_]+)_URI$"
)


def discover_configured_databases() -> tuple[list[dict], list[dict]]:
    """Scan environment variables to discover all configured database connections.

    Returns:
        Tuple of (postgresql_databases, mongodb_databases) where each is a list
        of dicts with client, environment, type, and connection info.
    """
    pg_seen: dict[tuple[str, str], set[str]] = {}
    mongo_list = []

    for key in os.environ:
        m = _PG_PATTERN.match(key)
        if m:
            client, env, field = m.group(1), m.group(2), m.group(3)
            pg_seen.setdefault((client, env), set()).add(field)
            continue
        m = _MONGO_PATTERN.match(key)
        if m:
            client, env = m.group(1), m.group(2)
            mongo_list.append({
                "client": client,
                "environment": env,
                "type": "mongodb",
            })

    pg_list = []
    for (client, env), fields in sorted(pg_seen.items()):
        if "HOST" in fields:
            config = get_db_config(client, env)
            if config:
                pg_list.append({
                    "client": client,
                    "environment": env,
                    "type": "postgresql",
                    "host": config.host,
                    "database": config.database,
                })

    return pg_list, mongo_list


def _enrich_mongo_entries(mongo: list[dict]) -> list[dict]:
    """Add host and database info to discovered MongoDB entries."""
    for entry in mongo:
        config = get_mongo_config(entry["client"], entry["environment"])
        if config:
            try:
                parsed = urlparse(config.uri)
                entry["host"] = parsed.hostname or "unknown"
            except Exception:
                entry["host"] = "unknown"
            entry["database"] = config.database
    return mongo


def list_configured_databases() -> list[dict]:
    """List all configured PostgreSQL database connections."""
    pg, _ = discover_configured_databases()
    return pg


def list_configured_mongo_databases() -> list[dict]:
    """List all configured MongoDB connections."""
    _, mongo = discover_configured_databases()
    return _enrich_mongo_entries(mongo)


def list_all_configured_databases() -> list[dict]:
    """List all configured database connections (PostgreSQL and MongoDB)."""
    pg, mongo = discover_configured_databases()
    return pg + _enrich_mongo_entries(mongo)
