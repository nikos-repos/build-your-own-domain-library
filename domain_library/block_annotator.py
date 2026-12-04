#!/usr/bin/env python3
"""Annotate Domain Library chapter markdown with stable inline block IDs.

Low-level annotator behavior:
- scans chapter-like `*.md` files;
- preserves existing correct block IDs;
- annotates substantive body lines only;
- anchors each table with one block ID on its own line after the table
  (the only placement Obsidian resolves for tables);
- never annotates HTML comments (they embed as blank in Obsidian);
- keeps counters global per chapter number.

Canonical Phase 2.3 orchestration is handled by `library_phase23_blocks.py`.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from domain_library.chapter_format import (
    block_anchor,
    block_pattern,
    chapter_number_from_name,
    is_bare_fallback_chunk,
    split_frontmatter,
)


def annotatable_files(input_dir: Path, include_fallback: bool = True) -> list[Path]:
    files: list[Path] = []
    for path in sorted(input_dir.glob("*.md")):
        ch = chapter_number_from_name(path)
        if ch is None:
            continue
        if is_bare_fallback_chunk(path) and not include_fallback:
            continue
        files.append(path)
    return files


def collect_existing(files: list[Path], slug: str) -> dict[int, int]:
    pat = block_pattern(slug)
    max_seen: dict[int, int] = defaultdict(int)
    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in pat.finditer(text):
            ch = int(match.group("ch"))
            n = int(match.group("n"))
            max_seen[ch] = max(max_seen[ch], n)
    return max_seen


def should_skip_line(stripped: str) -> bool:
    if not stripped or stripped == "\f":
        return True
    if stripped.startswith("#"):
        return True
    if stripped.startswith("```"):
        return True
    # HTML comments render as nothing in Obsidian; an anchored comment is a dead embed.
    if stripped.startswith("<!--"):
        return True
    return False


def count_substantive_lines(path: Path) -> int:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    _, body = split_frontmatter(lines)
    return sum(not should_skip_line(line.strip()) for line in body)


def annotate_file(path: Path, slug: str, ch_num: int, start_counter: int) -> dict[str, Any]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
    pat = block_pattern(slug)
    out, lines = split_frontmatter(lines)
    counter = start_counter
    added = 0
    preserved = 0
    substantive = 0
    in_comment = False

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        stripped = line.strip()
        if in_comment:
            out.append(line)
            if "-->" in stripped:
                in_comment = False
            i += 1
            continue
        if stripped.startswith("<!--") and "-->" not in stripped:
            out.append(line)
            in_comment = True
            i += 1
            continue
        # A bare anchor line belongs to the block above it (e.g. a table); copy silently.
        if pat.fullmatch(stripped):
            out.append(line)
            i += 1
            continue
        if stripped.startswith("|"):
            # Obsidian resolves a table's block ID only when it sits on its own
            # line after the table, so the whole table is one addressable block.
            table_lines: list[str] = []
            while i < n and lines[i].strip().startswith("|"):
                table_lines.append(lines[i])
                i += 1
            if not table_lines[-1].endswith("\n"):
                table_lines[-1] += "\n"
            out.extend(table_lines)
            substantive += 1
            next_stripped = lines[i].strip() if i < n else ""
            if any(pat.search(t) for t in table_lines) or pat.fullmatch(next_stripped):
                preserved += 1
            else:
                counter += 1
                out.append(block_anchor(slug, ch_num, counter) + "\n")
                added += 1
            continue
        if should_skip_line(stripped):
            out.append(line)
            i += 1
            continue
        substantive += 1
        if pat.search(line):
            preserved += 1
            out.append(line)
            i += 1
            continue
        counter += 1
        out.append(line.rstrip("\n") + " " + block_anchor(slug, ch_num, counter) + "\n")
        added += 1
        i += 1

    if added:
        path.write_text("".join(out), encoding="utf-8")
    final_text = path.read_text(encoding="utf-8", errors="replace") if added else "".join(out)
    block_ids = [m["id"] for m in pat.finditer(final_text)]
    return {
        "file": str(path),
        "chapter": ch_num,
        "added": added,
        "preserved": preserved,
        "substantive_lines": substantive,
        "block_ids": len(block_ids),
        "max_block": counter,
    }


def annotate_directory(input_dir: Path, slug: str, include_fallback: bool = True) -> dict[str, Any]:
    files = annotatable_files(input_dir, include_fallback=include_fallback)
    if not files:
        return {"status": "FAIL", "error": f"No annotatable *.md files found in {input_dir}", "files": []}
    counters = collect_existing(files, slug)
    results: list[dict[str, Any]] = []
    for path in files:
        ch = chapter_number_from_name(path)
        assert ch is not None
        result = annotate_file(path, slug, ch, counters[ch])
        counters[ch] = result["max_block"]
        results.append(result)
    return {
        "status": "PASS",
        "slug": slug,
        "input_dir": str(input_dir),
        "files": results,
        "file_count": len(results),
        "total_added": sum(r["added"] for r in results),
        "total_preserved": sum(r["preserved"] for r in results),
        "total_block_ids": sum(r["block_ids"] for r in results),
        "total_substantive_lines": sum(r["substantive_lines"] for r in results),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Annotate chapter markdown files with Domain Library block IDs")
    ap.add_argument("--input-dir", required=True)
    ap.add_argument("--slug", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-fallback", action="store_true", help="exclude bare part-NNN.md fallback chunks")
    args = ap.parse_args()
    result = annotate_directory(Path(args.input_dir), args.slug, include_fallback=not args.no_fallback)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        if result["status"] != "PASS":
            print(result["error"])
        else:
            for record in result["files"]:
                print(
                    f"{Path(record['file']).name}: ch{record['chapter']:02d}, "
                    f"added={record['added']}, preserved={record['preserved']}, blocks={record['block_ids']}"
                )
            print(f"Total added: {result['total_added']}")
    raise SystemExit(0 if result["status"] == "PASS" else 1)


if __name__ == "__main__":
    main()
