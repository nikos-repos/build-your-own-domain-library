"""Small URL-fetching boundary for remote ingestion."""
from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

_ALLOWED_SCHEMES = {"http", "https"}
MAX_FETCH_BYTES = 50 * 1024 * 1024
FETCH_TIMEOUT_SECONDS = 60


def validate_url(url: str) -> str:
    """Return an HTTP(S) URL or raise for every other scheme."""
    scheme = urllib.parse.urlparse(url).scheme.lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise ValueError(f"blocked URL scheme {scheme!r}; only http and https are allowed: {url!r}")
    return url


class _NoFileRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirect targets outside the allowed URL schemes."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _build_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_NoFileRedirectHandler)


def safe_fetch(url: str, max_bytes: int = MAX_FETCH_BYTES, timeout: int = FETCH_TIMEOUT_SECONDS) -> bytes:
    """Fetch an HTTP(S) response, validating redirects and enforcing a byte cap."""
    validate_url(url)
    request = urllib.request.Request(url, headers={"User-Agent": "domain-library/0.1"})
    with _build_opener().open(request, timeout=timeout) as response:
        status = getattr(response, "status", None) or getattr(response, "code", None)
        if status is not None and not 200 <= status < 300:
            raise urllib.error.HTTPError(url, status, f"HTTP {status}", {}, None)
        chunks: list[bytes] = []
        total = 0
        while chunk := response.read(64 * 1024):
            total += len(chunk)
            if total > max_bytes:
                raise OSError(f"response from {url!r} exceeds size limit ({max_bytes} bytes)")
            chunks.append(chunk)
    return b"".join(chunks)
