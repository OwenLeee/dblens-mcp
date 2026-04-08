# Multi-DB MCP Server

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-compatible-purple.svg)](https://modelcontextprotocol.io/)

A production-ready [MCP (Model Context Protocol)](https://modelcontextprotocol.io/) server that gives AI agents read-only access to **PostgreSQL** and **MongoDB** databases through a unified interface.

## Why This Exists

AI coding agents (Claude Code, Cursor, Windsurf, etc.) need database access for debugging, investigation, and data analysis. Giving them raw database credentials is risky. This server provides:

- **Safe, read-only access** — write operations are blocked at the query validation layer
- **Multi-tenant support** — serve multiple clients and environments from a single server
- **Zero-config discovery** — databases are auto-discovered from environment variables
- **Production patterns** — connection pooling, schema caching, health validation

## Features

- **Dual database support** — PostgreSQL + MongoDB through one MCP interface (16 tools)
- **Dynamic discovery** — no hardcoded client/environment lists; everything is discovered from env vars
- **Thread-safe PostgreSQL pooling** — `ThreadedConnectionPool` with automatic health validation and connection replacement
- **Lazy MongoDB clients** — clients are created on first use and reused; failed connections auto-reconnect
- **Read-only SQL enforcement** — blocks `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE` even inside CTEs, using word-boundary matching to avoid false positives on column names like `created_at`
- **SQL identifier validation** — schema and table names are validated against `[a-zA-Z_][a-zA-Z0-9_]*` to prevent injection
- **File-based schema caching** — 24-hour TTL, per-client JSON files, reduces repetitive introspection queries
- **Docker-ready** — includes `Dockerfile`, `docker-compose.yml`, and health checks

## Architecture

```
┌─────────────────────────────────────────────────┐
│              FastMCP Server                      │
│         server.py — 16 MCP tools                 │
│    (SQL validation, identifier checks)           │
├────────────────────┬────────────────────────────┤
│    PostgreSQL      │    MongoDB                  │
│  pool_manager.py   │  mongo_manager.py           │
│  ThreadedPool      │  Lazy MongoClient           │
│  health validation │  auto-reconnect             │
├────────────────────┴────────────────────────────┤
│                  config.py                       │
│   Dynamic env var discovery (regex scanning)     │
│   Pydantic models, alias resolution              │
├─────────────────────────────────────────────────┤
│               schema_cache.py                    │
│   File-based JSON cache, 24h TTL                 │
└─────────────────────────────────────────────────┘
```

**Data flow**: MCP tool call → `server.py` validates input → delegates to `pool_manager` or `mongo_manager` → returns results. Schema introspection results are cached by `schema_cache` to avoid redundant queries.

## Quick Start

### Option 1: pip install

```bash
# Clone and install
git clone https://github.com/yourusername/multi-db-mcp.git
cd multi-db-mcp
pip install -r requirements.txt
pip install -e .

# Configure databases
cp .env.example .env
# Edit .env with your database credentials

# Run
python -m multi_db_mcp.server
# Server starts on http://localhost:8765
```

### Option 2: Docker

```bash
cp .env.example .env
# Edit .env with your database credentials

docker compose up -d --build
# Server starts on http://localhost:8765

# View logs
docker logs multi-db-mcp --tail 50
```

## Configuration

### Environment Variable Convention

Databases are configured via environment variables with a structured naming pattern. The **double underscore** (`__`) separates client from environment, allowing both to contain single underscores without ambiguity.

```
PostgreSQL: MDB_PG_{CLIENT}__{ENV}_{FIELD}
MongoDB:    MDB_MONGO_{CLIENT}__{ENV}_URI
```

### PostgreSQL Example

```bash
# Simple client name
MDB_PG_ACME__PROD_HOST=db.example.com
MDB_PG_ACME__PROD_PORT=5432
MDB_PG_ACME__PROD_USER=readonly
MDB_PG_ACME__PROD_PASSWORD=secret
MDB_PG_ACME__PROD_DATABASE=acme_production

# Multi-word client name (underscores are fine!)
MDB_PG_MY_APP__QA_RPT_HOST=qa-rpt.example.com
MDB_PG_MY_APP__QA_RPT_PORT=5432
MDB_PG_MY_APP__QA_RPT_USER=readonly
MDB_PG_MY_APP__QA_RPT_PASSWORD=secret
MDB_PG_MY_APP__QA_RPT_DATABASE=myapp_qa_report
```

### MongoDB Example

```bash
MDB_MONGO_ACME__PROD_URI=mongodb+srv://user:pass@cluster.mongodb.net/acme_prod
MDB_MONGO_ACME__QA_URI=mongodb+srv://user:pass@cluster.mongodb.net/acme_qa
```

### Pool Settings

```bash
# PostgreSQL connection pool
MDB_PG_POOL_MIN=1          # Minimum connections per pool (default: 1)
MDB_PG_POOL_MAX=5          # Maximum connections per pool (default: 5)
MDB_PG_POOL_TIMEOUT=30     # Connection timeout in seconds (default: 30)

# MongoDB timeouts (milliseconds)
MDB_MONGO_SERVER_SELECTION_TIMEOUT=5000
MDB_MONGO_CONNECT_TIMEOUT=10000
MDB_MONGO_SOCKET_TIMEOUT=60000
```

### Aliases (Optional)

Define shorthand names for clients or environments:

```bash
MDB_CLIENT_ALIASES=MY-APP:MY_APP,OLD-NAME:NEW_NAME
MDB_ENV_ALIASES=SB:SANDBOX,PP:PREPROD
```

### Dynamic Discovery

The server automatically discovers all configured databases by scanning environment variables at startup. There are no hardcoded client or environment lists to maintain — just add env vars and restart.

## Available Tools

### PostgreSQL Tools (9)

| Tool | Description |
|------|-------------|
| `query` | Execute read-only SQL (`SELECT` / `WITH...SELECT`) |
| `list_connections` | List active connection pools |
| `list_databases` | List all discovered database connections |
| `disconnect` | Close a specific connection pool |
| `test_connection` | Test connectivity with database and version info |
| `get_tables` | List tables with optional `LIKE` pattern filtering |
| `get_table_schema` | Get columns, types, primary keys, and optionally indexes |
| `get_relationships` | Get foreign key relationships between tables |
| `refresh_schema` | Invalidate cached schema for a client |

### MongoDB Tools (7)

| Tool | Description |
|------|-------------|
| `mongo_query` | Execute find queries with filters, projection, sort, and pagination |
| `mongo_aggregate` | Run aggregation pipelines |
| `mongo_list_collections` | List collections with document counts and sizes |
| `mongo_get_schema` | Infer schema by sampling documents (field types and frequencies) |
| `mongo_test_connection` | Test connectivity with server version info |
| `mongo_list_connections` | List active MongoDB clients |
| `mongo_disconnect` | Close a specific MongoDB client |

## Security

### Read-Only Enforcement

The `query` tool enforces read-only access at the application layer:

- Only `SELECT` and `WITH...SELECT` (CTEs) are allowed
- Write keywords (`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`) are blocked
- Uses **word-boundary regex** matching to avoid false positives — column names like `created_at`, `updated_by`, or `is_deleted` won't trigger the block
- Leading SQL comments (`--` and `/* */`) are stripped before validation to prevent bypass

### SQL Identifier Validation

Schema and table names in introspection tools are validated against the pattern `[a-zA-Z_][a-zA-Z0-9_]*`. `LIKE` patterns use parameterized queries (`%s`). This prevents SQL injection in schema introspection endpoints.

### Connection Security

- All credentials are loaded from environment variables (never hardcoded)
- 60-second query timeout (`statement_timeout`) prevents runaway queries
- Connection health is validated before each query; unhealthy connections are replaced

## Development

### Prerequisites

```bash
pip install -r requirements.txt
pip install -e ".[dev]"
```

### Lint & Format

```bash
ruff check src/          # Lint
black src/ --check       # Format check
black src/               # Auto-format
```

### Run Tests

```bash
pytest tests/ -v
```

Tests use mocking — no external database connections required.

### Project Structure

```
src/multi_db_mcp/
├── server.py          # FastMCP tool definitions, SQL validation
├── config.py          # Env var discovery, Pydantic models, alias resolution
├── pool_manager.py    # PostgreSQL ThreadedConnectionPool with health checks
├── mongo_manager.py   # MongoDB lazy client manager with schema inference
└── schema_cache.py    # File-based JSON cache with 24h TTL
```

## Integration with Claude Code

Add to your Claude Code MCP settings (`.mcp.json` or settings):

```json
{
  "mcpServers": {
    "multi-db-mcp": {
      "type": "sse",
      "url": "http://localhost:8765/sse"
    }
  }
}
```

Or if running via Docker, use the container's exposed port:

```json
{
  "mcpServers": {
    "multi-db-mcp": {
      "type": "sse",
      "url": "http://host.docker.internal:8765/sse"
    }
  }
}
```

## License

[MIT](LICENSE)
