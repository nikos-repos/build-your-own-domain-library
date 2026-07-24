#!/usr/bin/env python3
"""Fetch a PDF or HTML article into the Domain Library."""
from __future__ import annotations

import argparse
import html
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from domain_library.paths import default_wiki
from domain_library.pipeline.cli import pipeline_parser
from domain_library.pipeline.common import rel, validate_slug, write_gate, write_json, write_state
from domain_library.pipeline.websec import safe_fetch, validate_url

RUNNER = "library_add.py"
_ARXIV_ID_RE = re.compile(r"^/(?:abs|pdf)/([^/]+?)(?:\.pdf)?/?$")
_SCRIPT_STYLE_RE = re.compile(r"<(?:script|style)\b[^>]*>.*?</(?:script|style)\s*>", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"<title\b[^>]*>(.*?)</title\s*>", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True)
class IngestResult:
    slug: str
    kind: str
    path: Path


def arxiv_identifier(url: str) -> str | None:
    parsed = urlparse(url)
    if parsed.hostname not in {"arxiv.org", "www.arxiv.org"}:
        return None
    match = _ARXIV_ID_RE.fullmatch(unquote(parsed.path))
    return match.group(1) if match else None


def detect_url_type(url: str) -> str:
    if arxiv_identifier(url):
        return "arxiv"
    if unquote(urlparse(url).path).lower().endswith(".pdf"):
        return "pdf"
    return "html"


def arxiv_pdf_url(url: str) -> str:
    identifier = arxiv_identifier(url)
    if not identifier:
        raise ValueError(f"not an arXiv abstract or PDF URL: {url!r}")
    return f"https://arxiv.org/pdf/{identifier}.pdf"


def default_slug(url: str) -> str:
    identifier = arxiv_identifier(url)
    source = f"arxiv-{identifier}" if identifier else f"{urlparse(url).hostname or ''}{urlparse(url).path}"
    slug = re.sub(r"[^a-z0-9]+", "-", source.lower()).strip("-")[:80].rstrip("-")
    return validate_slug(slug or "article")


def _yaml_str(value: str | None) -> str:
    """Escape a YAML double-quoted scalar without trusting fetched metadata."""
    if value is None:
        return ""
    escaped: list[str] = []
    for char in str(value):
        codepoint = ord(char)
        if char == "\\":
            escaped.append("\\\\")
        elif char == '"':
            escaped.append('\\"')
        elif char == "\n":
            escaped.append("\\n")
        elif char == "\r":
            escaped.append("\\r")
        elif char == "\t":
            escaped.append("\\t")
        elif char == "\0":
            escaped.append("\\0")
        elif codepoint == 0x2028:
            escaped.append("\\L")
        elif codepoint == 0x2029:
            escaped.append("\\P")
        elif codepoint < 0x20 or codepoint == 0x7F:
            escaped.append(f"\\x{codepoint:02x}")
        else:
            escaped.append(char)
    return "".join(escaped)


def article_title(source_html: str, fallback: str) -> str:
    match = _TITLE_RE.search(source_html)
    raw = html.unescape(match.group(1)) if match else fallback
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", raw)).strip() or fallback


def html_to_markdown(source_html: str) -> str:
    try:
        from markdownify import markdownify
    except ImportError as exc:
        raise RuntimeError("HTML ingestion requires the web extra: pip install -e '.[web]'") from exc
    return markdownify(_SCRIPT_STYLE_RE.sub("", source_html), heading_style="ATX", bullets="-", strip=["img"]).strip()


def prepare_article(wiki: Path, slug: str, url: str, source_html: str) -> Path:
    article = wiki / "raw" / "articles" / slug / "article.md"
    paper_root = wiki / "raw" / "papers" / slug
    if article.exists() or paper_root.exists():
        raise FileExistsError(f"slug {slug!r} already has an article or pipeline source; choose --slug")

    title = article_title(source_html, slug)
    markdown = html_to_markdown(source_html)
    article.parent.mkdir(parents=True)
    article.write_text(
        f'---\nsource_url: "{_yaml_str(url)}"\ntype: "article"\ntitle: "{_yaml_str(title)}"\n---\n\n# {title}\n\n{markdown}\n',
        encoding="utf-8",
    )

    paper_root.mkdir(parents=True)
    book_fidelity = paper_root / "book_fidelity.md"
    book_fidelity.write_text(f"# {title}\n\n{markdown}\n", encoding="utf-8")
    boundaries = paper_root / "chapter-boundaries.json"
    write_json(
        boundaries,
        {
            "expected_units": 1,
            "chapters": [{"chapter": 1, "title": title, "line_start": 1, "filename": "ch-01-article.md"}],
        },
    )

    phase1 = write_gate(
        wiki,
        slug,
        "1",
        "PASS",
        {"mode": "SKIPPED_NON_PDF", "source_url": url, "article": rel(article, wiki), "markdown": rel(book_fidelity, wiki)},
    )
    phase15 = write_gate(
        wiki,
        slug,
        "1.5",
        "PASS",
        {"mode": "SKIPPED_NON_PDF", "article": rel(article, wiki), "book_fidelity": rel(book_fidelity, wiki), "chapter_boundaries": rel(boundaries, wiki)},
    )
    write_state(
        wiki,
        slug,
        "READY_FOR_2.1",
        "1.5",
        ["1", "1.5"],
        {"1": rel(phase1, wiki), "1.5": rel(phase15, wiki)},
        runner=RUNNER,
    )
    return article


def ingest(url: str, wiki: Path, slug: str | None = None) -> IngestResult:
    validate_url(url)
    slug = validate_slug(slug) if slug else default_slug(url)
    kind = detect_url_type(url)
    if kind in {"arxiv", "pdf"}:
        target = wiki / "raw" / "dropbox" / f"{slug}.pdf"
        if target.exists():
            raise FileExistsError(f"PDF already exists: {target}; choose --slug")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(safe_fetch(arxiv_pdf_url(url) if kind == "arxiv" else url))
        return IngestResult(slug, "pdf", target)

    article = prepare_article(wiki, slug, url, safe_fetch(url).decode("utf-8", errors="replace"))
    return IngestResult(slug, "article", article)


def parse_args() -> argparse.Namespace:
    parser = pipeline_parser(__doc__ or "Fetch a URL into the Domain Library", default=default_wiki())
    parser.add_argument("url")
    parser.add_argument("--slug", help="override the URL-derived slug")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    wiki = Path(args.wiki).resolve()
    try:
        result = ingest(args.url, wiki, args.slug)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if result.kind == "pdf":
        print(f"Downloaded PDF: {rel(result.path, wiki)}")
        print(f"Next: domain-library start --slug {result.slug} --pdf raw/dropbox/{result.slug}.pdf")
    else:
        print(f"Saved article: {rel(result.path, wiki)}")
        print(f"Next: domain-library run library_phase2_chapters --slug {result.slug}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
