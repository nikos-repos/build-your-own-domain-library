#!/usr/bin/env python3
"""Domain Library Phase 2.4 gated image mapping and verification runner."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from domain_library.common import pipeline_parser
from typing import Any


from domain_library.image_chapter_mapper import map_chapter_images
from domain_library.resolve_ocr_output import resolve as resolve_ocr
from domain_library.verify_image_refs import verify as verify_image_refs


from domain_library.common import rel, utc_now, write_json
from domain_library import common as pipeline_common
from domain_library.phases import PhaseRun, run_phase


def parse_args() -> argparse.Namespace:
    ap = pipeline_parser("Run Domain Library Phase 2.4 hard image-ref gate")
    ap.add_argument("--slug", required=True)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    wiki = args.wiki
    slug = pipeline_common.validate_slug(args.slug)
    raw_root = wiki / "raw" / "papers" / slug
    chapters_dir = raw_root / "chapters"
    report_path = raw_root / "image-refs-report.json"

    def work(run: PhaseRun) -> dict[str, Any]:
        if not chapters_dir.exists():
            raise FileNotFoundError(f"chapters directory not found: {chapters_dir}")

        resolved = resolve_ocr(slug, wiki)
        if resolved["images_dir_required"] and not resolved["images_dir"]:
            raise RuntimeError("OCR JSON has image refs but no local OCR images directory")
        if resolved["images_dir_required"] and resolved["images_dir"] and not any(Path(resolved["images_dir"]).iterdir()):
            raise RuntimeError("OCR JSON has image refs but OCR images directory is empty")

        ocr_json = Path(resolved["json_path"])
        ocr_images_dir = Path(resolved["images_dir"]) if resolved["images_dir"] else None
        mapping = map_chapter_images(chapters_dir, ocr_images_dir, ocr_json)
        verification = verify_image_refs(chapters_dir, forbid_remote=True)
        report = run.report = {
            "status": "PASS",
            "slug": slug,
            "generated_at": utc_now(),
            "phase_2_3_gate": run.previous_gate,
            "ocr": resolved,
            "mapping": mapping,
            "verification": verification,
        }

        failures: list[str] = []
        if mapping["missing"]:
            failures.append(f"{mapping['missing']} image refs could not be copied/rebased")
        if mapping["remote_refs"]:
            failures.append(f"{mapping['remote_refs']} remote/data image refs remain before verification")
        if verification["missing"]:
            failures.append(f"{verification['missing']} local image refs do not resolve")
        if verification["remote_refs"]:
            failures.append(f"{verification['remote_refs']} remote/data image refs remain")
        if mapping["ocr_image_count"] > 0 and verification["local_refs"] == 0:
            failures.append("OCR output contains images but chapter markdown has zero local image refs")
        if failures:
            report["status"] = "FAIL"
            report["failures"] = failures
            write_json(report_path, report)
            raise RuntimeError("; ".join(failures))

        write_json(report_path, report)
        gate = run.passed(
            "2.4",
            {
                "chapters_dir": rel(chapters_dir, wiki),
                "report": rel(report_path, wiki),
                "phase_2_3_gate": run.previous_gate,
                "ocr_json": rel(ocr_json, wiki),
                "ocr_images_dir": rel(ocr_images_dir, wiki) if ocr_images_dir else "",
                "ocr_image_count": mapping["ocr_image_count"],
                "local_refs": verification["local_refs"],
                "resolved": verification["resolved"],
                "missing": verification["missing"],
                "remote_refs": verification["remote_refs"],
                "copied": mapping["copied"],
                "rewritten": mapping["rewritten"],
                "unreferenced_ocr_images": len(mapping["unreferenced_ocr_images"]),
            },
        )
        return {
            "status": "PASS",
            "slug": slug,
            "phase_2_4_gate": gate,
            "report": rel(report_path, wiki),
            "local_refs": verification["local_refs"],
            "resolved": verification["resolved"],
        }

    print(json.dumps(run_phase("2.4", wiki, slug, work, report_path=report_path), indent=2))


if __name__ == "__main__":
    main()
