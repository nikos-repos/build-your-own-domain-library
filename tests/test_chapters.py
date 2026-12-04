"""Chapter, image, vision, source-index, and size-splitting contracts."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from domain_library import library_phase31_source_index as phase31
from domain_library.chapter_format import discover_units
from domain_library.verify_image_refs import verify as verify_images

from tests.fixtures import (
    run,
    seed_prerequisite_state,
    write_phase23_fixture,
    write_phase24_fixture,
    write_phase30_fixture,
    write_phase31_fixture,
    write_phase32_oversize_fixture,
)


def test_phase2_manual_boundaries_write_gates(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase2"
    raw = wiki / "raw" / "papers" / slug
    raw.mkdir(parents=True)
    seed_prerequisite_state(wiki, slug, "1.5")
    (raw / "book_fidelity.md").write_text(
        "# Front Matter\nfront\n## 1 Concept\nconcept\n## 2 Beta\nbeta\n",
        encoding="utf-8",
    )
    (raw / "chapter-boundaries.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "slug": slug,
                "expected_units": 3,
                "chapters": [
                    {"chapter": 0, "kind": "frontmatter", "title": "Front Matter", "line_start": 1, "filename": "ch-00-frontmatter.md"},
                    {"chapter": 1, "title": "Concept", "line_start": 3},
                    {"chapter": 2, "title": "Beta", "line_start": 5},
                ],
            }
        ),
        encoding="utf-8",
    )
    proc = run([sys.executable, "-m", "domain_library.library_phase2_chapters", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    manifest = json.loads((raw / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["detection_method"] == "manual-boundaries"
    assert manifest["unit_count"] == 3
    assert [c["unit_id"] for c in manifest["chapters"]] == ["ch00", "ch01", "ch02"]
    assert (wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.1.json").exists()
    gate22 = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.2.json").read_text(encoding="utf-8"))
    assert gate22["status"] == "PASS"
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_2.3"

    before = {
        path: path.read_bytes()
        for path in (
            raw / "manifest.json",
            wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.1.json",
            wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.2.json",
            wiki / "_meta" / "extractions" / slug / "pipeline-state.json",
        )
    }
    second = run([sys.executable, "-m", "domain_library.library_phase2_chapters", "--slug", slug, "--wiki", str(wiki)])
    assert second.returncode == 0, second.stderr + second.stdout
    assert "SKIP (unchanged)" in second.stdout
    assert {path: path.read_bytes() for path in before} == before


def test_chapter_splitter_rejects_fallback(tmp: Path) -> None:
    source = tmp / "book_fidelity.md"
    output = tmp / "chapters"
    source.write_text("plain text\nwithout chapter markers\n", encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.chapter_splitter", "--input", str(source), "--output", str(output), "--slug", "fallback-book"])
    assert proc.returncode == 2
    assert not list(output.glob("*.md")) if output.exists() else True


def test_phase2_refuses_existing_chapters(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-existing"
    raw = wiki / "raw" / "papers" / slug
    chapters = raw / "chapters"
    chapters.mkdir(parents=True)
    (chapters / "ch-01-old.md").write_text("old block id ^book-existing-ch01-0001\n", encoding="utf-8")
    seed_prerequisite_state(wiki, slug, "1.5")
    (raw / "book_fidelity.md").write_text("# Front Matter\nfront\n## 1 Concept\nconcept\n", encoding="utf-8")
    (raw / "chapter-boundaries.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "slug": slug,
                "expected_units": 2,
                "chapters": [
                    {"chapter": 0, "kind": "frontmatter", "title": "Front Matter", "line_start": 1, "filename": "ch-00-frontmatter.md"},
                    {"chapter": 1, "title": "Concept", "line_start": 3},
                ],
            }
        ),
        encoding="utf-8",
    )
    proc = run([sys.executable, "-m", "domain_library.library_phase2_chapters", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    assert (chapters / "ch-01-old.md").read_text(encoding="utf-8").startswith("old block id")

def test_phase2_recovers_from_detection_failure_and_failed_state(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-recovery"
    raw = wiki / "raw" / "papers" / slug
    raw.mkdir(parents=True)
    seed_prerequisite_state(wiki, slug, "1.5")
    (raw / "book_fidelity.md").write_text("Intro para.\n\nBody one.\n\nBody two.\n\nEnd.\n", encoding="utf-8")
    state_file = wiki / "_meta" / "extractions" / slug / "pipeline-state.json"
    runner = ["-m", "domain_library.library_phase2_chapters"]

    # Article-shaped source: detection failure is an instructive stop, not a FAIL.
    proc = run([sys.executable, *runner, "--slug", slug, "--wiki", str(wiki)])
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert proc.returncode == 2
    assert state["status"] == "READY_FOR_2.1", state
    assert "chapter-boundaries.json" in proc.stderr

    # A genuine failure (bad boundaries) records FAILED but keeps prior gate records.
    (raw / "chapter-boundaries.json").write_text(
        json.dumps({"expected_units": 3, "chapters": [{"chapter": 1, "title": "Only One", "line_start": 1}]}),
        encoding="utf-8",
    )
    proc = run([sys.executable, *runner, "--slug", slug, "--wiki", str(wiki)])
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert proc.returncode == 2
    assert state["status"] == "FAILED"
    assert "1.5" in state["gates"], state["gates"]

    # Fixing the cause and rerunning the same phase from FAILED must succeed.
    (raw / "chapter-boundaries.json").write_text(
        json.dumps({
            "expected_units": 2,
            "chapters": [
                {"chapter": 1, "title": "Part One", "line_start": 1},
                {"chapter": 2, "title": "Part Two", "line_start": 3},
            ],
        }),
        encoding="utf-8",
    )
    proc = run([sys.executable, *runner, "--slug", slug, "--wiki", str(wiki)])
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert state["status"] == "READY_FOR_2.3"

def test_phase23_runner_writes_gate_and_report(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-blocks"
    raw = write_phase23_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase23_blocks", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    text = (raw / "chapters" / "ch-01-concept.md").read_text(encoding="utf-8")
    assert "^book-blocks-ch01-0001" in text
    assert "|---|---| ^book-blocks" not in text
    report = json.loads((raw / "block_annotator-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["total_block_ids"] >= 2
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.3.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_2.4"
    second = run([sys.executable, "-m", "domain_library.library_phase23_blocks", "--slug", slug, "--wiki", str(wiki)])
    assert second.returncode == 0, second.stderr + second.stdout
    second_report = json.loads((raw / "block_annotator-report.json").read_text(encoding="utf-8"))
    assert second_report["total_added"] == 0


def test_phase23_reports_near_duplicate_headers_and_audit_requires_ack(tmp: Path) -> None:
    from domain_library.library_audit import LibraryAudit

    wiki = tmp / "wiki"
    slug = "book-near-duplicate"
    raw = write_phase23_fixture(wiki, slug)
    header = "## Repeated header explains the same source context with enough words to make a five word shingle signature stable and comparable"
    (raw / "chapters" / "ch-01-concept.md").write_text(
        f"{header} ^{slug}-ch01-0001\n{header} ^{slug}-ch01-0002\nA supporting body sentence is annotated by the runner.\n",
        encoding="utf-8",
    )
    proc = run([sys.executable, "-m", "domain_library.library_phase23_blocks", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads((raw / "block_annotator-report.json").read_text(encoding="utf-8"))
    suspect = {"a": f"{slug}-ch01-0001", "b": f"{slug}-ch01-0002", "similarity": 1.0}
    assert suspect in report["duplicate_suspects"]

    def audit_for(ack: set[str]) -> dict:
        audit = LibraryAudit(slug, wiki, tmp / "audit.json", ack=ack)
        for name in dir(audit):
            if name.startswith("check_") and name != "check_ch05_duplicate_block_suspects":
                setattr(audit, name, lambda: None)
        audit.run_all()
        return audit.generate_report()

    unacknowledged = audit_for(set())
    assert not unacknowledged["overall_pass"]
    assert any(check["id"] == f"DUP_{suspect['a']}_{suspect['b']}" and not check["passed"] for check in unacknowledged["checks"])
    acknowledged = audit_for({f"DUP_{suspect['a']}_{suspect['b']}"})
    assert acknowledged["overall_pass"]


def test_phase23_rejects_wrong_slug_block_ids(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-wrong-blocks"
    raw = write_phase23_fixture(wiki, slug, wrong_block=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase23_blocks", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    assert not (raw / "block_annotator-report.json").exists()
    text = (raw / "chapters" / "ch-01-concept.md").read_text(encoding="utf-8")
    assert "^book-wrong-blocks-ch01-" not in text
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.3.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"


def test_phase23_rejects_fallback_chunks(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-fallback-blocks"
    raw = write_phase23_fixture(wiki, slug, fallback=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase23_blocks", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    assert "^book-fallback-blocks-ch00-" not in (raw / "chapters" / "part-001.md").read_text(encoding="utf-8")

def test_phase24_runner_copies_rewrites_and_gates(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-images"
    raw = write_phase24_fixture(wiki, slug)
    combined_path = raw / "glmocr_output" / "combined.json"
    combined = json.loads(combined_path.read_text(encoding="utf-8"))
    combined.update(
        {
            "engine": "firecrawl-pdf-inspector",
            "fallback_engine": "glm-ocr-api",
            "page_count": 2,
            "pages": [
                {"page": 1, "engine": "firecrawl-pdf-inspector", "status": "accepted"},
                {"page": 2, "engine": "glm-ocr-api", "status": "fallback"},
            ],
            "layout_details": [
                [{"label": "text", "native_label": "firecrawl_pdf_inspector", "content": "native text", "index": 0}],
                [{"label": "image", "image_path": "imgs/fig-001.png", "index": 0}],
            ],
        }
    )
    combined_path.write_text(json.dumps(combined), encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.library_phase24_images", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    chapter = raw / "chapters" / "ch-01-concept.md"
    text = chapter.read_text(encoding="utf-8")
    assert "](images/fig-001.png)" in text
    assert (raw / "chapters" / "images" / "fig-001.png").read_bytes() == b"image"
    report = json.loads((raw / "image-refs-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["verification"]["resolved"] == 1
    assert report["ocr"]["engine"] == "firecrawl-pdf-inspector"
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.4.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.0"
    second = run([sys.executable, "-m", "domain_library.library_phase24_images", "--slug", slug, "--wiki", str(wiki)])
    assert second.returncode == 0, second.stderr + second.stdout
    second_report = json.loads((raw / "image-refs-report.json").read_text(encoding="utf-8"))
    assert second_report["mapping"]["copied"] == 0
    assert second_report["mapping"]["rewritten"] == 0


def test_phase24_rejects_remote_refs(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-remote-images"
    raw = write_phase24_fixture(wiki, slug, remote=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase24_images", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    report = json.loads((raw / "image-refs-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert report["verification"]["remote_refs"] == 1
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-2.4.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"


def test_phase24_requires_refs_when_ocr_has_images(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-zero-image-refs"
    raw = write_phase24_fixture(wiki, slug, zero_refs=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase24_images", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    report = json.loads((raw / "image-refs-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert report["mapping"]["ocr_image_count"] == 1
    assert report["verification"]["local_refs"] == 0


def test_phase30_no_markers_writes_pass_logs(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-vision-clean"
    raw = write_phase30_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase30_vision", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    log = wiki / "_meta" / "extractions" / slug / "team-ch01" / "orchestrator-vision-enrichment.md"
    assert log.exists()
    text = log.read_text(encoding="utf-8")
    assert "status: pass" in text
    assert "## Local image refs" in text
    assert "images/fig-001.png" in text
    report = json.loads((raw / "vision-enrichment-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["marker_count"] == 0
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.0.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.1"


def test_phase30_unresolved_marker_fails(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-vision-unresolved"
    raw = write_phase30_fixture(wiki, slug, marker=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase30_vision", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    log = wiki / "_meta" / "extractions" / slug / "team-ch01" / "orchestrator-vision-enrichment.md"
    assert "status: unresolved" in log.read_text(encoding="utf-8")
    report = json.loads((raw / "vision-enrichment-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert report["marker_count"] == 1
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.0.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"


def test_phase30_accepts_resolved_marker_log(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-vision-resolved"
    raw = write_phase30_fixture(wiki, slug, marker=True, resolved_log=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase30_vision", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads((raw / "vision-enrichment-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["marker_count"] == 1
    assert report["resolved_markers"] == 1
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.1"

def test_phase31_writes_source_index_gate_and_json(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-source-index"
    raw = write_phase31_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    index = wiki / "_meta" / "extractions" / slug / "team-ch01" / "orchestrator-source-index.md"
    text = index.read_text(encoding="utf-8")
    assert "**Total block IDs indexed:** 3" in text
    assert "<!-- source_index_json" in text
    assert "book-source-index-ch01-0001" in text
    assert "book-source-index-ch01-0002" in text
    assert "book-source-index-ch01-0003" in text
    report = json.loads((raw / "source-index-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["total_block_ids"] == 3
    assert report["units"][0]["category_counts"]["Definitions"] == 1
    assert report["units"][0]["category_counts"]["Formulas"] == 1
    assert report["units"][0]["category_counts"]["Warnings / Caveats"] == 1
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.1.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.2"


def test_phase31_classifier_regression(tmp: Path) -> None:
    cases = {
        r"$x_t = r_t - b_t$": "Formulas",
        "import pandas as pd": "Examples / Figures",
        "Market maker: A firm that continuously quotes both sides.": "Definitions",
        "However, this estimate is unstable in small samples.": "Warnings / Caveats",
        "According to prior research, the effect persists.": "Historical / Empirical References",
        "Figure 2 shows the fitted values.": "Examples / Figures",
        "# Methods": "Transitional / Structural",
        "A policy contains rules that govern choices whenever several options remain available to the decision maker.": "Definitions",
    }
    assert {text: phase31.classify(text) for text in cases} == cases
    assert phase31.classify("See [[related-concept]] and [Author, 2020].") != "Formulas"
    assert phase31.classify("This repeatable method remains useful to a decision maker across many ordinary situations.") != "Examples / Figures"


def test_phase31_rejects_wrong_slug_blocks(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-source-wrong"
    raw = write_phase31_fixture(wiki, slug, wrong_block=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    report = json.loads((raw / "source-index-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert "wrong-slug" in "\n".join(report["failures"])
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.1.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"

def test_phase31_rejects_duplicate_block_ids(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-source-duplicate"
    raw = write_phase31_fixture(wiki, slug, duplicate=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    report = json.loads((raw / "source-index-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert "duplicate" in "\n".join(report["failures"])
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.1.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"



def test_phase31_supports_split_part_units(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-source-part"
    raw = write_phase31_fixture(wiki, slug, split_part=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    index = wiki / "_meta" / "extractions" / slug / "team-ch08-part02" / "orchestrator-source-index.md"
    assert index.exists()
    assert f"{slug}-ch08-0003" in index.read_text(encoding="utf-8")
    report = json.loads((raw / "source-index-report.json").read_text(encoding="utf-8"))
    assert report["units"][0]["unit_id"] == "ch08-part02"


def test_phase32_noop_writes_gate(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-size-noop"
    raw = write_phase31_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    proc = run([sys.executable, "-m", "domain_library.library_phase32_size_split", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads((raw / "size-split-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["action"] == "no-op"
    assert report["split_count"] == 0
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.2.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.3"


def test_phase32_splits_and_regenerates_indexes(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-size-split"
    raw = write_phase32_oversize_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    proc = run([sys.executable, "-m", "domain_library.library_phase32_size_split", "--slug", slug, "--wiki", str(wiki), "--max-lines", "25"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    report = json.loads((raw / "size-split-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["action"] == "split"
    assert report["overlap"] == 0
    assert report["post_unit_count"] > report["pre_unit_count"]
    assert (raw / "chapters" / "ch-01-concept.orig.md").exists()
    assert not (wiki / "_meta" / "extractions" / slug / "team-ch01").exists()
    assert (wiki / "_meta" / "extractions" / slug / "team-ch01-part01" / "orchestrator-source-index.md").exists()
    source_report = json.loads((raw / "source-index-report.json").read_text(encoding="utf-8"))
    assert source_report["status"] == "PASS"
    assert source_report["unique_block_ids"] == 45
    assert all(item["lines"] <= 25 for item in report["units"])
    state = json.loads((wiki / "_meta" / "extractions" / slug / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.3"


def test_phase32_inherits_resolved_vision_markers(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-size-vision"
    raw = write_phase32_oversize_fixture(wiki, slug, marker=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    proc = run([sys.executable, "-m", "domain_library.library_phase32_size_split", "--slug", slug, "--wiki", str(wiki), "--max-lines", "25"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    vision_report = json.loads((raw / "vision-enrichment-report.json").read_text(encoding="utf-8"))
    assert vision_report["status"] == "PASS"
    assert vision_report["marker_count"] == 1
    assert vision_report["resolved_markers"] == 1
    inherited = (wiki / "_meta" / "extractions" / slug / "team-ch01-part01" / "orchestrator-vision-enrichment.md").read_text(encoding="utf-8")
    assert "status: resolved" in inherited
    assert "The image was inspected" in inherited


def test_phase32_rejects_nested_oversized_parts(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-size-nested"
    raw = write_phase32_oversize_fixture(wiki, slug, split_part=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    proc = run([sys.executable, "-m", "domain_library.library_phase32_size_split", "--slug", slug, "--wiki", str(wiki), "--max-lines", "25"])
    assert proc.returncode == 2
    report = json.loads((raw / "size-split-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert "already split units" in "\n".join(report["failures"])
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-3.2.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"


def test_units_do_not_collapse_parts(tmp: Path) -> None:
    ch = tmp / "chapters"; ch.mkdir()
    for name in ["ch-08-risk.md", "ch-08-risk-part2.md"]:
        (ch / name).write_text("text\n", encoding="utf-8")
    ids = [u.unit_id for u in discover_units(ch, "slug")]
    assert ids == ["ch08", "ch08-part02"]
    (ch / "part-001.md").write_text("text\n", encoding="utf-8")
    try:
        discover_units(ch, "slug")
    except ValueError as exc:
        assert "bare fallback chunk" in str(exc)
    else:
        raise AssertionError("canonical discovery accepted a bare fallback chunk")


def test_block_annotator_scans_fallback_chunks(tmp: Path) -> None:
    ch = tmp / "chapters"; ch.mkdir()
    (ch / "part-001.md").write_text("# Fallback\n\nConcept paragraph\nBeta paragraph\n", encoding="utf-8")
    (ch / "part-002.md").write_text("Gamma paragraph\n", encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.block_annotator", "--input-dir", str(ch), "--slug", "slug", "--json"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    text = "\n".join(p.read_text(encoding="utf-8") for p in sorted(ch.glob("*.md")))
    assert "^slug-ch00-0001" in text
    assert "^slug-ch00-0003" in text


def test_image_verifier_detects_missing(tmp: Path) -> None:
    ch = tmp / "chapters"; ch.mkdir()
    (ch / "ch-01.md").write_text("ok ![](images/a.png) bad ![](images/missing.png)\n", encoding="utf-8")
    (ch / "images").mkdir()
    (ch / "images" / "a.png").write_bytes(b"x")
    out = verify_images(ch)
    assert out["resolved"] == 1
    assert out["missing"] == 1
