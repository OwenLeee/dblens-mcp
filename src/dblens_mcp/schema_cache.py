"""Persistent schema cache for PostgreSQL and MongoDB databases."""

import json
import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from .config import normalize_client, normalize_environment

logger = logging.getLogger(__name__)

# Default cache directory
DEFAULT_CACHE_DIR = Path(__file__).parent.parent.parent / "cache" / "schema"

# Cache TTL in hours
CACHE_TTL_HOURS = 24


class PersistentSchemaCache:
    """File-based schema cache for PostgreSQL tables and MongoDB collections.

    Stores schema information as JSON files with a 24-hour TTL.
    PostgreSQL cache files: {CLIENT}.json
    MongoDB cache files: {CLIENT}_mongo.json
    Cache key format: {ENV}:{table_or_collection}
    """

    def __init__(self, cache_dir: Path = None):
        self.cache_dir = cache_dir or DEFAULT_CACHE_DIR
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"Schema cache initialized at {self.cache_dir}")

    def _get_cache_file(self, client: str, db_type: str = "postgresql") -> Path:
        """Get the cache file path for a client and database type."""
        client = normalize_client(client)
        suffix = "_mongo" if db_type == "mongodb" else ""
        return self.cache_dir / f"{client}{suffix}.json"

    def _load_cache(self, client: str, db_type: str = "postgresql") -> Dict[str, Any]:
        """Load cache data from file."""
        cache_file = self._get_cache_file(client, db_type)
        if not cache_file.exists():
            return {}

        try:
            with open(cache_file, "r") as f:
                return json.load(f)
        except (json.JSONDecodeError, IOError) as e:
            logger.warning(f"Failed to load cache file {cache_file}: {e}")
            return {}

    def _save_cache(self, client: str, data: Dict[str, Any], db_type: str = "postgresql"):
        """Save cache data to file."""
        cache_file = self._get_cache_file(client, db_type)
        try:
            with open(cache_file, "w") as f:
                json.dump(data, f, indent=2, default=str)
        except IOError as e:
            logger.error(f"Failed to save cache file {cache_file}: {e}")

    def _get_cache_key(self, environment: str, table_or_collection: str) -> str:
        """Generate cache key for a table/collection."""
        environment = normalize_environment(environment)
        return f"{environment}:{table_or_collection}"

    def _is_expired(self, cached_at: str) -> bool:
        """Check if cached data has expired."""
        try:
            cached_time = datetime.fromisoformat(cached_at)
            return datetime.now() - cached_time > timedelta(hours=CACHE_TTL_HOURS)
        except (ValueError, TypeError):
            return True

    def get_table(
        self,
        client: str,
        environment: str,
        table_or_collection: str,
        db_type: str = "postgresql",
    ) -> Optional[Dict[str, Any]]:
        """Get cached schema for a PostgreSQL table or MongoDB collection.

        Returns:
            Cached schema data or None if not found/expired
        """
        cache = self._load_cache(client, db_type)
        key = self._get_cache_key(environment, table_or_collection)

        if key not in cache:
            return None

        entry = cache[key]

        if self._is_expired(entry.get("cached_at", "")):
            logger.debug(f"Cache expired for {key}")
            return None

        return entry.get("data")

    def set_table(
        self,
        client: str,
        environment: str,
        table_or_collection: str,
        data: Dict[str, Any],
        db_type: str = "postgresql",
    ):
        """Cache schema for a PostgreSQL table or MongoDB collection."""
        cache = self._load_cache(client, db_type)
        key = self._get_cache_key(environment, table_or_collection)

        cache[key] = {
            "data": data,
            "cached_at": datetime.now().isoformat(),
        }

        self._save_cache(client, cache, db_type)
        logger.debug(f"Cached {db_type} schema for {key}")

    def invalidate(
        self,
        client: str,
        environment: str = None,
        table_or_collection: str = None,
        db_type: str = None,
    ) -> bool:
        """Invalidate cached schema.

        Args:
            client: Client code
            environment: Optional environment to invalidate (all if None)
            table_or_collection: Optional specific table/collection (all if None)
            db_type: Optional database type (both if None)

        Returns:
            True if cache was invalidated, False if nothing was cached
        """
        db_types = [db_type] if db_type else ["postgresql", "mongodb"]
        invalidated = False

        for dt in db_types:
            cache_file = self._get_cache_file(client, dt)
            if not cache_file.exists():
                continue

            if environment is None and table_or_collection is None:
                try:
                    cache_file.unlink()
                    logger.info(f"Invalidated all {dt} cache for {client}")
                    invalidated = True
                except IOError as e:
                    logger.error(f"Failed to delete cache file: {e}")
            else:
                cache = self._load_cache(client, dt)
                keys_to_remove = []

                for key in cache.keys():
                    env_part, table_part = key.split(":", 1) if ":" in key else ("", key)

                    if environment and env_part != normalize_environment(environment):
                        continue
                    if table_or_collection and table_part != table_or_collection:
                        continue

                    keys_to_remove.append(key)

                for key in keys_to_remove:
                    del cache[key]
                    invalidated = True
                    logger.info(f"Invalidated {dt} cache for {key}")

                if keys_to_remove:
                    self._save_cache(client, cache, dt)

        return invalidated

    def get_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        stats = {
            "cache_dir": str(self.cache_dir),
            "ttl_hours": CACHE_TTL_HOURS,
            "clients": {},
        }

        for cache_file in self.cache_dir.glob("*.json"):
            filename = cache_file.stem
            if filename.endswith("_mongo"):
                client = filename[:-6]
                db_type = "mongodb"
            else:
                client = filename
                db_type = "postgresql"

            try:
                with open(cache_file, "r") as f:
                    cache = json.load(f)

                if client not in stats["clients"]:
                    stats["clients"][client] = {}

                stats["clients"][client][db_type] = {
                    "entries": len(cache),
                    "file_size": cache_file.stat().st_size,
                }
            except (json.JSONDecodeError, IOError):
                pass

        return stats

    def clear_all(self):
        """Clear all cached data."""
        for cache_file in self.cache_dir.glob("*.json"):
            try:
                cache_file.unlink()
                logger.info(f"Deleted cache file: {cache_file}")
            except IOError as e:
                logger.error(f"Failed to delete cache file {cache_file}: {e}")
