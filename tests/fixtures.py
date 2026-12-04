"""Build scratch wikis and invoke the pipeline in contract tests."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from domain_library.paths import default_wiki, repository_root
from domain_library.phases import PHASE_IDS, status_after


def seed_prerequisite_state(wiki: Path, slug: str, completed_through: str) -> None:
    """Seed the prerequisite PASS gates and state through the given phase."""
    root = wiki / "_meta" / "extractions" / slug
    gates_dir = root / "gates"
    gates_dir.mkdir(parents=True, exist_ok=True)
    completed = PHASE_IDS[:PHASE_IDS.index(completed_through) + 1]
    gates = {}
    # These fixtures assume intake has already completed; skip the Phase 1 gate.
    for phase in completed[1:]:
        gate = gates_dir / f"phase-{phase}.json"
        gate.write_text(json.dumps({"phase": phase, "status": "PASS", "slug": slug}), encoding="utf-8")
        gates[phase] = str(gate)
    (root / "pipeline-state.json").write_text(
        json.dumps({
            "slug": slug,
            "status": status_after(completed_through),
            "current_phase": completed_through,
            "completed_phases": completed,
            "gates": gates,
        }),
        encoding="utf-8",
    )


def run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    root = str(repository_root(Path(__file__)))
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=30, env=env)


def write_phase23_fixture(wiki: Path, slug: str, *, wrong_block: bool = False, fallback: bool = False) -> Path:
    raw = wiki / "raw" / "papers" / slug
    chapters = raw / "chapters"
    chapters.mkdir(parents=True)
    seed_prerequisite_state(wiki, slug, "2.2")
    if fallback:
        chapter_file = chapters / "part-001.md"
        chapter_file.write_text("Fallback paragraph\n", encoding="utf-8")
        manifest_file = "chapters/part-001.md"
        unit_id = "ch00-part001"
    else:
        chapter_file = chapters / "ch-01-concept.md"
        existing = " ^other-book-ch01-0001" if wrong_block else ""
        chapter_file.write_text(
            "---\ntitle: Concept\n---\n# Concept\nConcept paragraph" + existing + "\n| value | meaning |\n|---|---|\n| 1 | beta |\n",
            encoding="utf-8",
        )
        manifest_file = "chapters/ch-01-concept.md"
        unit_id = "ch01"
    (raw / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "slug": slug,
                "unit_count": 1,
                "chapters": [
                    {"chapter": 1, "unit_id": unit_id, "title": "Concept", "file": manifest_file, "source_lines": [1, 4], "lines": 4}
                ],
            }
        ),
        encoding="utf-8",
    )
    return raw


def write_phase24_fixture(wiki: Path, slug: str, *, remote: bool = False, zero_refs: bool = False) -> Path:
    raw = wiki / "raw" / "papers" / slug
    chapters = raw / "chapters"
    ocr = raw / "glmocr_output"
    imgs = ocr / "imgs"
    chapters.mkdir(parents=True)
    imgs.mkdir(parents=True)
    seed_prerequisite_state(wiki, slug, "2.3")
    (imgs / "fig-001.png").write_bytes(b"image")
    if remote:
        chapter_text = "# Concept\n![Remote](https://example.com/fig.png) ^{}-ch01-0001\n".format(slug)
    elif zero_refs:
        chapter_text = "# Concept\nNo image refs here. ^{}-ch01-0001\n".format(slug)
    else:
        chapter_text = "# Concept\n![Figure](imgs/fig-001.png) ^{}-ch01-0001\n".format(slug)
    (chapters / "ch-01-concept.md").write_text(chapter_text, encoding="utf-8")
    (raw / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "slug": slug,
                "unit_count": 1,
                "chapters": [{"chapter": 1, "unit_id": "ch01", "title": "Concept", "file": "chapters/ch-01-concept.md"}],
            }
        ),
        encoding="utf-8",
    )
    (ocr / "combined.json").write_text(
        json.dumps(
            {
                "ok": True,
                "text": "![Figure](imgs/fig-001.png)",
                "layout_details": [[{"label": "image", "image_path": "imgs/fig-001.png", "index": 0}]],
            }
        ),
        encoding="utf-8",
    )
    (ocr / "book.md").write_text("![Figure](imgs/fig-001.png)\n", encoding="utf-8")
    return raw


def write_phase30_fixture(wiki: Path, slug: str, *, marker: bool = False, resolved_log: bool = False) -> Path:
    raw = wiki / "raw" / "papers" / slug
    chapters = raw / "chapters"
    images = chapters / "images"
    chapters.mkdir(parents=True)
    images.mkdir()
    seed_prerequisite_state(wiki, slug, "2.4")
    (images / "fig-001.png").write_bytes(b"image")
    marker_text = " VISION_CHART_NEEDED" if marker else ""
    (chapters / "ch-01-concept.md").write_text(
        f"# Concept\n![Figure](images/fig-001.png){marker_text} ^{slug}-ch01-0001\nConcept text ^{slug}-ch01-0002\n",
        encoding="utf-8",
    )
    if resolved_log:
        out = wiki / "_meta" / "extractions" / slug / "team-ch01"
        out.mkdir(parents=True)
        marker_id = "ch01-L0002-VISION_CHART_NEEDED-1"
        (out / "orchestrator-vision-enrichment.md").write_text(
            "\n".join(
                [
                    f"# Orchestrator Vision Enrichment — {slug} / ch01",
                    "",
                    "status: pass",
                    f"slug: {slug}",
                    "unit_id: ch01",
                    f"chapter_file: {chapters / 'ch-01-concept.md'}",
                    "marker_count: 1",
                    "local_image_ref_count: 1",
                    "",
                    "## Local image refs",
                    "- line 2: `images/fig-001.png` -> `resolved`",
                    "",
                    "## Vision markers",
                    f"### {marker_id}",
                    "status: resolved",
                    f"chapter: {chapters / 'ch-01-concept.md'}",
                    "line: 2",
                    "marker: VISION_CHART_NEEDED",
                    f"block_id: {slug}-ch01-0001",
                    "image_ref: images/fig-001.png",
                    "evidence: The local chart image was inspected and contains a simple line plot.",
                    "patch: Retain existing chapter text; no OCR correction needed.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
    return raw


def write_phase31_fixture(wiki: Path, slug: str, *, wrong_block: bool = False, duplicate: bool = False, split_part: bool = False) -> Path:
    raw = wiki / "raw" / "papers" / slug
    chapters = raw / "chapters"
    chapters.mkdir(parents=True)
    seed_prerequisite_state(wiki, slug, "3.0")
    team = wiki / "_meta" / "extractions" / slug / ("team-ch08-part02" if split_part else "team-ch01")
    team.mkdir(parents=True)
    (team / "orchestrator-vision-enrichment.md").write_text("status: pass\n## Local image refs\n- none\n", encoding="utf-8")
    if split_part:
        (chapters / "ch-08-risk-part2.md").write_text(
            f"Risk models should not assume stability across regimes. ^{slug}-ch08-0003\n",
            encoding="utf-8",
        )
    elif wrong_block:
        (chapters / "ch-01-concept.md").write_text(
            f"A concept is defined as a named idea. ^other-slug-ch01-0001\n",
            encoding="utf-8",
        )
    elif duplicate:
        (chapters / "ch-01-concept.md").write_text(
            f"A concept is defined as a named idea. ^{slug}-ch01-0001\nDuplicate sentence. ^{slug}-ch01-0001\n",
            encoding="utf-8",
        )
    else:
        (chapters / "ch-01-concept.md").write_text(
            f"A concept is defined as a named idea in a source. ^{slug}-ch01-0001\n"
            f"$x_t = r_t - b_t$ ^{slug}-ch01-0002\n"
            f"However, this estimate is unstable in small samples. ^{slug}-ch01-0003\n",
            encoding="utf-8",
        )
    return raw


def write_phase32_oversize_fixture(wiki: Path, slug: str, *, marker: bool = False, split_part: bool = False) -> Path:
    raw = wiki / "raw" / "papers" / slug
    chapters = raw / "chapters"
    chapters.mkdir(parents=True)
    seed_prerequisite_state(wiki, slug, "3.0")
    chapter_num = 8 if split_part else 1
    unit_id = "ch08-part02" if split_part else "ch01"
    filename = "ch-08-risk-part2.md" if split_part else "ch-01-concept.md"
    team = wiki / "_meta" / "extractions" / slug / f"team-{unit_id}"
    team.mkdir(parents=True)
    body: list[str] = []
    if marker:
        images = chapters / "images"
        images.mkdir()
        (images / "fig-001.png").write_bytes(b"image")
        body.append(f"![Figure](images/fig-001.png) VISION_CHART_NEEDED ^{slug}-ch{chapter_num:02d}-0001\n")
        marker_id = f"{unit_id}-L0001-VISION_CHART_NEEDED-1"
        (team / "orchestrator-vision-enrichment.md").write_text(
            "\n".join(
                [
                    f"# Orchestrator Vision Enrichment — {slug} / {unit_id}",
                    "",
                    "status: pass",
                    f"slug: {slug}",
                    f"unit_id: {unit_id}",
                    f"chapter_file: {chapters / filename}",
                    "marker_count: 1",
                    "local_image_ref_count: 1",
                    "",
                    "## Local image refs",
                    "- line 1: `images/fig-001.png` -> `resolved`",
                    "",
                    "## Vision markers",
                    f"### {marker_id}",
                    "status: resolved",
                    f"chapter: {chapters / filename}",
                    "line: 1",
                    "marker: VISION_CHART_NEEDED",
                    f"block_id: {slug}-ch{chapter_num:02d}-0001",
                    "image_ref: images/fig-001.png",
                    "evidence: The image was inspected and contains a chart.",
                    "patch: Keep the source text unchanged.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        start = 2
    else:
        (team / "orchestrator-vision-enrichment.md").write_text("status: pass\n## Local image refs\n- none\n", encoding="utf-8")
        start = 1
    for idx in range(start, 46):
        body.append(f"Concept line {idx} defines a useful concept. ^{slug}-ch{chapter_num:02d}-{idx:04d}\n")
    (chapters / filename).write_text("".join(body), encoding="utf-8")
    return raw


def write_domain_config(wiki: Path, lane_count: int | None = None) -> None:
    """Give a scratch wiki the repo's shipped domain config, optionally only its first `lane_count` lanes."""
    config = json.loads((default_wiki() / "_meta" / "config" / "domain.json").read_text(encoding="utf-8"))
    config["lanes"] = config["lanes"][:lane_count]
    path = wiki / "_meta" / "config" / "domain.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(config), encoding="utf-8")


