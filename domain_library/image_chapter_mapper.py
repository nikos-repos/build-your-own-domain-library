#!/usr/bin/env python3
"""Map Domain Library OCR image assets into chapter markdown.

Canonical Phase 2.4 behavior:
- source OCR paths come from `resolve_ocr_output.py`;
- chapter image assets live centrally under `chapters/images/`;
- chapter markdown refs are rewritten to `images/<filename>`;
- nonlocal refs are reportable failures in the gated runner.
"""
from __future__ import annotations

import argparse
import filecmp
import json
import re
import shutil
from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import Any

from domain_library.chapter_format import IMAGE_REF_RE, parse_image_ref

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
IMAGE_KEYS = {"image_path", "img_path", "file_url", "url", "source_url", "content"}


def _image_name(ref: str) -> str:
    _, local_path = parse_image_ref(ref)
    if not local_path:
        return ""
    path = Path(local_path)
    return path.name if path.suffix.lower() in IMAGE_EXTENSIONS else ""


def _iter_ocr_image_names(obj: Any) -> Iterator[str]:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if isinstance(value, str) and key in IMAGE_KEYS and (name := _image_name(value)):
                yield name
            else:
                yield from _iter_ocr_image_names(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_ocr_image_names(item)
    elif isinstance(obj, str):
        for match in IMAGE_REF_RE.finditer(obj):
            if name := _image_name(match["ref"]):
                yield name


def collect_ocr_images(json_path: Path, images_dir: Path | None = None) -> set[str]:
    names = set(_iter_ocr_image_names(json.loads(json_path.read_text(encoding="utf-8"))))
    if images_dir and images_dir.exists():
        names.update(
            path.name for path in images_dir.iterdir()
            if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
        )
    return names


def chapter_files(chapters_dir: Path) -> list[Path]:
    return sorted(p for p in chapters_dir.glob("*.md") if ".orig." not in p.name)


def _resolve_source(path: Path, md: Path, ocr_images_dir: Path | None) -> Path | None:
    candidate = md.parent / path
    if candidate.is_file():
        return candidate
    if ocr_images_dir:
        if len(path.parts) > 1 and not path.is_absolute() and ".." not in path.parts:
            candidate = ocr_images_dir / path
            if candidate.is_file():
                return candidate
        candidate = ocr_images_dir / path.name
        if candidate.is_file():
            return candidate
    return None


def _reserve_destination(source: Path, target: Path, reservations: dict[Path, Path]) -> tuple[Path, bool]:
    """Pick a collision-free target, including copies planned only in dry-run.

    @cc [label:product] chapter-image-collisions
    Different assets cannot replace each other because their basenames match.
    An existing destination can be reused when it already has the wanted bytes.
    """
    for suffix in count(1):
        candidate = target if suffix == 1 else target.with_name(f"{target.stem}-{suffix}{target.suffix}")
        reserved = reservations.get(candidate)
        if reserved is not None:
            if reserved == source:
                return candidate, False
            continue
        if candidate.is_symlink() and candidate.resolve() != source:
            continue
        if candidate.exists():
            if not candidate.is_file():
                continue
            if candidate.resolve() != source and not filecmp.cmp(source, candidate, shallow=False):
                continue
            reservations[candidate] = source
            return candidate, False
        reservations[candidate] = source
        return candidate, True


def map_chapter_images(
    chapters_dir: Path,
    ocr_images_dir: Path | None,
    ocr_json: Path | None = None,
    *,
    central_dir_name: str = "images",
    dry_run: bool = False,
) -> dict[str, Any]:
    if not chapters_dir.exists():
        raise FileNotFoundError(f"chapters directory not found: {chapters_dir}")
    central_dir = chapters_dir / central_dir_name
    ocr_images = collect_ocr_images(ocr_json, ocr_images_dir) if ocr_json and ocr_json.exists() else set()
    files = chapter_files(chapters_dir)
    updates: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    remote: list[dict[str, Any]] = []
    copied = 0
    rewritten = 0
    refs_seen: set[str] = set()
    reservations: dict[Path, Path] = {}

    for md in files:
        text = md.read_text(encoding="utf-8", errors="replace")
        changed = False

        def replace(match: re.Match[str]) -> str:
            nonlocal copied, rewritten, changed
            cleaned, local_path = parse_image_ref(match["ref"])
            if local_path is None:
                remote.append({"file": str(md), "ref": cleaned})
                return match.group(0)
            path = Path(local_path)
            if not path.name:
                missing.append({"file": str(md), "ref": cleaned, "reason": "empty ref"})
                return match[0]
            source = _resolve_source(path, md, ocr_images_dir)
            if source is None:
                missing.append({"file": str(md), "ref": cleaned, "reason": "missing"})
                return match[0]
            refs_seen.add(path.name)
            target, needs_copy = _reserve_destination(source.resolve(), central_dir / path.name, reservations)
            new_ref = f"{central_dir_name}/{target.name}"
            if needs_copy and not dry_run:
                central_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                copied += 1
            if cleaned != new_ref:
                rewritten += 1
                changed = True
                updates.append({"file": str(md), "old_ref": cleaned, "new_ref": new_ref, "source": str(source), "target": str(target)})
                return f"![{match['alt']}]({new_ref})"
            return match.group(0)

        new_text = IMAGE_REF_RE.sub(replace, text)
        if changed and not dry_run:
            md.write_text(new_text, encoding="utf-8")

    unreferenced_ocr = sorted(ocr_images - refs_seen)
    return {
        "status": "PASS" if not missing and not remote else "FAIL",
        "chapters_dir": str(chapters_dir),
        "central_images_dir": str(central_dir),
        "chapter_files": len(files),
        "ocr_images_dir": str(ocr_images_dir) if ocr_images_dir else "",
        "ocr_json": str(ocr_json) if ocr_json else "",
        "ocr_image_count": len(ocr_images),
        "chapter_image_refs": len(reservations) + len(missing) + len(remote),
        "copied": copied,
        "rewritten": rewritten,
        "missing": len(missing),
        "remote_refs": len(remote),
        "missing_refs": missing,
        "remote": remote,
        "updates": updates,
        "unreferenced_ocr_images": unreferenced_ocr,
        "dry_run": dry_run,
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Copy/rebase OCR image refs into chapter-local images directory")
    ap.add_argument("--slug", required=True, help="Book slug")
    ap.add_argument("--images-dir", required=True, help="Resolved OCR imgs/ directory")
    ap.add_argument("--json-output", required=True, help="Resolved OCR JSON output file")
    ap.add_argument("--chapters-dir", required=True, help="Chapters directory")
    ap.add_argument("--central-dir-name", default="images", help="Chapter image directory name; default: images")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    result = map_chapter_images(
        Path(args.chapters_dir),
        Path(args.images_dir) if args.images_dir else None,
        Path(args.json_output) if args.json_output else None,
        central_dir_name=args.central_dir_name,
        dry_run=args.dry_run,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(f"Image mapping: refs={result['chapter_image_refs']} copied={result['copied']} rewritten={result['rewritten']} missing={result['missing']} remote={result['remote_refs']}")
        if result["ocr_image_count"]:
            print(f"OCR images: {result['ocr_image_count']} unreferenced={len(result['unreferenced_ocr_images'])}")
    raise SystemExit(0 if result["status"] == "PASS" else 2)


if __name__ == "__main__":
    main()
