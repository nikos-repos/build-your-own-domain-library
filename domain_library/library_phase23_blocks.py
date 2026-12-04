#!/usr/bin/env python3
"""Domain Library Phase 2.3 gated block annotation runner."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from domain_library.common import pipeline_parser
from typing import Any


from domain_library.block_annotator import annotate_directory
from domain_library.chapter_format import (
    chapter_number_from_name,
    discover_units,
    iter_block_candidates,
)
from domain_library.blockid_validator import duplicate_suspects

from domain_library.common import read_json, rel, utc_now, write_json
from domain_library import common as pipeline_common
from domain_library.phases import PhaseRun, run_phase


def manifest_chapter_paths(raw_root: Path, manifest: dict[str, Any]) -> list[Path]:
    chapters = manifest.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise RuntimeError("manifest has no chapters")
    paths: list[Path] = []
    for idx, chapter in enumerate(chapters, start=1):
        if not isinstance(chapter, dict):
            raise RuntimeError(f"manifest chapter #{idx} is not an object")
        file_value = chapter.get("file")
        if not isinstance(file_value, str) or not file_value:
            raise RuntimeError(f"manifest chapter #{idx} missing file")
        path = Path(file_value)
        if not path.is_absolute():
            path = raw_root / file_value
        paths.append(path)
    return paths


def validate_manifest_files(raw_root: Path, chapters_dir: Path, manifest_path: Path, slug: str) -> tuple[dict[str, Any], list[Path]]:
    if not manifest_path.exists() or manifest_path.stat().st_size == 0:
        raise FileNotFoundError(f"canonical manifest missing: {manifest_path}")
    manifest = read_json(manifest_path)
    paths = manifest_chapter_paths(raw_root, manifest)
    missing = [str(path) for path in paths if not path.exists()]
    if missing:
        raise RuntimeError(f"manifest references missing chapter files: {missing}")
    manifest_set = {p.resolve() for p in paths}
    actual_set = {p.resolve() for p in chapters_dir.glob("*.md") if ".orig." not in p.name}
    extras = sorted(actual_set - manifest_set)
    if extras:
        raise RuntimeError(f"chapters directory has markdown files not in manifest: {[str(p) for p in extras]}")
    units = discover_units(chapters_dir, slug)
    if len(units) != len(paths):
        raise RuntimeError(f"manifest has {len(paths)} files but chapter discovery found {len(units)}")
    return manifest, paths


def scan_block_ids(paths: list[Path], slug: str) -> dict[str, Any]:
    wrong: list[dict[str, Any]] = []
    mismatched_chapter: list[dict[str, Any]] = []
    occurrences: dict[str, list[dict[str, Any]]] = {}
    for path in paths:
        file_ch = chapter_number_from_name(path)
        text = path.read_text(encoding="utf-8", errors="replace")
        for index, match, valid in iter_block_candidates(text.splitlines(), slug):
            block_id = match["id"]
            location = {"file": str(path), "line": index + 1}
            if not valid:
                wrong.append({**location, "block_id": block_id})
                continue
            occurrences.setdefault(block_id, []).append(location)
            if file_ch is not None and int(match["ch"]) != file_ch:
                mismatched_chapter.append({**location, "block_id": block_id, "file_chapter": file_ch})
    duplicates = [{"block_id": block_id, "occurrences": occ} for block_id, occ in occurrences.items() if len(occ) > 1]
    return {
        "block_ids": occurrences,
        "wrong_block_ids": wrong,
        "mismatched_chapter_ids": mismatched_chapter,
        "duplicate_block_ids": duplicates,
        "unique_block_ids": len(occurrences),
    }


def validate_annotation(paths: list[Path], slug: str, annotator_report: dict[str, Any]) -> dict[str, Any]:
    scan = scan_block_ids(paths, slug)
    if scan["wrong_block_ids"]:
        raise RuntimeError(f"wrong-slug or malformed block IDs found: {scan['wrong_block_ids'][:5]}")
    if scan["mismatched_chapter_ids"]:
        raise RuntimeError(f"block IDs do not match chapter filenames: {scan['mismatched_chapter_ids'][:5]}")
    if scan["duplicate_block_ids"]:
        raise RuntimeError(f"duplicate block IDs found: {scan['duplicate_block_ids'][:5]}")

    by_file = {Path(record["file"]).resolve(): record for record in annotator_report.get("files", [])}
    missing_blocks: list[str] = []
    empty_substantive: list[str] = []
    for path in paths:
        record = by_file.get(path.resolve())
        if not record:
            missing_blocks.append(str(path))
            continue
        if int(record.get("substantive_lines", 0)) == 0:
            empty_substantive.append(str(path))
            continue
        if int(record.get("block_ids", 0)) == 0:
            missing_blocks.append(str(path))
    if missing_blocks:
        raise RuntimeError(f"substantive chapter files missing block IDs: {missing_blocks}")
    if scan["unique_block_ids"] <= 0:
        raise RuntimeError("no block IDs found after annotation")
    return {"scan": scan, "empty_substantive_files": empty_substantive}


def parse_args() -> argparse.Namespace:
    ap = pipeline_parser("Run Domain Library Phase 2.3 hard block-ID gate")
    ap.add_argument("--slug", required=True)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    wiki = args.wiki
    slug = pipeline_common.validate_slug(args.slug)
    raw_root = wiki / "raw" / "papers" / slug
    chapters_dir = raw_root / "chapters"
    manifest_path = raw_root / "manifest.json"
    report_path = raw_root / "block_annotator-report.json"

    def work(run: PhaseRun) -> dict[str, Any]:
        if not chapters_dir.exists():
            raise FileNotFoundError(f"chapters directory not found: {chapters_dir}")
        manifest, paths = validate_manifest_files(raw_root, chapters_dir, manifest_path, slug)

        pre_scan = scan_block_ids(paths, slug)
        if pre_scan["wrong_block_ids"]:
            raise RuntimeError(f"wrong-slug or malformed block IDs found before annotation: {pre_scan['wrong_block_ids'][:5]}")
        if pre_scan["mismatched_chapter_ids"]:
            raise RuntimeError(f"block IDs do not match chapter filenames before annotation: {pre_scan['mismatched_chapter_ids'][:5]}")
        if pre_scan["duplicate_block_ids"]:
            raise RuntimeError(f"duplicate block IDs found before annotation: {pre_scan['duplicate_block_ids'][:5]}")

        annotator_report = annotate_directory(chapters_dir, slug, include_fallback=False)
        if annotator_report.get("status") != "PASS":
            raise RuntimeError(str(annotator_report.get("error", "block annotator failed")))
        validation = validate_annotation(paths, slug, annotator_report)
        near_duplicates = duplicate_suspects(paths, slug)
        detailed_report = {
            **annotator_report,
            "manifest": rel(manifest_path, wiki),
            "manifest_unit_count": manifest.get("unit_count", len(paths)),
            "validation": {
                "unique_block_ids": validation["scan"]["unique_block_ids"],
                "wrong_block_ids": validation["scan"]["wrong_block_ids"],
                "mismatched_chapter_ids": validation["scan"]["mismatched_chapter_ids"],
                "duplicate_block_ids": validation["scan"]["duplicate_block_ids"],
                "empty_substantive_files": validation["empty_substantive_files"],
            },
            "duplicate_suspects": near_duplicates,
            "generated_at": utc_now(),
        }
        write_json(report_path, detailed_report)
        gate = run.passed(
            "2.3",
            {
                "chapters_dir": rel(chapters_dir, wiki),
                "manifest": rel(manifest_path, wiki),
                "report": rel(report_path, wiki),
                "phase_2_2_gate": run.previous_gate,
                "files": annotator_report["file_count"],
                "total_added": annotator_report["total_added"],
                "total_preserved": annotator_report["total_preserved"],
                "total_block_ids": annotator_report["total_block_ids"],
                "unique_block_ids": validation["scan"]["unique_block_ids"],
            },
        )
        return {
            "status": "PASS",
            "slug": slug,
            "phase_2_3_gate": gate,
            "report": rel(report_path, wiki),
            "total_block_ids": annotator_report["total_block_ids"],
        }

    print(json.dumps(run_phase("2.3", wiki, slug, work), indent=2))


if __name__ == "__main__":
    main()
