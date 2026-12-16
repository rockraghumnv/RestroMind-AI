"""Custom exception hierarchy for the RestroMind AI ingestion pipeline."""

from __future__ import annotations


class IngestionError(Exception):
    """Base exception for all workbook ingestion errors."""


class FileInspectionError(IngestionError):
    """Raised when the source file is missing, unreadable, empty, or unsupported."""


class WorkbookStructureError(IngestionError):
    """Raised when expected sheets or required columns are missing or malformed."""


class ValidationFailedError(IngestionError):
    """Raised when validation fails under strict rejection policy."""


class ReconciliationError(IngestionError):
    """Raised when financial reconciliation checks fail under strict policy."""


class DuplicateBatchError(IngestionError):
    """Raised when the same file hash was already successfully ingested for a tenant."""


class ApprovalRequiredError(IngestionError):
    """Raised when import mode is invoked without explicit approval."""


class DatabaseIngestionError(IngestionError):
    """Raised when transactional persistence or post-import verification fails."""
