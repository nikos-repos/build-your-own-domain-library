#!/usr/bin/env python3
"""On-disk chapter Markdown: unit names, frontmatter, and Obsidian anchors."""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple


_BLOCK_SLUG = r"[A-Za-z0-9][A-Za-z0-9._-]*"
_CHAPTER_STEM = re.compile(r"ch(?:apter)?[-_]?(\d+)(?:[-_].*)?\Z", re.IGNORECASE)
_PART_TOKEN = re.compile(r"(?:^|[-_])part[-_]?(\d+)(?=[-_]|\Z)", re.IGNORECASE)
IMAGE_REF_RE = re.compile(r"!\[(?P<alt>[^\]\r\n]*)\]\((?P<ref>[^)\r\n]+)\)")
_NONLOCAL_IMAGE_PREFIXES = ("http:", "https:", "data:", "mailto:")


def parse_image_ref(raw: str) -> tuple[str, str | None]:
    """Return the readable destination and its local filesystem path, if any.

    @cc [label:product] chapter-image-destination
    HTTP, HTTPS, data, and mailto are nonlocal regardless of scheme casing.
    A local filesystem path excludes the destination's query and fragment.
    """
    ref = raw.strip().strip('"').strip("'")
    if " " in ref and not ref.startswith(("/", "./", "../")):
        ref = ref.split()[0]
    if ref.lower().startswith(_NONLOCAL_IMAGE_PREFIXES):
        return ref, None
    return ref, ref.split("#", 1)[0].split("?", 1)[0]


def _anchor_pattern(slug: str, chapter_width: int, counter_width: int) -> re.Pattern[str]:
    return re.compile(rf"\^(?P<id>{slug}-ch(?P<ch>\d{{{chapter_width},}})-(?P<n>\d{{{counter_width},}}))\b")


_BLOCK_CANDIDATE = _anchor_pattern(_BLOCK_SLUG, 1, 1)


def block_pattern(slug: str | None = None) -> re.Pattern[str]:
    """Match canonical chapter anchors, optionally restricted to the source slug.

    @cc [label:product] chapter-anchor-width
    Chapter and counter widths are minimums: chapter 100 and counter 10000
    keep their full numbers. A short number may look like an anchor but is
    not valid evidence.
    """
    return _anchor_pattern(_BLOCK_SLUG if slug is None else re.escape(slug), 2, 4)


def block_anchor(slug: str, chapter: int, counter: int) -> str:
    return f"^{slug}-ch{chapter:02d}-{counter:04d}"


def iter_block_definitions(text: str, slug: str | None = None) -> Iterator[re.Match[str]]:
    """Find source anchors, not caret references inside chapter links."""
    for match in block_pattern(slug).finditer(text):
        start, end = match.span()
        if (start == 0 or text[start - 1] != "#") and (end == len(text) or text[end].isspace()):
            yield match



def iter_block_candidates(lines: Iterable[str], slug: str) -> Iterator[tuple[int, re.Match[str], bool]]:
    """Yield zero-based line positions, anchor-like matches, and same-slug validity."""
    pattern = block_pattern(slug)
    for index, line in enumerate(lines):
        for match in _BLOCK_CANDIDATE.finditer(line):
            yield index, match, pattern.fullmatch(match[0]) is not None


def block_text(lines: list[str], index: int, match: re.Match[str]) -> str:
    """Return the text an inline or standalone anchor addresses."""
    text = lines[index][:match.start()].strip()
    if text or lines[index].strip() != match[0]:
        return text
    start, end = _preceding_block_span(lines, index)
    if start == end:
        return ""
    if not lines[start].lstrip().startswith("|"):
        return lines[start].strip()
    return "\n".join(lines[start:end])


def _preceding_block_span(lines: list[str], end: int) -> tuple[int, int]:
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    if end == 0:
        return 0, 0
    start = end - 1
    if lines[start].lstrip().startswith("|"):
        while start > 0 and lines[start - 1].lstrip().startswith("|"):
            start -= 1
    return start, end


def anchored_table_spans(lines: list[str]) -> Iterator[tuple[int, int]]:
    """Yield the half-open body-line ranges of indivisible anchored tables.

    @cc [label:product] chapter-table-anchor-span
    The standalone anchor and any intervening blank lines belong to the
    table above it; a chapter split must keep them together.
    """
    pattern = block_pattern()
    for index, line in enumerate(lines):
        if line.lstrip().startswith("^") and pattern.fullmatch(line.strip()):
            start, end = _preceding_block_span(lines, index)
            if start < end and lines[start].lstrip().startswith("|"):
                yield start, index + 1


def split_frontmatter(lines: list[str]) -> tuple[list[str], list[str]]:
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                return lines[:index + 1], lines[index + 1:]
    return [], lines


