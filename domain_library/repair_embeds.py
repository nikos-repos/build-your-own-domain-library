#!/usr/bin/env python3
"""One-shot (re-runnable) repair: normalize every block embed/link in wiki
pages to the canonical form defined in _meta/contracts/PAGE_SCHEMA.md "Embeds & Evidence
Links" — vault-absolute chapter path + `#^block-id`.

Handles every malformation class produced by earlier pipeline generations:

1. `![[source#^[id]]]` / `[[source#^[id]]]`  bracket-literal prompt template
2. `![[<id>]]`                               block ID used as a note name
3. `![[source#^id]]`, `![[<book-slug>#^id]]`, `![[ch08#^id]]`,
   partial paths, `.md`-suffixed targets      any non-canonical target

The owning chapter file is looked up by scanning `raw/papers/*/chapters/*.md`
for `^id` anchors. Unresolved evidence IDs are rendered as inline code
(`` `^id` `` *(unresolved source block)*). Ordinary links to other notes
are left unchanged.

Non-embed evidence links get a short alias `|^chNN-NNNN` when none is present.
Evidence embeds render content, so they need no alias.

Usage:
    domain-library run repair_embeds --wiki . --pages 'concepts/*.md'            # dry run
    domain-library run repair_embeds --wiki . --pages 'concepts/*.md' --apply
"""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from domain_library.chapter_format import iter_block_definitions
from domain_library.common import pipeline_parser, write_json

from domain_library.wiki_integrity import (
    VaultIndex,
    build_vault_index,
    iter_block_links,
    render_block_link,
    resolve_target,
    short_anchor,
    vault_ref,
)


def build_block_map(wiki: Path) -> dict[str, str]:
    """block_id -> canonical vault-absolute target (no .md), chapters only."""
    refs: dict[str, str] = {}
    for chapters in sorted(wiki.glob("raw/papers/*/chapters")):
        for md in sorted(chapters.glob("*.md")):
            if ".orig." in md.name:
                continue
            ref = vault_ref(md, wiki)
            for match in iter_block_definitions(md.read_text(encoding="utf-8", errors="replace")):
                refs.setdefault(match["id"], ref)
    return refs


def repair_text(text: str, index: VaultIndex, refs: dict[str, str], stats: Counter, unresolved: Counter) -> str:
    parts = []
    cursor = 0
    for link in iter_block_links(text, include_legacy=True):
        evidence = link.is_evidence or bool(link.malformation)
        ref = refs.get(link.anchor)
        if not link.malformation:
            _, path = resolve_target(index, link.target)
            if path is not None:
                if index.is_chapter(path):
                    if ".orig." not in path.name:
                        target = vault_ref(path, index.wiki)
                        if not evidence or ref == target or link.anchor in index.anchors(path):
                            ref = target
                elif not evidence or link.anchor in index.anchors(path):
                    continue
        if ref is None:
            if not evidence:
                continue
            unresolved[link.anchor] += 1
            stats["unresolved_to_code"] += 1
            repaired = f"`^{link.anchor}` *(unresolved source block)*"
        else:
            alias = link.alias
            if evidence:
                alias = None if link.embed else alias or f"^{short_anchor(link.anchor)}"
            repaired = render_block_link(ref, link.anchor, embed=link.embed, alias=alias)
            stats["already_canonical" if repaired == link.raw else "rewritten"] += 1
        parts.extend((text[cursor:link.start], repaired))
        cursor = link.end
    if not parts:
        return text
    parts.append(text[cursor:])
    return "".join(parts)


def main() -> None:
    ap = pipeline_parser("Normalize block embeds/links to canonical chapter-path form")
    ap.add_argument("--pages", nargs="*", default=["concepts/*.md"])
    ap.add_argument("--apply", action="store_true", help="Write changes (default: dry run)")
    ap.add_argument("--json-out", help="Write repair stats JSON here")
    args = ap.parse_args()

    wiki = args.wiki
    index = build_vault_index(wiki)
    refs = build_block_map(wiki)
    stats: Counter = Counter()
    unresolved: Counter = Counter()
    changed_files = 0
    files: list[Path] = []
    for pattern in args.pages:
        files.extend(p for p in wiki.glob(pattern) if p.suffix == ".md")

    for f in sorted(files):
        original = f.read_text(encoding="utf-8", errors="replace")
        repaired = repair_text(original, index, refs, stats, unresolved)
        if repaired != original:
            changed_files += 1
            if args.apply:
                f.write_text(repaired, encoding="utf-8")

    summary = {
        "mode": "apply" if args.apply else "dry-run",
        "known_block_anchors": len(refs),
        "files_scanned": len(files),
        "files_changed": changed_files,
        "stats": dict(stats),
        "unresolved_unique_ids": len(unresolved),
        "unresolved_total_occurrences": sum(unresolved.values()),
        "unresolved_examples": [bid for bid, _n in unresolved.most_common(10)],
    }
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        write_json(out, summary)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
