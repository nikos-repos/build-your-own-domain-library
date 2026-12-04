#!/usr/bin/env python3
"""GLM-OCR provider adapter and CLI.

Command-line interface for the GLM-OCR vision model. In Domain Library this
direct API serves the fallback half of the default hybrid parser — the pages
the local Firecrawl inspection selects — and the explicit `--parser glm-ocr`
all-page override. OCR remains part of the default path; the hybrid split
exists to limit it to the pages that need it.

Usage:
    domain-library run glm_ocr --file-url "URL"
    domain-library run glm_ocr --file-url "URL" --pretty
"""

import argparse
import base64
import hashlib
import io
import json
import logging
import mimetypes
import os
import re
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlparse

from domain_library.paths import default_wiki
from domain_library.common import record_cost

logger = logging.getLogger(__name__)

# =============================================================================
# Constants
# =============================================================================

DEFAULT_TIMEOUT = 60  # seconds
API_GUIDE_URL = "https://open.bigmodel.cn/usercenter/apikeys"
DEFAULT_API_URL = "https://open.bigmodel.cn/api/paas/v4/layout_parsing"
DEFAULT_MAX_ASSET_BYTES = 25 * 1024 * 1024
MAX_ASSET_REDIRECTS = 3
ASSET_HOST_SUFFIXES = ("bigmodel.cn", "bigmodel.com", "ufileos.com")
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
IMAGE_URL_RE = re.compile(r"https?://[^\s\"'<>)]*", re.IGNORECASE)
IMAGE_LABELS = {"image", "chart", "seal", "figure"}

# =============================================================================
# Environment
# =============================================================================

_env_loaded = False


def _load_env():
    """Load .env file if available."""
    global _env_loaded
    if _env_loaded:
        return

    env_file = default_wiki() / ".env"
    if env_file.exists():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    key = key.strip()
                    value = value.strip()
                    if key and key not in os.environ:
                        os.environ[key] = value
        except OSError as e:
            logger.debug(f"Failed to load .env: {e}")

    _env_loaded = True


def _get_env(key: str, *fallback_keys: str) -> str:
    """Get environment variable with fallback keys."""
    _load_env()
    value = os.getenv(key, "").strip()
    if value:
        return value
    for fallback in fallback_keys:
        value = os.getenv(fallback, "").strip()
        if value:
            logger.debug(f"Using fallback env var: {fallback}")
            return value
    return ""


def get_config() -> tuple[str, str]:
    """
    Get API URL and key from environment.

    Returns:
        tuple of (api_url, api_key)

    Raises:
        ValueError: If not configured
    """
    api_key = _get_env("ZHIPU_API_KEY")

    if not api_key:
        raise ValueError(
            f"ZHIPU_API_KEY not configured. Get your API key at: {API_GUIDE_URL}"
        )

    # Security: use fixed official endpoint to avoid key exfiltration via custom URL.
    return DEFAULT_API_URL, api_key


# =============================================================================
# File Utilities
# =============================================================================


def _is_url(path: str) -> bool:
    """Check if the given path is a URL."""
    try:
        result = urlparse(path)
        return all([result.scheme, result.netloc]) and result.scheme in (
            "http",
            "https",
        )
    except Exception:
        return False


def _encode_file(file_path: str) -> tuple[str, str]:
    """
    Encode a local file to base64 data URI.

    Returns:
        tuple of (data_uri, error_message)
        On success, error_message is empty.
    """
    path = Path(file_path)
    if not path.exists():
        return "", f"File not found: {file_path}"
    if not path.is_file():
        return "", f"Not a regular file: {file_path}"

    # Guess MIME type, fallback to application/octet-stream
    mime, _ = mimetypes.guess_type(str(path))
    if not mime:
        mime = "application/octet-stream"

    try:
        data = path.read_bytes()
        b64 = base64.b64encode(data).decode("ascii")
        return f"data:{mime};base64,{b64}", ""
    except Exception as e:
        return "", f"Failed to read file: {e}"


# =============================================================================
# API Request
# =============================================================================


