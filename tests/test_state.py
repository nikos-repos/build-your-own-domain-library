"""Pipeline state, CLI routing, and shared persistence contracts."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from domain_library.paths import repository_root

from tests.fixtures import pass_phase35_fixture, run, write_runner_state


def test_fingerprint_paths_are_stable_and_content_addressed(tmp: Path) -> None:
    from domain_library.common import fingerprint_paths

    tree = tmp / "tree"
    tree.mkdir()
    first = tree / "a.txt"
    second = tree / "b.txt"
    first.write_text("alpha", encoding="utf-8")
    second.write_text("beta", encoding="utf-8")
    standalone = tmp / "standalone.txt"
    standalone.write_text("gamma", encoding="utf-8")

    initial = fingerprint_paths([tree, standalone])
    assert initial == fingerprint_paths([standalone, tree])
    second.write_text("changed", encoding="utf-8")
    assert initial != fingerprint_paths([tree, standalone])


def test_rerun_marks_only_requested_and_later_gates_stale(tmp: Path) -> None:
    from domain_library import cli as library

    wiki = tmp / "wiki"
    slug = "book-rerun"
    root = wiki / "_meta" / "extractions" / slug
    gates = root / "gates"
    gates.mkdir(parents=True)
    records = {}
    for phase in ("3.2", "3.3", "3.4"):
        path = gates / f"phase-{phase}.json"
        record = {"phase": phase, "status": "PASS", "slug": slug, "marker": phase}
        path.write_text(json.dumps(record), encoding="utf-8")
        records[phase] = (path, record)
    (root / "pipeline-state.json").write_text(
        json.dumps(
            {
                "slug": slug,
                "status": "READY_FOR_3.5",
                "current_phase": "3.4",
                "completed_phases": ["3.2", "3.3", "3.4"],
                "gates": {phase: str(path.relative_to(wiki)) for phase, (path, _) in records.items()},
            }
        ),
        encoding="utf-8",
    )
    sentinel = wiki / "raw" / "papers" / slug / "artifact.txt"
    sentinel.parent.mkdir(parents=True)
    sentinel.write_text("preserve", encoding="utf-8")
    (wiki / "_meta" / "config").mkdir(parents=True, exist_ok=True)
    (wiki / "_meta" / "config" / "domain.json").write_text("{}", encoding="utf-8")
    previous_wiki_path = os.environ.get("WIKI_PATH")
    os.environ["WIKI_PATH"] = str(wiki)
    try:
        assert library.rerun(argparse.Namespace(slug=slug, from_phase="3.3", yes=False)) == 2
        assert json.loads(records["3.3"][0].read_text(encoding="utf-8")) == records["3.3"][1]
        assert library.rerun(argparse.Namespace(slug=slug, from_phase="3.3", yes=True)) == 0
    finally:
        if previous_wiki_path is None:
            os.environ.pop("WIKI_PATH", None)
        else:
            os.environ["WIKI_PATH"] = previous_wiki_path

    assert json.loads(records["3.2"][0].read_text(encoding="utf-8")) == records["3.2"][1]
    for phase in ("3.3", "3.4"):
        gate = json.loads(records[phase][0].read_text(encoding="utf-8"))
        assert gate["status"] == "STALE"
        assert gate["previous"] == records[phase][1]
    state = json.loads((root / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_3.3"
    assert state["completed_phases"] == ["3.2"]
    assert sentinel.read_text(encoding="utf-8") == "preserve"


def test_installed_command_works_from_a_nested_directory(tmp: Path) -> None:
    command = str(Path(sys.executable).with_name("domain-library"))
    root = repository_root(Path(__file__))
    proc = run([command, "doctor", "--no-secrets"], cwd=root / "_meta")
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_python_support_policy(tmp: Path) -> None:
    from domain_library import cli as library

    assert library.supported_python((3, 12))
    assert library.supported_python((3, 13))
    assert not library.supported_python((3, 11))


def test_cli_run_executes_phase4_and_phase5_runners(tmp: Path) -> None:
    # Regression: `domain-library run` executes runners as `python -m`, where a
    # bare sibling import crashes even though direct-path invocation works.
    wiki = tmp / "wiki"
    slug = "book-cli-run"
    pass_phase35_fixture(wiki, slug)
    proc = run([
        sys.executable, "-m", "domain_library.cli", "run", "library_phase4_merge_score",
        "--slug", slug, "--wiki", str(wiki), "--prepare", "--min-score", "3",
    ])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    root = wiki / "_meta" / "extractions" / slug
    selection = root / "phase4-user-selection.json"
    selection.write_text(json.dumps({"confirmed_slugs": ["defs-concept"]}), encoding="utf-8")
    proc = run([
        sys.executable, "-m", "domain_library.cli", "run", "library_phase4_merge_score",
        "--slug", slug, "--wiki", str(wiki), "--confirm", "--selection", str(selection),
    ])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    proc = run([
        sys.executable, "-m", "domain_library.cli", "run", "library_phase5_pages",
        "--slug", slug, "--wiki", str(wiki),
    ])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert (wiki / "concepts" / "defs-concept.md").exists()


def test_pipeline_next_routes_stale_phase_without_drift(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-stale"
    root = wiki / "_meta" / "extractions" / slug
    gates = root / "gates"
    gates.mkdir(parents=True)
    gate_paths = {}
    for phase, status in (("3.2", "PASS"), ("3.3", "STALE")):
        path = gates / f"phase-{phase}.json"
        path.write_text(json.dumps({"phase": phase, "status": status, "slug": slug}), encoding="utf-8")
        gate_paths[phase] = str(path.relative_to(wiki))
    (root / "pipeline-state.json").write_text(
        json.dumps(
            {
                "slug": slug,
                "status": "READY_FOR_3.3",
                "current_phase": "3.3",
                "completed_phases": ["3.2"],
                "gates": gate_paths,
            }
        ),
        encoding="utf-8",
    )
    proc = run_pipeline_next(wiki, slug)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert "domain-library run library_phase33_dispatch" in proc.stdout


def run_pipeline_next(wiki: Path, slug: str) -> subprocess.CompletedProcess:
    return run([sys.executable, "-m", "domain_library.next", "--wiki", str(wiki), "--slug", slug])


def test_pipeline_next_accepts_real_gate_paths(tmp: Path) -> None:
    wiki = tmp / "wiki"
    gate = write_runner_state(wiki, "book-next")
    # Sidecar artifacts in gates/ (e.g. Phase 1.5 stats) are not gates and must not drift.
    (gate.parent / "phase-1.5-stats.json").write_text('{"fidelity": 1.0}', encoding="utf-8")
    proc = run_pipeline_next(wiki, "book-next")
    assert proc.returncode == 0, proc.stderr + proc.stdout
    assert proc.stdout.count("NEXT:") == 1
    assert "domain-library run library_phase23_blocks" in proc.stdout


def test_pipeline_next_detects_missing_gate(tmp: Path) -> None:
    wiki = tmp / "wiki"
    gate = write_runner_state(wiki, "book-missing-gate")
    gate.unlink()
    proc = run_pipeline_next(wiki, "book-missing-gate")
    assert proc.returncode == 2
    assert "missing gate" in proc.stdout


def test_pipeline_next_detects_gate_phase_mismatch(tmp: Path) -> None:
    wiki = tmp / "wiki"
    write_runner_state(wiki, "book-wrong-gate", declared_phase="9")
    proc = run_pipeline_next(wiki, "book-wrong-gate")
    assert proc.returncode == 2
    assert "declares phase" in proc.stdout


def test_pipeline_next_rejects_unknown_state(tmp: Path) -> None:
    wiki = tmp / "wiki"
    write_runner_state(wiki, "book-unknown", status="MAGIC")
    proc = run_pipeline_next(wiki, "book-unknown")
    assert proc.returncode == 2
    assert "unknown status" in proc.stdout


def test_slug_traversal_rejected_before_filesystem_write(tmp: Path) -> None:
    from domain_library import common as pipeline_common
    outside = tmp / "escape"
    try:
        pipeline_common.extraction_root(tmp / "wiki", "../../escape")
    except ValueError:
        pass
    else:
        raise AssertionError("traversal slug accepted")
    assert not outside.exists()


def test_atomic_json_write_leaves_no_partial_file(tmp: Path) -> None:
    from domain_library import common as pipeline_common
    target = tmp / "state.json"
    pipeline_common.write_json(target, {"status": "PASS"})
    assert json.loads(target.read_text(encoding="utf-8"))["status"] == "PASS"
    assert list(tmp.glob(".state.json.*")) == []


def test_cost_ledger_append_and_audit_summary(tmp: Path) -> None:
    from domain_library.library_audit import cost_summary
    from domain_library.common import record_cost

    wiki = tmp / "wiki"
    slug = "book-cost"
    record_cost(wiki, slug, "1", "glm-ocr-api", "glm-ocr", tokens_in=120, tokens_out=30, pages=4)
    record_cost(wiki, slug, "3.3", "runtime", "model", tokens_in=50, tokens_out=10)
    ledger = wiki / "_meta" / "extractions" / slug / "cost-ledger.jsonl"
    assert len(ledger.read_text(encoding="utf-8").splitlines()) == 2
    summary = cost_summary(wiki, slug)
    assert summary["total_tokens_in"] == 170
    assert summary["total_tokens_out"] == 40
    assert summary["total_page_count_proxy"] == 4
    assert summary["by_phase"]["3.3"]["tokens_in"] == 50
