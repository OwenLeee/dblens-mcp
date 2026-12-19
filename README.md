# DBLens MCP

Read-only [MCP](https://modelcontextprotocol.io/) server that gives AI agents safe query access to **PostgreSQL** and **MongoDB**.

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![MCP](https://img.shields.io/badge/MCP-compatible-purple.svg)](https://modelcontextprotocol.io/)

## Why it exists

Coding agents (Claude Code, Cursor, Windsurf, …) are far more useful when they can look at real data while debugging, but handing them raw database credentials is risky. DBLens sits between the agent and your databases: one server exposes many PostgreSQL and MongoDB connections across clients and environments, discovered from environment variables, the PostgreSQL query path rejects anything that isn't a single read-only `SELECT`, and MongoDB aggregations reject the `$out` and `$merge` write stages.

## Quick start

```bash
git clone https://github.com/OwenLeee/dblens-mcp.git
cd dblens-mcp
pip3 install -e .

cp .env.example .env      # add your database credentials
python3 -m dblens_mcp.server   # or: dblens-mcp
# → serving SSE on http://localhost:8767
```

Or with Docker:

```bash
cp .env.example .env
docker compose up -d --build
```

Point your MCP client at it, e.g. Claude Code's `.mcp.json`:

```json
{
  "mcpServers": {
    "dblens-mcp": {
      "type": "sse",
      "url": "http://localhost:8767/sse"
    }
  }
}
```

`MCP_HOST`, `MCP_PORT` and `MCP_TRANSPORT` (default `sse`) control how the server listens.

### Configuring databases

Connections are discovered at startup from env vars; add a variable and restart, no code changes. A double underscore separates client from environment, so both may contain single underscores:

```bash
# PostgreSQL: MDB_PG_{CLIENT}__{ENV}_{HOST|PORT|USER|PASSWORD|DATABASE}
MDB_PG_ACME__PROD_HOST=db.example.com
MDB_PG_ACME__PROD_PORT=5432
MDB_PG_ACME__PROD_USER=readonly
MDB_PG_ACME__PROD_PASSWORD=secret
MDB_PG_ACME__PROD_DATABASE=acme_production

# MongoDB: MDB_MONGO_{CLIENT}__{ENV}_URI
MDB_MONGO_ACME__PROD_URI=mongodb+srv://user:pass@cluster.mongodb.net/acme_prod
```

Pool sizes, timeouts and optional client/environment aliases (`MDB_CLIENT_ALIASES`, `MDB_ENV_ALIASES`) are documented in [`.env.example`](.env.example).

## How it works

```
MCP client ──► server.py (16 tools, input validation)
                 ├─► pool_manager.py   PostgreSQL ThreadedConnectionPool, health-checked
                 ├─► mongo_manager.py  lazy, reused MongoClient per client/env
                 └─► schema_cache.py   per-client JSON schema cache, 24h TTL
               config.py: env-var discovery, Pydantic models, aliases
```

**Read-only enforcement (PostgreSQL).** The `query` tool only accepts statements starting with `SELECT` or `WITH`. It rejects any semicolon (no stacked statements), and blocks `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE` and `TRUNCATE` anywhere in the query, CTEs included. Keywords are matched on word boundaries so columns like `created_at` or `is_deleted` still work. Leading `--` and `/* */` comments are stripped before the check. Every connection sets a 60-second `statement_timeout`.

**Injection-safe introspection.** Schema and table names are validated against `[a-zA-Z_][a-zA-Z0-9_]*`, and `LIKE` filters are passed as bound parameters.

**Read-only enforcement (MongoDB).** The tools only issue `find`, `aggregate`, collection stats and sampling-based schema inference. `mongo_aggregate` rejects any pipeline containing the write stages `$out` or `$merge` at any depth, including inside `$facet`, `$lookup` and `$unionWith` sub-pipelines. As defense in depth, still connect with a read-only database user; that is good practice for PostgreSQL too.

**Tools.** PostgreSQL: `query`, `get_tables`, `get_table_schema`, `get_relationships`, `refresh_schema`, `test_connection`, `list_databases`, `list_connections`, `disconnect`. MongoDB: `mongo_query`, `mongo_aggregate`, `mongo_list_collections`, `mongo_get_schema`, `mongo_test_connection`, `mongo_list_connections`, `mongo_disconnect`.

## Development

```bash
pip3 install -e ".[dev]"
pytest            # fully mocked, no database needed
ruff check src/ && black --check src/
```

## Status

v1.0, actively maintained. The tool surface is stable.

## License

[MIT](LICENSE)