def parse_frontmatter(frontmatter: list[str]) -> dict[str, str]:
    """Read the scalar fields emitted by the chapter writers."""
    fields: dict[str, str] = {}
    for raw in frontmatter[1:-1]:
        key, separator, value = raw.partition(":")
        if not separator or not (key := key.strip()):
            continue
        value = value.strip()
        if value.startswith('"'):
            try:
                fields[key] = json.loads(value)
                continue
            except json.JSONDecodeError:
                pass
        fields[key] = value.strip('"').strip("'")
    return fields


def render_frontmatter(fields: dict[str, str | int]) -> str:
    """Render the scalar chapter frontmatter in the caller's field order."""
    return "---\n" + "".join(
        f"{key}: {value if key in ('chapter', 'ingested') else json.dumps(value, ensure_ascii=False)}\n"
        for key, value in fields.items()
    ) + "---\n"


def chapter_filename(title: str, chapter: int, kind: str = "chapter") -> str:
    safe = re.sub(r"[^\w\s-]", "", title).strip().lower()
    safe = (re.sub(r"[-\s]+", "-", safe).strip("-") or "untitled")[:60]
    suffix = f"-part{chapter:02d}" if kind == "part" else ""
    return f"ch-{chapter:02d}-{safe}{suffix}.md"


def is_bare_fallback_chunk(path: Path) -> bool:
    return _PART_TOKEN.fullmatch(path.stem) is not None


def part_number(path: Path) -> int | None:
    stem = path.stem
    for match in _PART_TOKEN.finditer(stem):
        if match.end() == len(stem):
            return int(match[1])
    return None


def part_path_for(path: Path, part_num: int) -> Path:
    if part_number(path) is not None:
        raise ValueError(f"refusing nested split of already-parted unit: {path.name}")
    return path.with_name(f"{path.stem}-part{part_num:02d}{path.suffix or '.md'}")


def _unit_id(chapter: int, part: int | None) -> str:
    return f"ch{chapter:02d}" + (f"-part{part:02d}" if part is not None else "")


def chapter_number_from_name(path: Path, *, include_fallback: bool = False) -> int | None:
    parsed = parse_unit(path)
    if parsed is not None:
        return parsed[0]
    if include_fallback and is_bare_fallback_chunk(path):
        return 0
    return None


class ExtractionUnit(NamedTuple):
    """Fields compare in this order, so units sort by chapter, then part."""
    sort_chapter: int
    sort_part: int
    unit_id: str
    chapter_num: int
    part_num: int | None
    filename: str
    chapter_path: str
    output_dir: str


def parse_unit(path: Path) -> tuple[int, int | None, str] | None:
    if path.suffix != ".md" or ".orig." in path.name:
        return None
    if match := _CHAPTER_STEM.fullmatch(path.stem):
        chapter = int(match[1])
        part = part_number(path)
        return chapter, part, _unit_id(chapter, part)
    return None


def discover_units(chapters_dir: str | Path, slug: str = "") -> list[ExtractionUnit]:
    """Discover canonical chapter units, rejecting fixed-size fallback files.

    @cc [label:product] canonical-chapter-units
    Bare part-NNN files are not canonical units, even beside valid chapters.
    Standalone legacy annotation can still read those files as chapter zero.
    """
    root = Path(chapters_dir)
    units: list[ExtractionUnit] = []
    seen: set[str] = set()
    for path in sorted(root.glob("*.md")):
        if is_bare_fallback_chunk(path):
            raise ValueError(f"bare fallback chunk is forbidden in canonical chapter discovery: {path.name}")
        parsed = parse_unit(path)
        if not parsed:
            continue
        ch, part, unit_id = parsed
        if unit_id in seen:
            raise ValueError(f"duplicate extraction unit id {unit_id!r} from {path.name}")
        seen.add(unit_id)
        rel_chapter = str(path)
        output_dir = f"_meta/extractions/{slug}/team-{unit_id}" if slug else f"team-{unit_id}"
        units.append(
            ExtractionUnit(
                sort_chapter=ch,
                sort_part=part or 0,
                unit_id=unit_id,
                chapter_num=ch,
                part_num=part,
                filename=path.name,
                chapter_path=rel_chapter,
                output_dir=output_dir,
            )
        )
    return sorted(units)


def main() -> None:
    ap = argparse.ArgumentParser(description="Discover Domain Library extraction units")
    ap.add_argument("--chapters-dir", required=True)
    ap.add_argument("--slug", default="")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    units = discover_units(args.chapters_dir, args.slug)
    if args.json:
        print(json.dumps([u._asdict() for u in units], indent=2))
    else:
        for u in units:
            part = f" part={u.part_num}" if u.part_num is not None else ""
            print(f"{u.unit_id}\tch={u.chapter_num}{part}\t{u.filename}\t{u.output_dir}")


if __name__ == "__main__":
    main()
