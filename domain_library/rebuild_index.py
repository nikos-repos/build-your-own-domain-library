#!/usr/bin/env python3
"""Regenerate index.md from the live wiki tree (idempotent).

Rebuilds the "## Extracted Concepts" section from concepts/*.md and the
"Last updated" header line; every other section's entries are preserved
as-is. Run after anything that adds/removes concept pages; audit check
WI-49 enforces full coverage.

Usage:
    domain-library run rebuild_index [--wiki PATH] [--dry-run]
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from domain_library.common import pipeline_parser


from domain_library import common as pipeline_common

SECTION_RE = re.compile(r"^## ", re.MULTILINE)


def rebuild(wiki: Path) -> str:
    index = wiki / "index.md"
    stems = sorted(p.stem for p in (wiki / "concepts").glob("*.md"))
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    if index.exists():
        text = index.read_text(encoding="utf-8", errors="replace")
    else:
        text = "# Domain Library Index\n\n> Content catalog. Read first to find relevant pages.\n> Last updated: |\n\n## Extracted Concepts\n"

    text = re.sub(r"^> Last updated:.*$", f"> Last updated: {today} | {len(stems)} concept pages", text, count=1, flags=re.MULTILINE)

    concepts_block = "## Extracted Concepts\n" + "\n".join(f"- [[{stem}]]" for stem in stems) + "\n"
    m = re.search(r"^## Extracted Concepts\s*$", text, flags=re.MULTILINE)
    if m:
        after = text[m.end():]
        nxt = SECTION_RE.search(after)
        end = m.end() + (nxt.start() if nxt else len(after))
        text = text[: m.start()] + concepts_block + text[end:]
    else:
        text = text.rstrip() + "\n\n" + concepts_block
    return text.rstrip() + "\n"


def write_index(wiki: Path) -> str:
    """Write the live concept catalog without altering other index sections."""
    text = rebuild(wiki)
    (wiki / "index.md").write_text(text, encoding="utf-8")
    return text


def main() -> None:
    ap = pipeline_parser("Regenerate index.md from concepts/")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    wiki = args.wiki
    if args.dry_run:
        print(rebuild(wiki))
        return
    new_text = write_index(wiki)
    count = new_text.count("- [[")
    pipeline_common.append_log(wiki, "sync", f"index.md regenerated ({count} linked pages)", "rebuild_index.py")
    print(f"index.md regenerated: {count} links")


if __name__ == "__main__":
    main()
