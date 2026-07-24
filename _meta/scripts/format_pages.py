#!/usr/bin/env python3
"""Review and optionally apply mdformat to existing concept pages."""
from __future__ import annotations

import difflib
import json
from pathlib import Path

from domain_library.paths import default_wiki
from domain_library.pipeline.cli import pipeline_parser
from _meta.scripts.library_phase5_pages import format_page


def format_existing_pages(wiki: Path, apply: bool) -> dict[str, int | str]:
    pages = sorted((wiki / "concepts").glob("*.md"))
    changed = 0
    for path in pages:
        original = path.read_text(encoding="utf-8", errors="replace")
        formatted = format_page(original)
        if formatted == original:
            continue
        changed += 1
        print("".join(difflib.unified_diff(original.splitlines(keepends=True), formatted.splitlines(keepends=True), fromfile=str(path), tofile=str(path))))
        if apply:
            path.write_text(formatted, encoding="utf-8")
    return {"mode": "apply" if apply else "dry-run", "files_scanned": len(pages), "files_changed": changed}


def main() -> int:
    parser = pipeline_parser(__doc__ or "Format existing concept pages", default=default_wiki())
    parser.add_argument("--apply", action="store_true", help="write the reviewed formatting changes")
    args = parser.parse_args()
    print(json.dumps(format_existing_pages(Path(args.wiki).resolve(), args.apply), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
