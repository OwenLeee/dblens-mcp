"""Tests for SQL validation logic — read-only enforcement."""

import pytest

from multi_db_mcp.config import validate_read_only_sql


class TestValidateReadOnlySql:
    """Test the SQL validation function that enforces read-only queries."""

    # --- Allowed queries ---

    def test_simple_select(self):
        valid, result = validate_read_only_sql("SELECT * FROM users")
        assert valid is True
        assert "SELECT" in result

    def test_select_with_leading_spaces(self):
        valid, _ = validate_read_only_sql("  SELECT 1")
        assert valid is True

    def test_select_lowercase(self):
        valid, _ = validate_read_only_sql("select * from users")
        assert valid is True

    def test_cte_select(self):
        sql = "WITH cte AS (SELECT id FROM users) SELECT * FROM cte"
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    def test_nested_cte(self):
        sql = (
            "WITH a AS (SELECT 1 AS x), "
            "b AS (SELECT x FROM a) "
            "SELECT * FROM b"
        )
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    # --- Comment stripping ---

    def test_single_line_comment(self):
        sql = "-- this is a comment\nSELECT 1"
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    def test_block_comment(self):
        sql = "/* block comment */ SELECT 1"
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    def test_multiple_comments(self):
        sql = "-- comment 1\n-- comment 2\nSELECT 1"
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    # --- Write keyword false-positive avoidance ---

    def test_column_name_created(self):
        """Column names containing write keywords should NOT trigger block."""
        sql = "SELECT created_at, updated_by, is_deleted FROM users"
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    def test_cte_with_column_names(self):
        """CTE with column names containing write keywords should be allowed."""
        sql = (
            "WITH x AS (SELECT created_at, updated_on, deleted_flag FROM t) "
            "SELECT * FROM x"
        )
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    def test_table_alias_update(self):
        """Table alias that looks like write keyword in a compound word."""
        sql = "SELECT u.created_at FROM users u WHERE u.is_deleted = false"
        valid, _ = validate_read_only_sql(sql)
        assert valid is True

    # --- Blocked queries ---

    def test_insert_blocked(self):
        valid, error = validate_read_only_sql("INSERT INTO users VALUES (1)")
        assert valid is False
        assert "write" in error.lower()

    def test_update_blocked(self):
        valid, error = validate_read_only_sql("UPDATE users SET name = 'x'")
        assert valid is False

    def test_delete_blocked(self):
        valid, error = validate_read_only_sql("DELETE FROM users")
        assert valid is False

    def test_drop_blocked(self):
        valid, error = validate_read_only_sql("DROP TABLE users")
        assert valid is False

    def test_alter_blocked(self):
        valid, error = validate_read_only_sql("ALTER TABLE users ADD COLUMN x int")
        assert valid is False

    def test_create_blocked(self):
        valid, error = validate_read_only_sql("CREATE TABLE users (id int)")
        assert valid is False

    def test_truncate_blocked(self):
        valid, error = validate_read_only_sql("TRUNCATE users")
        assert valid is False

    def test_cte_with_insert_blocked(self):
        sql = (
            "WITH cte AS (SELECT 1) "
            "INSERT INTO users SELECT * FROM cte"
        )
        valid, error = validate_read_only_sql(sql)
        assert valid is False
        assert "write" in error.lower()

    def test_cte_with_delete_blocked(self):
        sql = "WITH cte AS (SELECT 1) DELETE FROM users WHERE id IN (SELECT * FROM cte)"
        valid, error = validate_read_only_sql(sql)
        assert valid is False

    # --- Multi-statement injection (semicolon) ---

    def test_semicolon_select_then_drop(self):
        valid, error = validate_read_only_sql("SELECT 1; DROP TABLE users")
        assert valid is False
        assert "Semicolon" in error

    def test_semicolon_select_then_delete(self):
        valid, error = validate_read_only_sql("SELECT 1; DELETE FROM users")
        assert valid is False

    def test_semicolon_select_then_insert(self):
        valid, error = validate_read_only_sql("SELECT 1; INSERT INTO users VALUES (1)")
        assert valid is False

    def test_semicolon_trailing(self):
        """Even a trailing semicolon is blocked — no legitimate need for it."""
        valid, error = validate_read_only_sql("SELECT 1;")
        assert valid is False

    # --- Edge cases ---

    def test_empty_query(self):
        valid, error = validate_read_only_sql("")
        assert valid is False
        assert "Empty" in error

    def test_whitespace_only(self):
        valid, error = validate_read_only_sql("   ")
        assert valid is False

    def test_only_comments(self):
        valid, error = validate_read_only_sql("-- just a comment\n")
        assert valid is False

    def test_returns_stripped_sql(self):
        """Should return the stripped (but original) SQL when valid."""
        sql = "  SELECT 1  "
        valid, result = validate_read_only_sql(sql)
        assert valid is True
        assert result == "SELECT 1"