def _make_api_request(api_url: str, api_key: str, payload: dict) -> dict:
    """
    Make GLM-OCR API request.

    Args:
        api_url: API endpoint URL
        api_key: API key
        payload: Request payload

    Returns:
        API response dict

    Raises:
        RuntimeError: On API errors
    """
    import requests

    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    timeout = float(os.getenv("GLM_OCR_TIMEOUT", str(DEFAULT_TIMEOUT)))

    try:
        resp = requests.post(api_url, json=payload, headers=headers, timeout=timeout)
    except requests.Timeout:
        raise RuntimeError(f"API request timed out after {timeout}s")
    except requests.RequestException as e:
        raise RuntimeError(f"API request failed: {e}")

    # Handle HTTP errors
    if resp.status_code != 200:
        error_detail = ""
        try:
            error_body = resp.json()
            if isinstance(error_body, dict):
                error_detail = str(
                    error_body.get("error", {}).get("message", "")
                ).strip()
        except Exception:
            pass

        if not error_detail:
            error_detail = (resp.text[:200] or "No response body").strip()

        if resp.status_code == 401 or resp.status_code == 403:
            raise RuntimeError(
                f"Authentication failed ({resp.status_code}): {error_detail}"
            )
        elif resp.status_code == 429:
            raise RuntimeError(f"API rate limit exceeded (429): {error_detail}")
        elif resp.status_code >= 500:
            raise RuntimeError(
                f"API service error ({resp.status_code}): {error_detail}"
            )
        else:
            raise RuntimeError(f"API error ({resp.status_code}): {error_detail}")

    # Parse response
    try:
        result = resp.json()
    except Exception:
        raise RuntimeError(f"Invalid JSON response: {resp.text[:200]}")

    # Check API-level error
    if "error" in result:
        raise RuntimeError(f"API error: {result['error']}")

    return result


# =============================================================================
# Response Handling
# =============================================================================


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


def _usage_tokens(result: dict[str, Any]) -> tuple[int | None, int | None]:
    usage = result.get("usage")
    if not isinstance(usage, dict):
        return None, None
    tokens_in = usage.get("prompt_tokens", usage.get("input_tokens"))
    tokens_out = usage.get("completion_tokens", usage.get("output_tokens"))
    return (
        int(tokens_in) if isinstance(tokens_in, (int, float)) else None,
        int(tokens_out) if isinstance(tokens_out, (int, float)) else None,
    )


def ocr_usage(data: dict[str, Any]) -> tuple[int | None, int | None, str]:
    raw = data.get("result")
    if not isinstance(raw, dict):
        raw = data
    tokens_in, tokens_out = _usage_tokens(raw)
    model = str(raw.get("model") or data.get("model") or "glm-ocr")
    return tokens_in, tokens_out, model


def record_response_cost(result: dict[str, Any], model: str, options: dict[str, Any]) -> None:
    wiki = options.get("ledger_wiki")
    slug = options.get("ledger_slug")
    if not wiki or not slug:
        return
    tokens_in, tokens_out = _usage_tokens(result)
    record_cost(
        Path(str(wiki)),
        str(slug),
        str(options.get("ledger_phase", "1")),
        "glm-ocr-api",
        model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        pages=int(options["ledger_pages"]) if isinstance(options.get("ledger_pages"), (int, float)) else None,
    )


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
    import requests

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


# =============================================================================
# Main API
# =============================================================================


def extract_text(
    image_source: str, model: str = "glm-ocr", **options
) -> dict[str, Any]:
    """
    Extract text from image or PDF using GLM-OCR layout parsing API.

    Args:
        image_source: URL or local file path to the image/PDF
        model: Model to use (glm-ocr, etc.)
        **options: Additional API options:
            - return_crop_images: bool - Whether to return cropped images (default: False)
            - need_layout_visualization: bool - Whether to need layout visualization
            - start_page_id: optional int - First PDF page to process
            - end_page_id: optional int - Last PDF page to process; omitted means full document

    Returns:
        {
            "ok": True,
            "text": "OCR extracted text (md_results)...",
            "layout_details": [...],  # Layout analysis results
            "result": { raw API result },
            "error": None,
            "source": "original source",
            "source_type": "url" or "file"
        }
        or on error:
        {
            "ok": False,
            "text": "",
            "layout_details": None,
            "result": None,
            "error": {"code": "...", "message": "..."},
            "source": "original source",
            "source_type": "url" or "file"
        }
    """
    # Get config
    try:
        api_url, api_key = get_config()
    except ValueError as e:
        return _error("CONFIG_ERROR", str(e), image_source)

    # Determine if URL or local file
    is_url = _is_url(image_source)
    if is_url:
        file_payload = image_source
    else:
        file_payload, encode_err = _encode_file(image_source)
        if encode_err:
            return _error("INPUT_ERROR", encode_err, image_source)

    # Build request payload. Do not silently cap PDFs at page 2: include page-range
    # fields only when the caller specifies them, otherwise let the API process
    # the complete document.
    payload = {
        "model": model,
        "file": file_payload,
        "return_crop_images": options.get("return_crop_images", False),
        "need_layout_visualization": options.get("need_layout_visualization", False),
    }
    if options.get("start_page_id") is not None:
        payload["start_page_id"] = options["start_page_id"]
    if options.get("end_page_id") is not None:
        payload["end_page_id"] = options["end_page_id"]

    # Call API
    try:
        result = _make_api_request(api_url, api_key, payload)
    except RuntimeError as e:
        return _error("API_ERROR", str(e), image_source)

    record_response_cost(result, model, options)

    # Extract text from response
    try:
        extracted_text = _extract_text(result)
    except ValueError as e:
        return _error("API_ERROR", str(e), image_source)

    # Extract layout details
    layout_details = result.get("layout_details")

    return {
        "ok": True,
        "text": extracted_text,
        "layout_details": layout_details,
        "result": result,
        "error": None,
        "source": image_source,
        "source_type": "url" if is_url else "file",
    }


