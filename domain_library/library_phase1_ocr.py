#!/usr/bin/env python3
"""Domain Library Phase 1/1.5 parser-aware PDF intake runner.

The default local Firecrawl PDF Inspector scans the complete source and routes
only unsafe pages to GLM-OCR. ``--parser glm-ocr`` preserves the legacy
whole-document GLM path, including crop materialization and Phase 1.5 gates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from domain_library.common import pipeline_parser
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from domain_library.firecrawl_pdf_inspector import PDF_INSPECTOR_SCAN_STRATEGY, inspect_pdf, validate_inspection

requests = None
PdfReader = None
PdfWriter = None


def load_runtime_dependencies(wiki: Path) -> None:
    global requests, PdfReader, PdfWriter
    try:
        import requests as requests_mod
    except ImportError:  # pragma: no cover - exercised by operator environment
        print("ERROR: requests is required for GLM-OCR crop download", file=sys.stderr)
        raise SystemExit(2)
    try:
        from pypdf import PdfReader as PdfReader_mod, PdfWriter as PdfWriter_mod
    except ImportError:  # pragma: no cover - exercised by operator environment
        print("ERROR: pypdf is required for Phase 1 PDF chunking. Install it before running Phase 1.", file=sys.stderr)
        raise SystemExit(2)
    requests = requests_mod
    PdfReader = PdfReader_mod
    PdfWriter = PdfWriter_mod

DEFAULT_MAX_BYTES = 45 * 1024 * 1024
DEFAULT_MAX_PAGES = 100
DEFAULT_MAX_ASSET_BYTES = 25 * 1024 * 1024
MAX_ASSET_REDIRECTS = 3
ASSET_HOST_SUFFIXES = ("bigmodel.cn", "bigmodel.com", "ufileos.com")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
IMAGE_URL_RE = re.compile(r"https?://[^\s\"'<>)]*", re.IGNORECASE)
IMAGE_LABELS = {"image", "chart", "seal", "figure"}

PDF_INSPECTOR_PARSER = "firecrawl-pdf-inspector"
GLM_OCR_PARSER = "glm-ocr"


from domain_library.common import (  # shared plumbing — audit T10
    extraction_root,
    gate_path,
    record_cost,
    rel,
    resolve_path,
    state_path,
    utc_now,
    validate_slug,
    write_gate,
    write_json,
)
from domain_library import common as pipeline_common

RUNNER = "library_phase1_ocr.py"


def write_state(wiki: Path, slug: str, status: str, current_phase: str, completed: list[str], gates: dict[str, str]) -> None:
    pipeline_common.write_state(wiki, slug, status, current_phase, completed, gates, runner=RUNNER)



def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def result_text(result: dict[str, Any]) -> str:
    text = result.get("text")
    if isinstance(text, str) and text.strip():
        return text
    raw = result.get("result")
    if isinstance(raw, dict):
        md = raw.get("md_results") or raw.get("markdown")
        if isinstance(md, str) and md.strip():
            return md
    return ""


def ocr_usage(data: dict[str, Any]) -> tuple[int | None, int | None, str]:
    raw = data.get("result") if isinstance(data.get("result"), dict) else data
    usage = raw.get("usage") if isinstance(raw, dict) and isinstance(raw.get("usage"), dict) else {}
    tokens_in = usage.get("prompt_tokens", usage.get("input_tokens"))
    tokens_out = usage.get("completion_tokens", usage.get("output_tokens"))
    model = str(raw.get("model") or data.get("model") or "glm-ocr") if isinstance(raw, dict) else "glm-ocr"
    return (
        int(tokens_in) if isinstance(tokens_in, (int, float)) else None,
        int(tokens_out) if isinstance(tokens_out, (int, float)) else None,
        model,
    )


def layout_pages(result: dict[str, Any]) -> list[list[dict[str, Any]]]:
    details = result.get("layout_details")
    raw = result.get("result")
    if details is None and isinstance(raw, dict):
        details = raw.get("layout_details")
    if not isinstance(details, list) or not details:
        return []
    if isinstance(details[0], dict):
        return [details]  # one flat page/region list
    if isinstance(details[0], list):
        return [page for page in details if isinstance(page, list)]
    return []


def valid_ocr_result(path: Path) -> bool:
    if not path.exists() or path.stat().st_size < 100:
        return False
    try:
        data = load_json(path)
    except Exception:
        return False
    if not isinstance(data, dict) or data.get("ok") is not True:
        return False
    return bool(result_text(data).strip() or layout_pages(data))


def write_range(reader: PdfReader, start0: int, end0: int, path: Path) -> None:
    writer = PdfWriter()
    for page_idx in range(start0, end0):
        writer.add_page(reader.pages[page_idx])
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        writer.write(fh)


def write_bounded_pdf_range(
    reader: PdfReader,
    chunks_dir: Path,
    lo: int,
    hi: int,
    max_bytes: int,
    filename_prefix: str,
    oversize_label: str,
) -> tuple[int, Path]:
    """Write one source range, shrinking it with the established byte gate."""
    while True:
        out = chunks_dir / f"{filename_prefix}-{lo:04d}-{hi:04d}.pdf"
        if not out.exists() or out.stat().st_size == 0:
            write_range(reader, lo - 1, hi, out)
        if out.stat().st_size <= max_bytes or hi == lo:
            break
        out.unlink(missing_ok=True)
        hi = max(lo, lo + (hi - lo) // 2 - 1)
    if out.stat().st_size > max_bytes:
        raise RuntimeError(f"single-page {oversize_label} exceeds byte gate: {out} ({out.stat().st_size} bytes)")
    return hi, out


def make_chunks(reader: PdfReader, chunks_dir: Path, max_pages: int, max_bytes: int) -> list[tuple[int, int, int, Path]]:
    if max_pages < 1 or max_bytes < 1:
        raise ValueError("chunk limits must be positive")
    chunks: list[tuple[int, int, int, Path]] = []
    page_count = len(reader.pages)
    consumed = 0
    chunk_idx = 1
    while consumed < page_count:
        lo = consumed + 1
        hi = min(page_count, consumed + max_pages)
        hi, out = write_bounded_pdf_range(reader, chunks_dir, lo, hi, max_bytes, "book-pages", "chunk")
        chunks.append((chunk_idx, lo, hi, out))
        chunk_idx += 1
        consumed = hi
    return chunks


def is_image_url(value: str) -> bool:
    if not isinstance(value, str) or not value.lower().startswith(("http://", "https://")):
        return False
    low = value.lower()
    parsed = urlparse(value)
    path = unquote(parsed.path).lower()
    suffix = Path(path).suffix
    return (
        suffix in IMAGE_EXTENSIONS
        or "ocr/crop" in path
        or "ocr%2fcrop" in low
        or "/crop/" in path
        or "maas-watermark" in parsed.netloc.lower()
    )


def image_urls_in_string(value: str) -> list[str]:
    urls: list[str] = []
    for match in IMAGE_URL_RE.finditer(value):
        url = match.group(0).rstrip("'\".,;)")
        if is_image_url(url):
            urls.append(url)
    return urls


def collect_image_urls(obj: Any) -> set[str]:
    urls: set[str] = set()
    if isinstance(obj, str):
        urls.update(image_urls_in_string(obj))
    elif isinstance(obj, dict):
        for value in obj.values():
            urls.update(collect_image_urls(value))
    elif isinstance(obj, list):
        for item in obj:
            urls.update(collect_image_urls(item))
    return urls


def first_image_source(region: dict[str, Any]) -> str:
    for key in ("image_path", "source_url", "file_url", "url", "content"):
        value = region.get(key)
        if isinstance(value, str):
            if is_image_url(value):
                return value
            urls = image_urls_in_string(value)
            if urls:
                return urls[0]
    return ""


def is_image_region(obj: dict[str, Any]) -> bool:
    label = str(obj.get("label", "")).lower()
    native = str(obj.get("native_label", "")).lower()
    return label in IMAGE_LABELS or native in IMAGE_LABELS or bool(first_image_source(obj))


def image_extension(url: str) -> str:
    suffix = Path(unquote(urlparse(url).path)).suffix.lower()
    return suffix if suffix in IMAGE_EXTENSIONS else ".png"


def asset_name(url: str) -> str:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return f"crop-{digest}{image_extension(url)}"


def validate_asset_url(url: str) -> None:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    # A backslash can make the HTTP client's authority differ from urlparse's.
    if parsed.scheme != "https" or "\\" in parsed.netloc or not any(
        host == suffix or host.endswith(f".{suffix}") for suffix in ASSET_HOST_SUFFIXES
    ):
        raise ValueError(f"crop URL must use HTTPS on an allowed provider host: {url}")


@contextmanager
def _open_asset_response(url: str, timeout: float):
    """Open a crop response without letting the HTTP client follow redirects.

    @cc [label:security] phase1-crop-redirects
    Each network hop, including relative redirects, stays on HTTPS provider hosts.
    """
    for redirects in range(MAX_ASSET_REDIRECTS + 1):
        validate_asset_url(url)
        with requests.get(url, stream=True, timeout=timeout, allow_redirects=False) as resp:
            if not resp.is_redirect:
                yield resp
                return
            if redirects == MAX_ASSET_REDIRECTS:
                raise RuntimeError(f"crop URL exceeds {MAX_ASSET_REDIRECTS} redirects")
            url = urljoin(resp.url, resp.headers["Location"])


def download_assets(urls: set[str], images_dir: Path, timeout: float, max_bytes: int = DEFAULT_MAX_ASSET_BYTES, retries: int = 3) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, str]]]:
    images_dir.mkdir(parents=True, exist_ok=True)
    url_map: dict[str, str] = {}
    records: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    for url in sorted(urls):
        name = asset_name(url)
        target = images_dir / name
        local_ref = f"imgs/{name}"
        url_map[url] = local_ref
        status = "cached"
        if not target.exists() or target.stat().st_size == 0:
            status = "downloaded"
            error = ""
            for attempt in range(retries):
                try:
                    with _open_asset_response(url, timeout) as resp:
                        if resp.status_code == 429 or 500 <= resp.status_code < 600:
                            raise RuntimeError(f"transient HTTP {resp.status_code}")
                        if resp.status_code != 200:
                            raise RuntimeError(f"HTTP {resp.status_code}")
                        content_type = resp.headers.get("Content-Type", "").split(";", 1)[0].lower()
                        if not content_type.startswith("image/"):
                            raise RuntimeError(f"unexpected content type {content_type!r}")
                        total = 0
                        temp_path = None
                        try:
                            with tempfile.NamedTemporaryFile(dir=images_dir, prefix=f".{name}.", delete=False) as fh:
                                temp_path = Path(fh.name)
                                for chunk in resp.iter_content(chunk_size=64 * 1024):
                                    if not chunk:
                                        continue
                                    total += len(chunk)
                                    if total > max_bytes:
                                        raise RuntimeError(f"asset exceeds {max_bytes} bytes")
                                    fh.write(chunk)
                            if total:
                                temp_path.replace(target)
                                temp_path = None
                        finally:
                            if temp_path is not None:
                                temp_path.unlink(missing_ok=True)
                    error = ""
                    break
                except Exception as exc:
                    error = str(exc)
                    if attempt + 1 < retries:
                        time.sleep(2 ** attempt)
            if error:
                failures.append({"url": url, "error": error})
                continue
        if not target.exists() or target.stat().st_size == 0:
            failures.append({"url": url, "error": "download produced empty file"})
            continue
        records.append({"url": url, "path": local_ref, "bytes": target.stat().st_size, "status": status})
    return url_map, records, failures


def file_identity(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def enforce_source_identity(raw_root: Path, slug: str, source_hash: str) -> Path:
    manifest = raw_root / "source-manifest.json"
    if manifest.exists():
        existing = load_json(manifest)
        if existing.get("sha256") != source_hash:
            raise RuntimeError(f"slug {slug!r} belongs to a different PDF; run `domain-library restart --slug {slug} --yes` first")
    elif raw_root.exists() and any(raw_root.iterdir()):
        raise RuntimeError(f"slug {slug!r} has pre-manifest artifacts; restart it explicitly before ingesting")
    return manifest


def replace_image_urls(value: str, url_map: dict[str, str]) -> str:
    out = value
    for url, local in url_map.items():
        out = out.replace(url, local)
    return out


def normalize_image_refs(obj: Any, url_map: dict[str, str]) -> Any:
    if isinstance(obj, str):
        return replace_image_urls(obj, url_map)
    if isinstance(obj, list):
        return [normalize_image_refs(item, url_map) for item in obj]
    if not isinstance(obj, dict):
        return obj

    source = first_image_source(obj)
    image_region = is_image_region(obj)
    normalized: dict[str, Any] = {}
    for key, value in obj.items():
        if key == "source_url":
            normalized[key] = value
        elif image_region and key == "content" and isinstance(value, str) and source and value.strip() == source:
            normalized[key] = ""
        else:
            normalized[key] = normalize_image_refs(value, url_map)
    if image_region and source:
        normalized.setdefault("source_url", source)
        normalized["image_path"] = url_map.get(source, normalized.get("image_path", source))
    return normalized


def plan_firecrawl_normalization(inspection: dict[str, Any]) -> dict[str, Any]:
    """Build normalized Firecrawl pages and exact GLM fallback slots."""
    inspection = validate_inspection(inspection)
    page_count = inspection["page_count"]
    normalized_pages: list[dict[str, Any]] = []
    layout_details: list[list[dict[str, Any]] | None] = []
    page_markdown: list[str | None] = []
    accepted_pages: list[int] = []
    fallback_pages: list[int] = []
    for record in inspection["pages"]:
        page = record["page"] + 1
        reasons = record["routing_causes"]
        if reasons:
            normalized_pages.append(
                {
                    "page": page,
                    "engine": "glm-ocr-api",
                    "status": "fallback",
                    "fallback_reasons": reasons,
                    "markdown_chars": 0,
                }
            )
            layout_details.append(None)
            page_markdown.append(None)
            fallback_pages.append(page)
            continue

        markdown = record["markdown"]
        normalized_pages.append(
            {
                "page": page,
                "engine": "firecrawl-pdf-inspector",
                "status": "accepted",
                "fallback_reasons": [],
                "markdown_chars": len(markdown),
            }
        )
        layout_details.append(
            [
                {
                    "index": 0,
                    "label": "text",
                    "native_label": "firecrawl_pdf_inspector",
                    "content": markdown,
                }
            ]
        )
        page_markdown.append(markdown)
        accepted_pages.append(page)

    return {
        "pages": normalized_pages,
        "layout_details": layout_details,
        "page_markdown": page_markdown,
        "fallback_pages": fallback_pages,
        "parse_quality": {
            "status": "PASS",
            "page_count": page_count,
            "pages_sampled": inspection["pages_sampled"],
            "page_number_base": 1,
            "sidecar_page_number_base": 0,
            "source_revision": inspection["pdf_inspector_revision"],
            "lopdf_revision": inspection["lopdf_revision"],
            "scan_strategy": inspection["scan_strategy"],
            "image_detection": "invoked-xobjects-recursive",
            "pages_needing_ocr": inspection["pages_needing_ocr"],
            "image_xobject_pages": inspection["image_xobject_pages"],
            "layout_pages": inspection["layout_pages"],
            "accepted_pages": accepted_pages,
            "fallback_pages": fallback_pages,
        },
    }


def merge_firecrawl_layout_details(
    plan: dict[str, Any], fallback_layouts: dict[int, list[dict[str, Any]]]
) -> list[list[dict[str, Any]]]:
    """Fill a validated Firecrawl plan with unchanged GLM page-region lists."""
    expected = plan.get("fallback_pages")
    layout_details = plan.get("layout_details")
    if not isinstance(expected, list) or not isinstance(layout_details, list):
        raise ValueError("invalid Firecrawl normalization plan")
    if set(fallback_layouts) != set(expected):
        raise ValueError("GLM fallback pages do not exactly match the Firecrawl plan")

    merged: list[list[dict[str, Any]]] = []
    for page, regions in enumerate(layout_details, start=1):
        if regions is None:
            fallback = fallback_layouts[page]
            if not isinstance(fallback, list) or not all(isinstance(region, dict) for region in fallback):
                raise ValueError(f"GLM fallback page {page} has invalid layout regions")
            merged.append(fallback)
        else:
            merged.append(regions)
    return merged


def merge_firecrawl_book_markdown(plan: dict[str, Any], fallback_markdown: dict[int, str]) -> str:
    """Derive diagnostic Markdown from the same ordered pages as merged regions."""
    expected = plan.get("fallback_pages")
    page_markdown = plan.get("page_markdown")
    if not isinstance(expected, list) or not isinstance(page_markdown, list):
        raise ValueError("invalid Firecrawl normalization plan")
    if set(fallback_markdown) != set(expected):
        raise ValueError("GLM fallback Markdown does not exactly match the Firecrawl plan")

    pages: list[str] = []
    for page, markdown in enumerate(page_markdown, start=1):
        selected = fallback_markdown[page] if markdown is None else markdown
        if not isinstance(selected, str) or not selected.strip():
            raise ValueError(f"normalized page {page} has no Markdown")
        pages.append(selected)
    return "\n\n".join(pages).strip() + "\n"

def fallback_source_pages(page_ids: list[int], page_count: int) -> list[int]:
    """Validate the source-page set used to create page-scoped GLM PDFs."""
    if not isinstance(page_count, int) or page_count < 1:
        raise ValueError("fallback PDF has no source pages")
    if not all(isinstance(page, int) and not isinstance(page, bool) for page in page_ids):
        raise ValueError("fallback page IDs must be integers")
    if len(set(page_ids)) != len(page_ids):
        raise ValueError("fallback page IDs contain duplicates")
    ordered = sorted(page_ids)
    if any(page < 1 or page > page_count for page in ordered):
        raise ValueError(f"fallback page IDs must be within 1..{page_count}")
    return ordered


def make_fallback_chunks(
    reader: PdfReader,
    chunks_dir: Path,
    page_ids: list[int],
    max_pages: int,
    max_bytes: int,
) -> list[dict[str, Any]]:
    """Write bounded GLM PDFs for exactly the selected source pages."""
    if max_pages < 1 or max_bytes < 1:
        raise ValueError("fallback chunk limits must be positive")
    selected = fallback_source_pages(page_ids, len(reader.pages))
    chunks: list[dict[str, Any]] = []
    chunk_index = 1
    pos = 0
    while pos < len(selected):
        start_page = selected[pos]
        end_pos = pos
        while end_pos + 1 < len(selected) and selected[end_pos + 1] == selected[end_pos] + 1:
            end_pos += 1
        range_end = end_pos
        while pos <= range_end:
            lo = selected[pos]
            hi_pos = min(range_end, pos + max_pages - 1)
            hi, out = write_bounded_pdf_range(
                reader, chunks_dir, lo, selected[hi_pos], max_bytes, "fallback-pages", "fallback"
            )
            hi_pos = pos + hi - lo
            source_pages = selected[pos : hi_pos + 1]
            chunks.append(
                {
                    "chunk_index": chunk_index,
                    "start_page": lo,
                    "end_page": hi,
                    "source_pages": source_pages,
                    "pdf": out,
                }
            )
            chunk_index += 1
            pos = hi_pos + 1
    return chunks


def map_fallback_response_pages(data: dict[str, Any], source_pages: list[int]) -> dict[int, list[dict[str, Any]]]:
    """Map validated GLM local page IDs to their original source pages."""
    if len(set(source_pages)) != len(source_pages):
        raise ValueError("fallback response maps duplicate source pages")
    raw = data.get("result")
    details = data.get("layout_details")
    if details is None and isinstance(raw, dict):
        details = raw.get("layout_details")
    if not isinstance(details, list) or not details:
        raise ValueError("GLM fallback response has no page layout details")
    if all(isinstance(region, dict) for region in details):
        pages = [details]
    elif all(isinstance(page, list) and all(isinstance(region, dict) for region in page) for page in details):
        pages = details
    else:
        raise ValueError("GLM fallback response has invalid page layout details")
    if len(pages) != len(source_pages):
        raise ValueError(f"GLM fallback response expected {len(source_pages)} pages, received {len(pages)}")
    local_page_ids = data.get("page_ids")
    if local_page_ids is None and isinstance(raw, dict):
        local_page_ids = raw.get("page_ids")
    if local_page_ids is not None and local_page_ids != list(range(1, len(source_pages) + 1)):
        raise ValueError("GLM fallback response local page IDs are not exactly the requested range")
    return {source_page: pages[local_page] for local_page, source_page in enumerate(source_pages)}


def fallback_page_markdown(regions: list[dict[str, Any]]) -> str:
    """Derive page-local diagnostic Markdown without reusing chunk-wide text."""
    parts: list[str] = []
    for region in regions:
        content = region.get("content")
        if isinstance(content, str) and content.strip():
            parts.append(content.strip())
            continue
        image_path = region.get("image_path")
        if is_image_region(region) and isinstance(image_path, str) and image_path.startswith("imgs/"):
            parts.append(f"![]({image_path})")
    markdown = "\n\n".join(parts).strip()
    if not markdown:
        raise ValueError("GLM fallback page has no page-local Markdown")
    return markdown


def require_fallback_image_assets(
    plan: dict[str, Any], fallback_layouts: dict[int, list[dict[str, Any]]], images_dir: Path
) -> None:
    """Require locally materialized GLM image regions for visual fallbacks."""
    pages = plan.get("pages")
    if not isinstance(pages, list):
        raise ValueError("invalid Firecrawl normalization plan")
    reasons_by_page: dict[int, list[Any]] = {}
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("page"), int):
            raise ValueError("invalid Firecrawl normalized page")
        reasons = page.get("fallback_reasons")
        if not isinstance(reasons, list):
            raise ValueError("invalid Firecrawl fallback reasons")
        reasons_by_page[page["page"]] = reasons
    for source_page, regions in fallback_layouts.items():
        if "image_xobject" not in reasons_by_page.get(source_page, []):
            continue
        image_regions = [region for region in regions if is_image_region(region)]
        if not image_regions:
            raise ValueError(f"image fallback page {source_page} has no GLM image region")
        for region in image_regions:
            image_path = region.get("image_path")
            path = Path(image_path) if isinstance(image_path, str) else None
            if (
                path is None
                or path.is_absolute()
                or path.parts[:1] != ("imgs",)
                or len(path.parts) != 2
                or not (images_dir / path.name).is_file()
                or (images_dir / path.name).stat().st_size == 0
            ):
                raise ValueError(f"image fallback page {source_page} has no local image asset")


def run_firecrawl_fallback_glm(
    wiki: Path,
    reader: PdfReader,
    chunks_dir: Path,
    images_dir: Path,
    plan: dict[str, Any],
    *,
    force: bool,
    max_pages: int,
    max_bytes: int,
    download_timeout: float,
    max_asset_bytes: int,
    slug: str,
) -> dict[str, Any]:
    """Run GLM only for validated Firecrawl fallback source pages."""
    fallback_pages = plan.get("fallback_pages")
    if not isinstance(fallback_pages, list):
        raise ValueError("invalid Firecrawl normalization plan")
    chunks = make_fallback_chunks(reader, chunks_dir, fallback_pages, max_pages, max_bytes)
    layouts: dict[int, list[dict[str, Any]]] = {}
    markdown: dict[int, str] = {}
    assets: list[dict[str, Any]] = []
    records: list[dict[str, Any]] = []
    for chunk in chunks:
        source_pages = chunk["source_pages"]
        chunk_pdf = chunk["pdf"]
        out_json = chunks_dir.parent / (
            f"fallback-chunk-{chunk['chunk_index']:03d}-pages-{chunk['start_page']:04d}-{chunk['end_page']:04d}.json"
        )
        api_called = False
        if force or not valid_ocr_result(out_json):
            out_json.unlink(missing_ok=True)
            proc = run_glm_cli(chunk_pdf, out_json)
            api_called = True
            if proc.returncode != 0 or not valid_ocr_result(out_json):
                raise RuntimeError(f"GLM fallback failed for source pages {source_pages}")
        data = load_json(out_json)
        if api_called:
            tokens_in, tokens_out, model = ocr_usage(data)
            record_cost(
                wiki,
                slug,
                "1",
                "glm-ocr-api",
                model,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                pages=len(source_pages),
            )
        map_fallback_response_pages(data, source_pages)
        urls = collect_image_urls(data)
        url_map, downloaded, asset_failures = download_assets(
            urls, images_dir, download_timeout, max_asset_bytes
        )
        if asset_failures:
            raise ValueError(f"GLM fallback crop-image download failed for source pages {source_pages}: {asset_failures}")
        normalized = normalize_image_refs(data, url_map)
        mapped = map_fallback_response_pages(normalized, source_pages)
        require_fallback_image_assets(plan, mapped, images_dir)
        for source_page, regions in mapped.items():
            if source_page in layouts:
                raise ValueError(f"GLM fallback returned duplicate source page {source_page}")
            layouts[source_page] = regions
            markdown[source_page] = fallback_page_markdown(regions)
        write_json(out_json, normalized)
        assets.extend(downloaded)
        records.append(
            {
                "chunk_index": chunk["chunk_index"],
                "start_page": chunk["start_page"],
                "end_page": chunk["end_page"],
                "source_pages": source_pages,
                "local_to_source_pages": [
                    {"local_page": local_page, "source_page": source_page}
                    for local_page, source_page in enumerate(source_pages, start=1)
                ],
                "pdf": rel(chunk_pdf, wiki),
                "json": rel(out_json, wiki),
                "ok": True,
                "api_called": api_called,
                "layout_pages": len(mapped),
                "crop_assets": len(downloaded),
            }
        )
    if set(layouts) != set(fallback_pages):
        raise ValueError("GLM fallback response pages do not exactly match the Firecrawl plan")
    return {
        "chunks": records,
        "layouts": layouts,
        "markdown": markdown,
        "layout_details": merge_firecrawl_layout_details(plan, layouts),
        "book_markdown": merge_firecrawl_book_markdown(plan, markdown),
        "assets": assets,
    }


def run_glm_cli(pdf: Path, out: Path) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "domain_library.glm_ocr",
        "--file",
        str(pdf),
        "--return-crop-images",
        "--output",
        str(out),
        "--pretty",
    ]
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, text=True)


def run_fidelity_reconstructor(
    slug: str,
    ocr_json: Path,
    images_dir: Path,
    output: Path,
    stats_json: Path,
    min_fidelity: float,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "domain_library.fidelity_reconstructor",
        "--slug",
        slug,
        "--input",
        str(ocr_json),
        "--output",
        str(output),
        "--images-dir",
        str(images_dir),
        "--min-fidelity",
        str(min_fidelity),
        "--require-images",
        "--stats-json",
        str(stats_json),
    ]
    print("+ " + " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if proc.stdout:
        print(proc.stdout, end="")
    if proc.stderr:
        print(proc.stderr, file=sys.stderr, end="")
    return proc


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return number


def parse_args() -> argparse.Namespace:
    ap = pipeline_parser("Run Domain Library Phase 1 + 1.5 through the local parser with page-scoped GLM fallback")
    ap.add_argument("--slug", required=True)
    ap.add_argument("--pdf", required=True, help="Source PDF path")
    ap.add_argument(
        "--parser",
        choices=(PDF_INSPECTOR_PARSER, GLM_OCR_PARSER),
        default=PDF_INSPECTOR_PARSER,
        help="PDF parser (default: %(default)s); glm-ocr keeps legacy whole-document OCR",
    )
    ap.add_argument("--title", default="")
    ap.add_argument("--author", default="")
    ap.add_argument("--force", action="store_true", help="rerun OCR chunks even when existing chunk JSON is valid")
    ap.add_argument("--max-pages", type=_positive_int, default=DEFAULT_MAX_PAGES)
    ap.add_argument("--max-bytes", type=_positive_int, default=DEFAULT_MAX_BYTES)
    ap.add_argument("--download-timeout", type=float, default=30.0)
    ap.add_argument("--max-asset-bytes", type=int, default=DEFAULT_MAX_ASSET_BYTES)
    ap.add_argument("--min-fidelity", type=float, default=0.95)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    wiki = args.wiki
    slug = validate_slug(args.slug)
    pdf = Path(args.pdf).expanduser().resolve()
    if not pdf.exists():
        raise SystemExit(f"source PDF not found: {pdf}")
    raw_root = wiki / "raw" / "papers" / slug
    glm_root = raw_root / "glmocr_output"
    chunks_dir = glm_root / "pdf_chunks"
    images_dir = glm_root / "imgs"
    gates_dir = wiki / "_meta" / "extractions" / slug / "gates"
    load_runtime_dependencies(wiki)

    source_hash, source_bytes = file_identity(pdf)
    try:
        manifest = enforce_source_identity(raw_root, slug, source_hash)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc

    raw_root.mkdir(parents=True, exist_ok=True)
    glm_root.mkdir(parents=True, exist_ok=True)
    chunks_dir.mkdir(parents=True, exist_ok=True)
    gates_dir.mkdir(parents=True, exist_ok=True)

    archive = raw_root / "archive"
    archive.mkdir(exist_ok=True)
    archived_pdf = archive / pdf.name
    if not archived_pdf.exists():
        shutil.copy2(pdf, archived_pdf)
    elif file_identity(archived_pdf)[0] != source_hash:
        raise SystemExit(f"archived PDF differs for slug {slug!r}; restart it explicitly")

    reader = PdfReader(str(pdf))
    page_count = len(reader.pages)
    write_json(manifest, {"slug": slug, "archived_pdf": rel(archived_pdf, wiki), "sha256": source_hash, "bytes": source_bytes, "page_count": page_count})
    chunk_records: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    all_assets: list[dict[str, Any]] = []
    all_text: list[str] = []
    all_pages: list[list[dict[str, Any]]] = []
    combined_metadata: dict[str, Any] = {}
    parse_quality_path: Path | None = None

    if args.parser == PDF_INSPECTOR_PARSER:
        combined_metadata = {
            "engine": PDF_INSPECTOR_PARSER,
            "fallback_engine": "glm-ocr-api",
            "parser": {
                "name": "firecrawl-pdf-inspector-rust",
                "scan_strategy": PDF_INSPECTOR_SCAN_STRATEGY,
                "page_number_base": 1,
                "image_detection": "invoked-xobjects-recursive",
            },
        }
        try:
            plan = plan_firecrawl_normalization(inspect_pdf(archived_pdf, wiki=wiki))
            parse_quality = plan["parse_quality"]
            if parse_quality["page_count"] != page_count:
                raise ValueError("pdf-inspector page count disagrees with source PDF")
            fallback: dict[str, Any] = {
                "chunks": [],
                "layouts": {},
                "markdown": {},
                "assets": [],
            }
            if plan["fallback_pages"]:
                fallback = run_firecrawl_fallback_glm(
                    wiki,
                    reader,
                    chunks_dir,
                    images_dir,
                    plan,
                    force=args.force,
                    max_pages=args.max_pages,
                    max_bytes=args.max_bytes,
                    download_timeout=args.download_timeout,
                    max_asset_bytes=args.max_asset_bytes,
                    slug=slug,
                )
            else:
                fallback["layout_details"] = merge_firecrawl_layout_details(plan, {})
                fallback["book_markdown"] = merge_firecrawl_book_markdown(plan, {})
            for page in plan["pages"]:
                page_number = page["page"]
                if page["status"] == "fallback":
                    page["markdown_chars"] = len(fallback["markdown"][page_number])
                    page["local_assets"] = sorted(
                        {
                            region["image_path"]
                            for region in fallback["layouts"][page_number]
                            if isinstance(region.get("image_path"), str)
                            and region["image_path"].startswith("imgs/")
                        }
                    )
            parse_quality_path = gates_dir / "phase-1-parse-quality.json"
            write_json(parse_quality_path, parse_quality)
            combined_metadata.update(
                {
                    "source_revision": parse_quality["source_revision"],
                    "pages": plan["pages"],
                    "parse_quality": parse_quality,
                    "parser": {**combined_metadata["parser"], "pages_sampled": parse_quality["pages_sampled"]},
                }
            )
            chunk_records = fallback["chunks"]
            all_assets = fallback["assets"]
            all_text = [fallback["book_markdown"]]
            all_pages = fallback["layout_details"]
            print(f"PDF pages: {page_count}; GLM fallback pages: {len(plan['fallback_pages'])}", flush=True)
        except Exception as exc:
            failures.append({"parser": args.parser, "reason": str(exc)})
    else:
        chunks = make_chunks(reader, chunks_dir, args.max_pages, args.max_bytes)
        print(f"PDF pages: {page_count}; chunks: {len(chunks)}", flush=True)
        for chunk_idx, start_page, end_page, chunk_pdf in chunks:
            expected_pages = end_page - start_page + 1
            api_called = False
            out_json = glm_root / f"chunk-{chunk_idx:03d}-pages-{start_page:04d}-{end_page:04d}.json"
            if args.force or not valid_ocr_result(out_json):
                if out_json.exists():
                    out_json.unlink()
                proc = run_glm_cli(chunk_pdf, out_json)
                api_called = True
                if proc.returncode != 0 or not valid_ocr_result(out_json):
                    failures.append(
                        {
                            "chunk_index": chunk_idx,
                            "start_page": start_page,
                            "end_page": end_page,
                            "pdf": str(chunk_pdf),
                            "json": str(out_json),
                            "exit_code": proc.returncode,
                            "reason": "GLM-OCR failed or produced invalid JSON",
                        }
                    )
                    break
            else:
                print(f"OCR skip valid {out_json}", flush=True)

            data = load_json(out_json)
            if api_called:
                tokens_in, tokens_out, model = ocr_usage(data)
                record_cost(
                    wiki,
                    slug,
                    "1",
                    "glm-ocr-api",
                    model,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    pages=expected_pages,
                )
            urls = collect_image_urls(data)
            url_map, assets, asset_failures = download_assets(urls, images_dir, args.download_timeout, args.max_asset_bytes)
            if asset_failures:
                failures.append(
                    {
                        "chunk_index": chunk_idx,
                        "start_page": start_page,
                        "end_page": end_page,
                        "pdf": str(chunk_pdf),
                        "json": str(out_json),
                        "reason": "crop-image download failed",
                        "asset_failures": asset_failures,
                    }
                )
                break
            normalized = normalize_image_refs(data, url_map)
            pages = layout_pages(normalized)
            if len(pages) != expected_pages:
                failures.append(
                    {
                        "chunk_index": chunk_idx,
                        "start_page": start_page,
                        "end_page": end_page,
                        "pdf": str(chunk_pdf),
                        "json": str(out_json),
                        "reason": f"GLM-OCR expected {expected_pages} pages, received {len(pages)}",
                    }
                )
                break
            write_json(out_json, normalized)
            text = result_text(normalized)
            if text.strip():
                all_text.append(f"\n\n<!-- GLM-OCR chunk {chunk_idx:03d}; pages {start_page}-{end_page} -->\n\n{text}")
            all_pages.extend(pages)
            all_assets.extend(assets)
            chunk_records.append(
                {
                    "chunk_index": chunk_idx,
                    "start_page": start_page,
                    "end_page": end_page,
                    "pdf": rel(chunk_pdf, wiki),
                    "json": rel(out_json, wiki),
                    "ok": True,
                    "text_chars": len(text),
                    "layout_pages": len(pages),
                    "crop_assets": len(assets),
                }
            )

    combined_path = glm_root / "combined.json"
    book_md = glm_root / "book.md"
    combined = {
        "ok": not failures,
        **({"engine": "glm-ocr-api"} | combined_metadata),
        "phase": "1",
        "slug": slug,
        "title": args.title,
        "author": args.author,
        "source_pdf": rel(archived_pdf, wiki),
        "source_sha256": source_hash,
        "source_bytes": source_bytes,
        "archived_pdf": rel(archived_pdf, wiki),
        "page_count": page_count,
        "chunks": chunk_records,
        "text": "\n".join(all_text).strip() + "\n",
        "layout_details": all_pages,
        "assets": all_assets,
        "failures": failures,
        "error": None if not failures else {"code": "PHASE1_FAILED", "message": failures[-1]["reason"]},
        "generated_at": utc_now(),
    }
    write_json(combined_path, combined)
    book_md.write_text(combined["text"], encoding="utf-8")

    gates: dict[str, str] = {}
    if failures:
        gate = write_gate(
            wiki,
            slug,
            "1",
            "FAIL",
            {
                "source_pdf": rel(archived_pdf, wiki),
                "source_sha256": source_hash,
                "combined_json": rel(combined_path, wiki),
                "parser": args.parser,
                "failures": failures,
            },
        )
        gates["1"] = rel(gate, wiki)
        write_state(wiki, slug, "FAILED", "1", [], gates)
        raise SystemExit(2)

    phase1_gate = write_gate(
        wiki,
        slug,
        "1",
        "PASS",
        {
            "source_pdf": rel(archived_pdf, wiki),
            "source_sha256": source_hash,
            "source_manifest": rel(manifest, wiki),
            "archived_pdf": rel(archived_pdf, wiki),
            "combined_json": rel(combined_path, wiki),
            "markdown": rel(book_md, wiki),
            "images_dir": rel(images_dir, wiki) if all_assets else "",
            "page_count": page_count,
            "chunks": chunk_records,
            "crop_assets": len(all_assets),
            "max_pages": args.max_pages,
            "max_bytes": args.max_bytes,
            "parser": args.parser,
            **(
                {
                    "parse_quality": rel(parse_quality_path, wiki),
                    "source_revision": combined["source_revision"],
                }
                if parse_quality_path is not None
                else {}
            ),
        },
    )
    gates["1"] = rel(phase1_gate, wiki)

    from domain_library.resolve_ocr_output import resolve

    resolved = resolve(slug, wiki)
    if resolved["images_dir_required"] and (not resolved["images_dir"] or not any(Path(resolved["images_dir"]).iterdir())):
        phase15_gate = write_gate(
            wiki,
            slug,
            "1.5",
            "FAIL",
            {"reason": "resolver requires non-empty local images_dir", "resolver": resolved},
        )
        gates["1.5"] = rel(phase15_gate, wiki)
        write_state(wiki, slug, "FAILED", "1.5", ["1"], gates)
        raise SystemExit(2)

    fidelity_output = raw_root / "book_fidelity.md"
    stats_json = gates_dir / "phase-1.5-stats.json"
    proc = run_fidelity_reconstructor(
        slug,
        Path(resolved["json_path"]),
        Path(resolved["images_dir"]) if resolved["images_dir"] else images_dir,
        fidelity_output,
        stats_json,
        args.min_fidelity,
    )
    if proc.returncode != 0:
        phase15_gate = write_gate(
            wiki,
            slug,
            "1.5",
            "FAIL",
            {
                "resolver": resolved,
                "book_fidelity": rel(fidelity_output, wiki),
                "stats_json": rel(stats_json, wiki) if stats_json.exists() else "",
                "exit_code": proc.returncode,
                "stdout_tail": proc.stdout[-4000:],
                "stderr_tail": proc.stderr[-4000:],
            },
        )
        gates["1.5"] = rel(phase15_gate, wiki)
        write_state(wiki, slug, "FAILED", "1.5", ["1"], gates)
        raise SystemExit(proc.returncode)

    stats = load_json(stats_json) if stats_json.exists() else {}
    phase15_gate = write_gate(
        wiki,
        slug,
        "1.5",
        "PASS",
        {
            "resolver": resolved,
            "book_fidelity": rel(fidelity_output, wiki),
            "stats_json": rel(stats_json, wiki),
            "min_fidelity": args.min_fidelity,
            "stats": stats,
        },
    )
    gates["1.5"] = rel(phase15_gate, wiki)
    write_state(wiki, slug, "READY_FOR_2.1", "1.5", ["1", "1.5"], gates)

    print(
        json.dumps(
            {
                "status": "PASS",
                "slug": slug,
                "phase_1_gate": gates["1"],
                "phase_1_5_gate": gates["1.5"],
                "combined_json": rel(combined_path, wiki),
                "book_fidelity": rel(fidelity_output, wiki),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
