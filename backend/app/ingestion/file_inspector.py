"""File validation, SHA-256 hashing, and workbook metadata inspection."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import openpyxl

from .exceptions import FileInspectionError

SUPPORTED_EXTENSIONS = {".xlsx", ".xlsm", ".csv"}


@dataclass(frozen=True)
class FileInspectionResult:
    """Metadata and structural inventory produced before reading workbook contents."""

    file_path: Path
    filename: str
    extension: str
    size_bytes: int
    sha256_hash: str
    sheet_names: list[str]
    sheet_dimensions: dict[str, tuple[int, int]]
    workbook_variant: str


def compute_sha256(file_path: Path) -> str:
    """Compute hex SHA-256 digest of a file in streaming chunks."""
    digest = hashlib.sha256()
    with file_path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_file(path: str | Path) -> FileInspectionResult:
    """Inspect a candidate workbook/CSV file without mutating its contents."""
    file_path = Path(path).resolve()
    if not file_path.exists():
        raise FileInspectionError(f"Source file not found: {file_path}")
    if not file_path.is_file():
        raise FileInspectionError(f"Source path is not a regular file: {file_path}")

    ext = file_path.suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise FileInspectionError(
            f"Unsupported file extension '{ext}'. Supported: {sorted(SUPPORTED_EXTENSIONS)}"
        )

    size_bytes = file_path.stat().st_size
    if size_bytes == 0:
        raise FileInspectionError(f"Source file is empty: {file_path}")

    sha256_hash = compute_sha256(file_path)

    if ext == ".csv":
        return FileInspectionResult(
            file_path=file_path,
            filename=file_path.name,
            extension=ext,
            size_bytes=size_bytes,
            sha256_hash=sha256_hash,
            sheet_names=[file_path.stem],
            sheet_dimensions={file_path.stem: (0, 0)},
            workbook_variant="csv_single_sheet",
        )

    try:
        wb = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    except Exception as exc:  # pragma: no cover - openpyxl raises varied zip/xml errors
        raise FileInspectionError(f"Unable to open Excel workbook '{file_path}': {exc}") from exc

    try:
        sheet_names = list(wb.sheetnames)
        if not sheet_names:
            raise FileInspectionError(f"Workbook contains no worksheets: {file_path}")

        dimensions: dict[str, tuple[int, int]] = {}
        for name in sheet_names:
            ws = wb[name]
            dimensions[name] = (ws.max_row or 0, ws.max_column or 0)
    finally:
        wb.close()

    variant = (
        "cleaned_v2"
        if "Data_Quality_Report" in sheet_names and "Cleaning_Log" in sheet_names
        else "raw_or_standard"
    )
    return FileInspectionResult(
        file_path=file_path,
        filename=file_path.name,
        extension=ext,
        size_bytes=size_bytes,
        sha256_hash=sha256_hash,
        sheet_names=sheet_names,
        sheet_dimensions=dimensions,
        workbook_variant=variant,
    )