def prepare_phase33_fixture(wiki: Path, slug: str) -> Path:
    raw = write_phase31_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase31_source_index", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    proc = run([sys.executable, "-m", "domain_library.library_phase32_size_split", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    write_domain_config(wiki)
    os.environ["AGENT_PROFILE_DIR"] = str(default_wiki() / "agents" / "library-workers")
    return raw


def dispatch_result_for_plan(slug: str, plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": slug,
        "tasks": [
            {
                "id": task["id"],
                "job_id": f"runtime-job-{task['id']}",
                "runtime_task_id": f"native-task-{task['id']}",
                "runtime": "test-runtime",
                "model": "test-provider/test-model",
            }
            for task in plan["tasks"]
        ],
    }


def record_phase33_fixture(wiki: Path, slug: str) -> Path:
    raw = prepare_phase33_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase33_dispatch", "--slug", slug, "--wiki", str(wiki), "--prepare"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    plan = json.loads((wiki / "_meta" / "extractions" / slug / "specialist-dispatch-plan.json").read_text(encoding="utf-8"))
    write_phase34_outputs(wiki, slug)
    result_path = wiki / "_meta" / "extractions" / slug / "dispatch-result.json"
    result_path.write_text(json.dumps(dispatch_result_for_plan(slug, plan)), encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.library_phase33_dispatch", "--slug", slug, "--wiki", str(wiki), "--record", "--dispatch-result", str(result_path)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return raw


def write_phase34_outputs(wiki: Path, slug: str, *, omit_lane: str | None = None, invalid_schema_lane: str | None = None) -> None:
    report = json.loads((wiki / "_meta" / "extractions" / slug / "specialist-dispatch-report.json").read_text(encoding="utf-8"))
    ref = f"raw/papers/{slug}/chapters/ch-01-concept"
    bodies = {
        "defs": f"## Executive Summary\nConcept summary cites ^{slug}-ch01-0001.\n\n## Author's Words\n> \"A concept is defined as a named idea in a source.\"\n\n> \"The excess-return mapping is preserved as a source-grounded formula fixture.\"\n\n— Ch. 1, blocks ^{slug}-ch01-0001 and ^{slug}-ch01-0002\n\n> ![[{ref}#^{slug}-ch01-0001]]\n\n## Rich Definitions\nDefinition analysis cites ^{slug}-ch01-0001.\n",
        "math": f"## Author's Formulation\n$$x_t = r_t - b_t$$\n— block ^{slug}-ch01-0002\n> ![[{ref}#^{slug}-ch01-0002]]\n",
        "examples": f"## Specific Example\nThe benchmark excess-return example cites ^{slug}-ch01-0001.\n\n## Figures and Diagrams\nNo explicit figures are given by the authors in this chapter; see ^{slug}-ch01-0001.\n\n## Implementation Details\nNo explicit implementation details are given by the authors in this chapter; see ^{slug}-ch01-0002.\n",
        "warnings": f"## Author's Warnings\n### 1. Small Sample Instability [Sensitivity: High]\n> \"However, this estimate is unstable in small samples.\"\n— block ^{slug}-ch01-0003\n\n## Limitations and Counter-Arguments\nThe formula boundary is unstable in small samples; see ^{slug}-ch01-0003.\n",
        "context": f"## Historical / Empirical Context\n- No explicit named historical references are given; closest evidence is ^{slug}-ch01-0001.\n\n## Calibration Data Sources\n| Parameter | Empirical Source | Data Type | Key Finding |\n|---|---|---|---|\n| x_t | source block ^{slug}-ch01-0002 | formula | excess return mapping |\n\n## Relations\n- extracted_from::[[{ref}#^{slug}-ch01-0001]]\n  - Concept comes from the source definition.\n- informed_by::[[{ref}#^{slug}-ch01-0002]]\n  - Formula context informs the node.\n- validated_by::[[{ref}#^{slug}-ch01-0003]]\n  - Caveat constrains confidence.\n",
    }
    for task in report["tasks"]:
        lane = task["lane"]
        if lane == omit_lane:
            (wiki / task["markdown_output"]).unlink(missing_ok=True)
            (wiki / task["schema_output"]).unlink(missing_ok=True)
            continue
        md = wiki / task["markdown_output"]
        md.parent.mkdir(parents=True, exist_ok=True)
        md.write_text(bodies[lane], encoding="utf-8")
        schema = wiki / task["schema_output"]
        schema.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "source": slug,
            "chapter": 1,
            "chapter_title": "Concept",
            "extracted_at": "2026-06-08T00:00:00+00:00",
            "concepts": [
                {
                    "slug": f"{lane}-concept",
                    "name": f"{lane} concept",
                    "definitions": [
                        {
                            "chapter": 1,
                            "chapter_title": "Concept",
                            "definition": "Concept is defined as source-grounded a named idea in a source in this test fixture.",
                            "block_id": f"{slug}-ch01-0001",
                        }
                    ],
                    "examples": [],
                    "warnings": [],
                    "formulas": [],
                    "block_ids": [f"{slug}-ch01-0001"],
                    "cross_references": [],
                    "confidence": 0.7,
                    "concepts_per_100_lines": 1.0,
                    "chapters": [1],
                }
            ],
            "entities": [],
            "formulas": [],
            "claims": [],
        }
        if lane == invalid_schema_lane:
            data["concepts"][0]["definitions"][0]["definition"] = "short"
        schema.write_text(json.dumps(data), encoding="utf-8")