def _extract_text(result) -> str:
    """Extract text from GLM-OCR layout parsing API response."""
    if not isinstance(result, dict):
        raise ValueError("Invalid response schema: response must be an object")

    # Format 1: Layout parsing API response (md_results field)
    if "md_results" in result:
        md_results = result["md_results"]
        if isinstance(md_results, str):
            return md_results

    # Format 2: Nested data field
    if "data" in result and isinstance(result["data"], dict):
        data = result["data"]
        if "md_results" in data and isinstance(data["md_results"], str):
            return data["md_results"]

    raise ValueError(
        f"Invalid response schema: unable to extract text from {list(result.keys())}"
    )


def _error(code: str, message: str, source: str) -> dict:
    """Create error response."""
    return {
        "ok": False,
        "text": "",
        "layout_details": None,
        "result": None,
        "error": {"code": code, "message": message},
        "source": source,
        "source_type": "url" if _is_url(source) else "file",
    }


# =============================================================================
# CLI Interface
# =============================================================================


def main():
    try:
        import requests
    except ImportError:
        print(
            "Error: Missing dependency 'requests'. Install with: pip install -r requirements.lock",
            file=sys.stderr,
        )
        sys.exit(2)

    # Fix Windows console encoding for the standalone CLI.
    if sys.platform == "win32":
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
        sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(
        description="GLM-OCR - Extract text from images and PDFs",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Extract from URL
  domain-library run glm_ocr --file-url "https://example.com/image.jpg"

  # Extract from local file
  domain-library run glm_ocr --file /path/to/image.jpg

  # Save result to file
  domain-library run glm_ocr --file photo.png --output result.json --pretty

Configuration:
  Copy the repository root .env.example to .env and set ZHIPU_API_KEY.
        """,
    )

    # Input (one of --file-url or --file required)
    input_group = parser.add_mutually_exclusive_group(required=True)
    input_group.add_argument("--file-url", help="URL to image/PDF")
    input_group.add_argument("--file", help="Path to local image/PDF file")

    # Output options
    parser.add_argument(
        "--pretty", action="store_true", help="Pretty-print JSON output"
    )
    parser.add_argument(
        "--output", "-o", metavar="FILE", help="Save result to JSON file"
    )
    parser.add_argument(
        "--start-page-id", type=int, default=None, help="First PDF page to process (optional)"
    )
    parser.add_argument(
        "--end-page-id", type=int, default=None, help="Last PDF page to process (optional; omit for full document)"
    )
    parser.add_argument(
        "--return-crop-images", action="store_true", help="Ask GLM-OCR API to return cropped image/table/chart assets"
    )
    parser.add_argument(
        "--need-layout-visualization", action="store_true", help="Ask GLM-OCR API to return layout visualization assets"
    )

    args = parser.parse_args()

    # Determine source
    source = args.file_url or args.file

    # Extract text
    result = extract_text(
        image_source=source,
        start_page_id=args.start_page_id,
        end_page_id=args.end_page_id,
        return_crop_images=args.return_crop_images,
        need_layout_visualization=args.need_layout_visualization,
    )

    # Format output
    indent = 2 if args.pretty else None
    json_output = json.dumps(result, indent=indent, ensure_ascii=False)

    # Save to file or print
    if args.output:
        try:
            output_path = Path(args.output).resolve()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json_output, encoding="utf-8")
            print(f"Result saved to: {output_path}", file=sys.stderr)
        except (PermissionError, OSError) as e:
            print(f"Error: Cannot write to {args.output}: {e}", file=sys.stderr)
            sys.exit(5)
    else:
        print(json_output)
        if result["ok"]:
            print("Tip: Use --output result.json to save the result", file=sys.stderr)

    # Exit code based on result
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
