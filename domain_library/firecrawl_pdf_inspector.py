"""Bounded adapter for the pinned local Firecrawl PDF Inspector sidecar."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

PDF_INSPECTOR_REVISION = "20f24d1f8d4ade4f76224ef7c930c83f4423390a"
LOPDF_REVISION = "7a05512d831415b1f2b1ce522391d6beab8a1284"
PDF_INSPECTOR_SCAN_STRATEGY = "full"
SCHEMA_VERSION = 1
MAX_SIDECAR_JSON_BYTES = 64 * 1024 * 1024
_ROUTING_CAUSES = ("full_scan_detection", "page_quality", "image_xobject")


class FirecrawlInspectorError(RuntimeError):
    """The local sidecar did not meet its versioned inspection contract."""


def pdf_inspector_router_binary(wiki: Path) -> Path:
    """Return the expected release executable in the operated wiki."""
    name = "pdf-inspector-router.exe" if os.name == "nt" else "pdf-inspector-router"
    return wiki / "_meta" / "pdf-inspector-router" / "target" / "release" / name


def inspect_pdf(
    archived_pdf: Path,
    *,
    wiki: Path | None = None,
    binary: Path | None = None,
    timeout_seconds: float = 120.0,
    max_json_bytes: int = MAX_SIDECAR_JSON_BYTES,
) -> dict[str, Any]:
    """Inspect and validate with the wiki's release sidecar or an explicit binary."""
    if not archived_pdf.is_file():
        raise FirecrawlInspectorError(f"archived PDF not found: {archived_pdf}")
    if binary is None:
        if wiki is None:
            raise ValueError("wiki is required when no pdf-inspector-router binary is supplied")
        binary = pdf_inspector_router_binary(wiki)
    if not binary.is_file():
        raise FirecrawlInspectorError(f"pdf-inspector-router release binary not found: {binary}")
    if timeout_seconds <= 0 or max_json_bytes <= 0:
        raise ValueError("sidecar timeout and JSON limit must be positive")

    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            proc = subprocess.run(
                [str(binary), str(archived_pdf)],
                stdout=stdout,
                stderr=stderr,
                check=False,
                timeout=timeout_seconds,
            )
        except subprocess.TimeoutExpired as exc:
            raise FirecrawlInspectorError("pdf-inspector-router timed out") from exc
        except OSError as exc:
            raise FirecrawlInspectorError(f"pdf-inspector-router could not start: {exc}") from exc

        stdout.seek(0, 2)
        if stdout.tell() > max_json_bytes:
            raise FirecrawlInspectorError("pdf-inspector-router JSON exceeds configured limit")
        stdout.seek(0)
        payload = stdout.read()
        stderr.seek(0)
        error_text = stderr.read(4096).decode("utf-8", errors="replace").strip()

    if proc.returncode != 0:
        detail = f": {error_text}" if error_text else ""
        raise FirecrawlInspectorError(f"pdf-inspector-router failed with exit code {proc.returncode}{detail}")
    return decode_inspection_json(payload)


def decode_inspection_json(payload: str | bytes) -> dict[str, Any]:
    """Decode and fail-closed validate the sidecar's single JSON document."""
    try:
        data = json.loads(payload)
    except (TypeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise FirecrawlInspectorError("pdf-inspector-router emitted malformed JSON") from exc
    if not isinstance(data, dict):
        raise FirecrawlInspectorError("pdf-inspector-router JSON must be an object")
    return validate_inspection(data)


def validate_inspection(data: dict[str, Any]) -> dict[str, Any]:
    """Fail-closed validate already-decoded sidecar output."""
    _require_exact(data, "schema_version", SCHEMA_VERSION)
    _require_exact(data, "pdf_inspector_revision", PDF_INSPECTOR_REVISION)
    _require_exact(data, "lopdf_revision", LOPDF_REVISION)
    _require_exact(data, "scan_strategy", PDF_INSPECTOR_SCAN_STRATEGY)
    page_count = _require_nonnegative_int(data, "page_count")
    if _require_nonnegative_int(data, "pages_sampled") != page_count:
        raise FirecrawlInspectorError("pdf-inspector-router full scan count is incomplete")

    pages_needing_ocr = _require_page_ids(data, "pages_needing_ocr", page_count)
    image_xobject_pages = _require_page_ids(data, "image_xobject_pages", page_count)
    layout_pages = _require_layout_pages(data, page_count)
    pages = data.get("pages")
    if not isinstance(pages, list) or len(pages) != page_count:
        raise FirecrawlInspectorError("pdf-inspector-router pages do not cover the document")

    for expected_page, record in enumerate(pages):
        if not isinstance(record, dict):
            raise FirecrawlInspectorError("pdf-inspector-router page record must be an object")
        if _require_nonnegative_int(record, "page") != expected_page:
            raise FirecrawlInspectorError("pdf-inspector-router page records must be ordered 0-indexed")
        markdown = record.get("markdown")
        if not isinstance(markdown, str):
            raise FirecrawlInspectorError("pdf-inspector-router page markdown must be text")
        needs_ocr = record.get("needs_ocr")
        if not isinstance(needs_ocr, bool):
            raise FirecrawlInspectorError("pdf-inspector-router page needs_ocr must be boolean")
        routing_causes = record.get("routing_causes")
        if not isinstance(routing_causes, list) or any(cause not in _ROUTING_CAUSES for cause in routing_causes):
            raise FirecrawlInspectorError("pdf-inspector-router page routing causes are invalid")
        if len(set(routing_causes)) != len(routing_causes):
            raise FirecrawlInspectorError("pdf-inspector-router page routing causes are duplicated")

        source_page = expected_page + 1
        expected_causes: list[str] = []
        if source_page in pages_needing_ocr:
            expected_causes.append("full_scan_detection")
        if needs_ocr or not markdown.strip():
            expected_causes.append("page_quality")
        if source_page in image_xobject_pages:
            expected_causes.append("image_xobject")
        if routing_causes != expected_causes:
            raise FirecrawlInspectorError("pdf-inspector-router page routing causes disagree with diagnostics")

    data["pages_needing_ocr"] = pages_needing_ocr
    data["image_xobject_pages"] = image_xobject_pages
    data["layout_pages"] = layout_pages
    return data


def _require_exact(data: dict[str, Any], key: str, expected: Any) -> None:
    value = data.get(key)
    if type(value) is not type(expected) or value != expected:
        raise FirecrawlInspectorError(f"pdf-inspector-router {key} does not match the pinned contract")


def _require_nonnegative_int(data: dict[str, Any], key: str) -> int:
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise FirecrawlInspectorError(f"pdf-inspector-router {key} must be a non-negative integer")
    return value


def _require_page_ids(data: dict[str, Any], key: str, page_count: int) -> list[int]:
    values = data.get(key)
    if not isinstance(values, list):
        raise FirecrawlInspectorError(f"pdf-inspector-router {key} must be a list")
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 or value > page_count for value in values):
        raise FirecrawlInspectorError(f"pdf-inspector-router {key} must contain 1-indexed page IDs")
    if values != sorted(set(values)):
        raise FirecrawlInspectorError(f"pdf-inspector-router {key} must be ordered without duplicates")
    return values


def _require_layout_pages(data: dict[str, Any], page_count: int) -> dict[str, list[int]]:
    layout_pages = data.get("layout_pages")
    if not isinstance(layout_pages, dict):
        raise FirecrawlInspectorError("pdf-inspector-router layout_pages must be an object")
    return {
        "tables": _require_page_ids(layout_pages, "tables", page_count),
        "columns": _require_page_ids(layout_pages, "columns", page_count),
    }
