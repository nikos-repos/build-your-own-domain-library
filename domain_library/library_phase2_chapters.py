#!/usr/bin/env python3
"""Domain Library Phase 2.1/2.2 gated chapter runner.

Phase 2.1 detects chapter boundaries from `book_fidelity.md` or a canonical
`chapter-boundaries.json`. Phase 2.2 writes chapter files, validates extraction
units, and records hard gate/state artifacts.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from domain_library.common import pipeline_parser
from typing import Any


from domain_library.chapter_splitter import split_chapters
from domain_library.chapter_format import discover_units


from domain_library.common import gate_path, read_json, rel
from domain_library import common as pipeline_common
from domain_library.phases import Halt, PhaseRun, run_phase

# Gate fields write_gate sets itself; a restored PASS record keeps everything else.
GATE_METADATA = ("phase", "status", "slug", "generated_at", "input_fingerprints")


def PHASE_INPUTS(wiki: Path, slug: str, boundaries: Path | None = None) -> list[Path]:
    raw_root = wiki / "raw" / "papers" / slug
    default_boundaries = raw_root / "chapter-boundaries.json"
    return [raw_root / "book_fidelity.md"] + ([boundaries] if boundaries else ([default_boundaries] if default_boundaries.exists() else []))


def unchanged_records(wiki: Path, slug: str, inputs: list[Path], chapters_dir: Path, manifest_path: Path) -> dict[str, tuple[str, dict[str, Any]]]:
    """Phase -> (gate status on disk, PASS record) for 2.1 and 2.2 when nothing needs re-splitting, else {}.

    Each gate must be PASS, or STALE over a PASS record (`domain-library rerun`), with
    the current input fingerprints, and the chapters + manifest must still be valid.
    """
    if not all(path.exists() for path in inputs):
        return {}
    fingerprints = pipeline_common.fingerprint_paths(inputs)
    records: dict[str, tuple[str, dict[str, Any]]] = {}
    for phase in ("2.1", "2.2"):
        path = gate_path(wiki, slug, phase)
        if not path.exists():
            return {}
        record = gate = read_json(path)
        while record.get("status") == "STALE" and isinstance(record.get("previous"), dict):
            record = record["previous"]
        if record.get("status") != "PASS" or record.get("input_fingerprints") != fingerprints:
            return {}
        records[phase] = (str(gate.get("status")), record)
    try:
        validate_manifest(manifest_path, chapters_dir, slug)
    except (OSError, ValueError, RuntimeError):
        return {}
    return records


def nonempty_dir(path: Path) -> bool:
    return path.exists() and any(path.iterdir())


def remove_existing_output(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)


def validate_manifest(manifest_path: Path, chapters_dir: Path, slug: str, expected_units: int | None = None) -> dict[str, Any]:
    if not manifest_path.exists() or manifest_path.stat().st_size == 0:
        raise FileNotFoundError(f"manifest not written: {manifest_path}")
    manifest = read_json(manifest_path)
    chapters = manifest.get("chapters")
    if not isinstance(chapters, list) or not chapters:
        raise RuntimeError(f"manifest has no chapters: {manifest_path}")
    if expected_units is not None and len(chapters) != expected_units:
        raise RuntimeError(f"expected {expected_units} units but manifest has {len(chapters)}")

    missing: list[str] = []
    for ch in chapters:
        if not isinstance(ch, dict):
            raise RuntimeError("manifest chapter entry is not an object")
        file_value = ch.get("file")
        if not isinstance(file_value, str) or not file_value:
            raise RuntimeError("manifest chapter entry missing file")
        path = Path(file_value)
        if not path.is_absolute():
            path = manifest_path.parent / file_value
        if not path.exists():
            missing.append(file_value)
    if missing:
        raise RuntimeError(f"manifest references missing chapter files: {missing}")

    units = discover_units(chapters_dir, slug)
    if not units:
        raise RuntimeError(f"no extraction units discovered in {chapters_dir}")
    if len(units) != len(chapters):
        raise RuntimeError(f"manifest has {len(chapters)} chapters but discovered {len(units)} units")
    return {
        "manifest": manifest,
        "units": [u.__dict__ for u in units],
        "unit_count": len(units),
    }


def parse_expected_units(boundaries_path: Path | None) -> int | None:
    if not boundaries_path or not boundaries_path.exists():
        return None
    data = json.loads(boundaries_path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and data.get("expected_units") is not None:
        return int(data["expected_units"])
    if isinstance(data, dict) and isinstance(data.get("chapters"), list):
        return len(data["chapters"])
    return None


def parse_args() -> argparse.Namespace:
    ap = pipeline_parser("Run Domain Library Phase 2.1 + 2.2 hard gates")
    ap.add_argument("--slug", required=True)
    ap.add_argument("--boundaries", help="Canonical chapter-boundaries.json; defaults to raw/papers/<slug>/chapter-boundaries.json when present")
    ap.add_argument("--force", action="store_true", help="Replace a non-empty chapters directory")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    wiki = args.wiki
    slug = pipeline_common.validate_slug(args.slug)
    raw_root = wiki / "raw" / "papers" / slug
    book_fidelity = raw_root / "book_fidelity.md"
    chapters_dir = raw_root / "chapters"
    manifest_path = raw_root / "manifest.json"
    default_boundaries = raw_root / "chapter-boundaries.json"
    boundaries_path = Path(args.boundaries).resolve() if args.boundaries else (default_boundaries if default_boundaries.exists() else None)
    phase_inputs = PHASE_INPUTS(wiki, slug, boundaries_path)

    records = {} if args.force else unchanged_records(wiki, slug, phase_inputs, chapters_dir, manifest_path)
    if records and all(status == "PASS" for status, _record in records.values()):
        print("SKIP (unchanged)")
        return

    def work(run: PhaseRun) -> dict[str, Any]:
        def result(**extra: Any) -> dict[str, Any]:
            return {
                "status": "PASS",
                "slug": slug,
                "phase_2_1_gate": run.gates["2.1"],
                "phase_2_2_gate": run.gates["2.2"],
                "manifest": rel(manifest_path, wiki),
                "chapters_dir": rel(chapters_dir, wiki),
                **extra,
            }

        if records:
            # A rerun marked unchanged outputs STALE: restore their PASS records instead of re-splitting.
            for phase, (status, record) in records.items():
                if status != "PASS":
                    run.passed(phase, {k: v for k, v in record.items() if k not in GATE_METADATA}, inputs=phase_inputs)
            return result(unchanged=True)

        if not book_fidelity.exists() or book_fidelity.stat().st_size == 0:
            raise FileNotFoundError(f"book_fidelity.md missing or empty: {book_fidelity}")
        if nonempty_dir(chapters_dir) and not args.force:
            raise FileExistsError(f"chapters directory is non-empty; rerun with --force to replace: {chapters_dir}")
        if args.force:
            remove_existing_output(chapters_dir)

        expected_units = parse_expected_units(boundaries_path)
        try:
            manifest = split_chapters(book_fidelity, chapters_dir, slug, boundaries_path, manifest_path, force=False)
        except RuntimeError as exc:
            if boundaries_path is not None:
                raise
            # Automatic detection failed. Sources without chapter headings (articles,
            # essays) are expected input, not a pipeline failure: the state stays as
            # it is so writing chapter-boundaries.json and rerunning just works.
            raise Halt(
                f"{exc}\nState unchanged ({run.state.get('status')}). Create "
                f"raw/papers/{slug}/chapter-boundaries.json with TOC-derived line_start "
                "entries, then rerun this phase."
            ) from exc
        if expected_units is not None and manifest["unit_count"] != expected_units:
            raise RuntimeError(f"expected {expected_units} units but splitter wrote {manifest['unit_count']}")

        run.passed(
            "2.1",
            {
                "book_fidelity": rel(book_fidelity, wiki),
                "boundaries_file": rel(boundaries_path, wiki) if boundaries_path else "",
                "detection_method": manifest["detection_method"],
                "unit_count": manifest["unit_count"],
                "phase_1_5_gate": run.previous_gate,
            },
            inputs=phase_inputs,
        )
        validation = validate_manifest(manifest_path, chapters_dir, slug, expected_units)
        run.passed(
            "2.2",
            {
                "chapters_dir": rel(chapters_dir, wiki),
                "manifest": rel(manifest_path, wiki),
                "unit_count": validation["unit_count"],
                "units": validation["units"],
            },
            inputs=phase_inputs,
        )
        return result()

    print(json.dumps(run_phase("2.1", wiki, slug, work), indent=2))


if __name__ == "__main__":
    main()
