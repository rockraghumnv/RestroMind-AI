"""Local in-memory cache keyed by `schema_version` for free-tier context preparation.

Strict constraints:
- Stores ONLY schema/structural metadata and deterministic context payloads derived from
  SchemaCatalog + Stage 1 retrieval rules.
- Automatically invalidates all prior entries when `schema_version` changes.
- NEVER caches tenant database rows, query results, or LLM SQL responses across tenants.
- Zero external paid dependencies (no Redis or Gemini explicit context caching).
"""

from __future__ import annotations

from collections import OrderedDict
from threading import Lock
from typing import Any


class SchemaVersionLocalCache:
    """Thread-safe bounded LRU cache partitioned cleanly by `schema_version`."""

    def __init__(self, *, max_entries: int = 256) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        self._max_entries = max_entries
        self._lock = Lock()
        self._active_version: str | None = None
        self._store: OrderedDict[tuple[str, str], Any] = OrderedDict()
        self.hits = 0
        self.misses = 0

    def invalidate_on_version_change(self, schema_version: str) -> bool:
        """Clear stale entries if `schema_version` changed; returns True if cleared."""
        with self._lock:
            if self._active_version is not None and self._active_version != schema_version:
                self._store.clear()
                self._active_version = schema_version
                return True
            self._active_version = schema_version
            return False

    def get(self, schema_version: str, key: str) -> Any | None:
        """Retrieve a cached entry strictly matching `schema_version`."""
        with self._lock:
            if self._active_version != schema_version:
                self.misses += 1
                return None
            full_key = (schema_version, key)
            if full_key not in self._store:
                self.misses += 1
                return None
            self._store.move_to_end(full_key)
            self.hits += 1
            return self._store[full_key]

    def set(self, schema_version: str, key: str, value: Any) -> None:
        """Store an entry under `(schema_version, key)`, evicting oldest if over capacity."""
        with self._lock:
            if self._active_version is not None and self._active_version != schema_version:
                self._store.clear()
            self._active_version = schema_version
            full_key = (schema_version, key)
            self._store[full_key] = value
            self._store.move_to_end(full_key)
            while len(self._store) > self._max_entries:
                self._store.popitem(last=False)

    def clear(self) -> None:
        """Drop all cached entries."""
        with self._lock:
            self._store.clear()
            self._active_version = None

    def stats(self) -> dict[str, Any]:
        """Return non-sensitive cache diagnostics."""
        with self._lock:
            return {
                "active_schema_version": self._active_version,
                "entries": len(self._store),
                "max_entries": self._max_entries,
                "hits": self.hits,
                "misses": self.misses,
            }