def pass_phase34_fixture(wiki: Path, slug: str) -> Path:
    raw = record_phase33_fixture(wiki, slug)
    write_phase34_outputs(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase34_verify", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return raw


def pass_phase35_fixture(wiki: Path, slug: str) -> Path:
    raw = pass_phase34_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase35_presentations", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return raw


def pass_phase4_fixture(wiki: Path, slug: str, selected: list[str] | None = None) -> Path:
    raw = pass_phase35_fixture(wiki, slug)
    proc = run([
        sys.executable,
        "-m", "domain_library.library_phase4_merge_score",
        "--slug",
        slug,
        "--wiki",
        str(wiki),
        "--prepare",
        "--min-score",
        "3",
    ])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    root = wiki / "_meta" / "extractions" / slug
    selection = root / "phase4-user-selection.json"
    selection.write_text(json.dumps({"confirmed_slugs": selected or ["defs-concept", "math-concept"]}), encoding="utf-8")
    proc = run([
        sys.executable,
        "-m", "domain_library.library_phase4_merge_score",
        "--slug",
        slug,
        "--wiki",
        str(wiki),
        "--confirm",
        "--selection",
        str(selection),
    ])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    return raw


def integrity_fixture(tmp: Path) -> Path:
    wiki = tmp / "wiki"
    chapters = wiki / "raw" / "papers" / "book-x" / "chapters"
    chapters.mkdir(parents=True)
    (chapters / "ch-01-intro.md").write_text("Concept line. ^book-x-ch01-0001\nBeta line. ^book-x-ch01-0002\n", encoding="utf-8")
    (wiki / "concepts").mkdir(parents=True)
    return wiki


def write_runner_state(wiki: Path, slug: str, *, status: str = "READY_FOR_2.3", gate_phase: str = "2.2", declared_phase: str | None = None) -> Path:
    root = wiki / "_meta" / "extractions" / slug
    gate = root / "gates" / f"phase-{gate_phase}.json"
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({"phase": declared_phase or gate_phase, "status": "PASS", "slug": slug}), encoding="utf-8")
    (root / "pipeline-state.json").write_text(json.dumps({"slug": slug, "status": status, "current_phase": gate_phase, "completed_phases": [gate_phase], "gates": {gate_phase: str(gate.relative_to(wiki))}}), encoding="utf-8")
    return gate


