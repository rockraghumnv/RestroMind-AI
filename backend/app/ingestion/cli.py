"""CLI entrypoint for RestroMind AI Phase 1 ingestion pipeline."""

from __future__ import annotations

from .pipeline import main

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
