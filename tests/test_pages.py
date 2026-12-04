"""Concept scoring, page publication, formatting, and audit contracts."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from domain_library import scoring_layer, wiki_integrity

from tests.fixtures import integrity_fixture, pass_phase35_fixture, pass_phase4_fixture, run


def test_phase5_format_page_round_trip_preserves_obsidian_and_latex(tmp: Path) -> None:
    from domain_library import wiki_integrity as page_format

    page = """---
title: Formatter
---

# Formatter

![[raw/papers/book/chapters/ch-01#^book-ch01-0001]]

Evidence: `^book-ch01-0001`

$$
E = mc^2
$$
"""
    expected_anchor_count = len(page_format.OBSIDIAN_BLOCK_ANCHOR_RE.findall(page))
    formatted = page_format.format_page(page)
    assert page_format.format_page(formatted) == formatted
    assert len(page_format.OBSIDIAN_EMBED_OPEN_RE.findall(formatted)) == 1
    assert len(page_format.OBSIDIAN_BLOCK_ANCHOR_RE.findall(formatted)) == expected_anchor_count
    assert "$$\nE = mc^2\n$$" in formatted


def test_format_pages_runner_previews_then_applies(tmp: Path) -> None:
    from domain_library.format_pages import format_existing_pages

    wiki = tmp / "wiki"
    page = wiki / "concepts" / "page.md"
    page.parent.mkdir(parents=True)
    page.write_text("# Page", encoding="utf-8")
    preview = format_existing_pages(wiki, False)
    assert preview == {"mode": "dry-run", "files_scanned": 1, "files_changed": 1}
    assert page.read_text(encoding="utf-8") == "# Page"
    applied = format_existing_pages(wiki, True)
    assert applied == {"mode": "apply", "files_scanned": 1, "files_changed": 1}
    assert page.read_text(encoding="utf-8") == "# Page\n"


def test_phase5_marks_inferred_claims(tmp: Path) -> None:
    from domain_library import library_phase5_pages as phase5

    block_id = "book-marker-ch01-0001"
    presentation = phase5.Presentation(
        unit_id="ch01",
        path=tmp / "team-ch01-presentation.md",
        text="",
        sections={"Author's Words": "Source sentence.", "Rich Definitions": "Definition text."},
        block_ids={block_id},
        embeds=[block_id],
    )
    page = phase5.render_page(
        "book-marker",
        "domain-library",
        {
            "slug": "marker-concept",
            "name": "Marker Concept",
            "confidence": 0.7,
            "block_ids": [block_id],
            "claims": [{"text": "The source supports this interpretation.", "block_id": block_id, "confidence": "INFERRED"}],
        },
        [presentation],
        [block_id],
        {block_id: "raw/papers/book-marker/chapters/ch-01"},
    )
    assert "⚠ **Inferred claim:** The source supports this interpretation." in page



def test_phase4_downweights_and_groups_ambiguous_claims(tmp: Path) -> None:
    from domain_library import library_phase4_merge_score as phase4

    claims = [
        {
            "lane": "defs",
            "block_id": "book-score-ch01-0001",
            "text": "This claim needs review.",
            "confidence": "AMBIGUOUS",
            "effective_confidence": "AMBIGUOUS",
            "reason": "",
        }
    ]
    scored = [{"slug": "score-concept", "score": 5, "block_ids": ["book-score-ch01-0001"]}]
    phase4.downweight_ambiguous_claims(scored, claims)
    assert scored[0]["score"] == 4
    packet = {
        "slug": "book-score",
        "clean_candidate_count": 1,
        "total_scored_concepts": 1,
        "rationales": [],
        "needs_human_eyes": claims,
    }
    assert "## Needs human eyes" in phase4.render_rationale_markdown(packet)


def inject_source_index_comment_marker(wiki: Path, slug: str) -> None:
    """Regression fixture: source-index block text may contain literal `-->`."""
    index_path = wiki / "_meta" / "extractions" / slug / "team-ch01" / "orchestrator-source-index.md"
    text = index_path.read_text(encoding="utf-8")
    marker = "<!-- source_index_json"
    start = text.find(marker)
    end = text.rfind("-->")
    assert start >= 0 and end > start
    payload = json.loads(text[start + len(marker):end].strip())
    payload["blocks"][0]["text"] = "Concept text may contain a literal --> marker from OCR comments."
    index_path.write_text(text[: start + len(marker)] + "\n" + json.dumps(payload, ensure_ascii=False) + "\n" + text[end:], encoding="utf-8")




def test_phase4_prepare_scores_filters_and_awaits_confirmation(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase4-prepare"
    pass_phase35_fixture(wiki, slug)
    inject_source_index_comment_marker(wiki, slug)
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
    report = json.loads((root / "phase4-scoring-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "AWAITING_USER_CONFIRMATION"
    assert report["candidate_count"] == 5
    assert (root / "master-scored.json").exists()
    assert (root / "master-top-clean.json").exists()
    assert (root / "concept-selection-candidates.md").exists()
    assert (root / "concept-selection-rationale-packet.json").exists()
    assert (root / "concept-selection-rationale-packet.md").exists()
    candidates = json.loads((root / "concept-selection-candidates.json").read_text(encoding="utf-8"))
    rationale = json.loads((root / "concept-selection-rationale-packet.json").read_text(encoding="utf-8"))
    assert candidates["rationale_packet_json"] == f"_meta/extractions/{slug}/concept-selection-rationale-packet.json"
    assert report["rationale_packet_json"] == f"_meta/extractions/{slug}/concept-selection-rationale-packet.json"
    assert rationale["lesson_candidate"] == "L-010"
    assert rationale["rationale_count"] == report["total_scored_concepts"]
    assert len(rationale["rationales"]) == report["total_scored_concepts"]
    assert {row["status"] for row in rationale["rationales"]} == {"included"}
    assert all(row["strongest_block_ids"] for row in rationale["rationales"])
    block_report = json.loads((root / "blockid-validation-report.json").read_text(encoding="utf-8"))
    assert block_report["valid"] is True
    assert (root / "_blockid_valid").exists()
    gate = json.loads((root / "gates" / "phase-4.json").read_text(encoding="utf-8"))
    assert gate["status"] == "AWAITING_USER_CONFIRMATION"
    state = json.loads((root / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "AWAITING_USER_CONFIRMATION"


def test_phase4_confirm_writes_pass_gate(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase4-confirm"
    pass_phase35_fixture(wiki, slug)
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
    selection.write_text(json.dumps({"confirmed_slugs": ["defs-concept", "math-concept"]}), encoding="utf-8")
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
    confirmation = json.loads((root / "phase4-confirmation.json").read_text(encoding="utf-8"))
    assert confirmation["status"] == "PASS"
    assert confirmation["selected_count"] == 2
    assert set(confirmation["concepts"]) == {"defs-concept", "math-concept"}
    gate = json.loads((root / "gates" / "phase-4.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((root / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_5"


def test_phase4_rejects_dead_block_ids(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase4-dead-block"
    pass_phase35_fixture(wiki, slug)
    schema_file = wiki / "_meta" / "extractions" / slug / "schema" / "ch01-defs.json"
    data = json.loads(schema_file.read_text(encoding="utf-8"))
    data["concepts"][0]["block_ids"] = [f"{slug}-ch01-9999"]
    data["concepts"][0]["definitions"][0]["block_id"] = f"{slug}-ch01-9999"
    schema_file.write_text(json.dumps(data), encoding="utf-8")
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
    assert proc.returncode == 2
    block_report = json.loads((wiki / "_meta" / "extractions" / slug / "blockid-validation-report.json").read_text(encoding="utf-8"))
    assert block_report["valid"] is False
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-4.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"


def test_phase5_writes_pages_from_team_presentations(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase5-pass"
    pass_phase4_fixture(wiki, slug)
    proc = run([sys.executable, "-m", "domain_library.library_phase5_pages", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    root = wiki / "_meta" / "extractions" / slug
    report = json.loads((root / "page-build-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["pages_written"] == 2
    page = wiki / "concepts" / "defs-concept.md"
    text = page.read_text(encoding="utf-8")
    assert "quality_notes:" in text
    assert "## Author's Words" in text
    assert "## Source-grounded definition" in text
    assert "## Specific Example" in text
    assert "## Evidence index" in text
    assert "extracted_from::" in text
    assert "derived_from::" not in text
    assert text.count("![[") >= 2
    assert len(text.splitlines()) >= 80
    assert "[[defs-concept]]" in (wiki / "index.md").read_text(encoding="utf-8")
    assert slug in (wiki / "log.md").read_text(encoding="utf-8")
    gate = json.loads((root / "gates" / "phase-5.json").read_text(encoding="utf-8"))
    assert gate["status"] == "PASS"
    state = json.loads((root / "pipeline-state.json").read_text(encoding="utf-8"))
    assert state["status"] == "READY_FOR_POST"


def test_phase5_requires_phase4_confirmation_pass(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase5-no-confirm"
    pass_phase35_fixture(wiki, slug)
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
    proc = run([sys.executable, "-m", "domain_library.library_phase5_pages", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    gate = json.loads((wiki / "_meta" / "extractions" / slug / "gates" / "phase-5.json").read_text(encoding="utf-8"))
    assert gate["status"] == "FAIL"


def test_phase5_rejects_existing_page_without_force(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-phase5-existing"
    pass_phase4_fixture(wiki, slug, selected=["defs-concept"])
    concepts = wiki / "concepts"
    concepts.mkdir(exist_ok=True)
    (concepts / "defs-concept.md").write_text("existing page\n", encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.library_phase5_pages", "--slug", slug, "--wiki", str(wiki)])
    assert proc.returncode == 2
    report = json.loads((wiki / "_meta" / "extractions" / slug / "page-build-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "FAIL"
    assert "page already exists" in "\n".join(report["failures"])


def test_scoring_folds_plural_and_possessive_slug_variants(tmp: Path) -> None:
    extractions = [
        {
            "chapter": 1,
            "concepts": [
                {"slug": "gambler-s-ruin", "name": "Gambler's Ruin", "definitions": [{"d": 1}], "block_ids": ["b-ch01-0001"], "confidence": 0.7},
                {"slug": "arc-sine-laws", "name": "Arc Sine Laws", "examples": [{"e": 1}], "block_ids": ["b-ch01-0002"], "confidence": 0.6},
            ],
        },
        {
            "chapter": 2,
            "concepts": [
                {"slug": "gambler-ruin", "name": "Gambler's Ruin", "warnings": [{"w": 1}], "block_ids": ["b-ch02-0001"], "confidence": 0.9},
                {"slug": "arc-sine-law", "name": "Arc Sine Law", "definitions": [{"d": 2}], "block_ids": ["b-ch02-0002"], "confidence": 0.8},
            ],
        },
    ]
    merged = scoring_layer.merge_concepts(extractions)
    assert "gambler-ruin" in merged and "gambler-s-ruin" not in merged
    assert "arc-sine-law" in merged and "arc-sine-laws" not in merged
    ruin = merged["gambler-ruin"]
    assert ruin["merged_slugs"] == ["gambler-ruin", "gambler-s-ruin"]
    assert ruin["confidence"] == 0.9
    assert set(ruin["block_ids"]) == {"b-ch01-0001", "b-ch02-0001"}


def test_phase4_flags_duplicates_and_confirm_refuses(tmp: Path) -> None:
    wiki = tmp / "wiki"
    slug = "book-dedup"
    pass_phase35_fixture(wiki, slug)
    schema = wiki / "_meta" / "extractions" / slug / "schema"
    base = json.loads((schema / "ch01-defs.json").read_text(encoding="utf-8"))
    twin = dict(base)
    twin_concepts = []
    for concept in base.get("concepts", []):
        c = dict(concept)
        c["slug"] = "defs-concept-rate"
        c["name"] = "Defs Concept Rate"
        twin_concepts.append(c)
    twin["concepts"] = twin_concepts
    (schema / "ch01-defs-twin.json").write_text(json.dumps(twin), encoding="utf-8")
    (wiki / "concepts").mkdir(parents=True, exist_ok=True)
    proc = run([sys.executable, "-m", "domain_library.library_phase4_merge_score", "--slug", slug, "--wiki", str(wiki), "--prepare", "--min-score", "0"])
    assert proc.returncode == 0, proc.stderr + proc.stdout
    candidates = json.loads((wiki / "_meta" / "extractions" / slug / "concept-selection-candidates.json").read_text(encoding="utf-8"))
    flagged_pairs = [set(f["slugs"]) for f in candidates["duplicate_flags"] if f["kind"] == "in-batch"]
    assert any({"defs-concept", "defs-concept-rate"} == pair for pair in flagged_pairs), candidates["duplicate_flags"]
    selection = wiki / "_meta" / "extractions" / slug / "phase4-user-selection.json"
    selection.write_text(json.dumps({"confirmed_slugs": ["defs-concept", "defs-concept-rate"]}), encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.library_phase4_merge_score", "--slug", slug, "--wiki", str(wiki), "--confirm", "--selection", str(selection)])
    assert proc.returncode == 2
    assert "duplicate-flagged" in proc.stderr
    selection.write_text(json.dumps({"confirmed_slugs": ["defs-concept"]}), encoding="utf-8")
    proc = run([sys.executable, "-m", "domain_library.library_phase4_merge_score", "--slug", slug, "--wiki", str(wiki), "--confirm", "--selection", str(selection)])
    assert proc.returncode == 0, proc.stderr + proc.stdout


def test_integrity_resolves_ok_and_anchor_missing(tmp: Path) -> None:
    wiki = integrity_fixture(tmp)
    page = wiki / "concepts" / "concept.md"
    page.write_text(
        "![[raw/papers/book-x/chapters/ch-01-intro#^book-x-ch01-0001]]\n"
        "![[raw/papers/book-x/chapters/ch-01-intro#^book-x-ch01-9999]]\n",
        encoding="utf-8",
    )
    index = wiki_integrity.build_vault_index(wiki)
    findings = wiki_integrity.check_text(index, page.read_text(encoding="utf-8"))
    assert [f["status"] for f in findings] == ["ok", "anchor_missing"]
    assert findings[0]["resolved_path"] == "raw/papers/book-x/chapters/ch-01-intro"


def test_integrity_detects_target_missing_and_ambiguous(tmp: Path) -> None:
    wiki = integrity_fixture(tmp)
    other = wiki / "raw" / "papers" / "book-y" / "chapters"
    other.mkdir(parents=True)
    (other / "ch-01-intro.md").write_text("Gamma. ^book-y-ch01-0001\n", encoding="utf-8")
    index = wiki_integrity.build_vault_index(wiki)
    findings = wiki_integrity.check_text(
        index,
        "![[source#^book-x-ch01-0001]]\n![[ch-01-intro#^book-x-ch01-0001]]\n",
    )
    assert [f["status"] for f in findings] == ["target_missing", "target_ambiguous"]


def test_integrity_detects_malformed_forms(tmp: Path) -> None:
    wiki = integrity_fixture(tmp)
    index = wiki_integrity.build_vault_index(wiki)
    findings = wiki_integrity.check_text(
        index,
        "![[source#^[book-x-ch01-0001]]]\n![[book-x-ch01-0002]]\n",
    )
    statuses = {f["status"] for f in findings}
    assert statuses == {"malformed_bracket_anchor", "malformed_anchorless_id"}


def test_integrity_rejects_partial_and_bare_chapter_targets(tmp: Path) -> None:
    wiki = integrity_fixture(tmp)
    index = wiki_integrity.build_vault_index(wiki)
    findings = wiki_integrity.check_text(
        index,
        "![[book-x/chapters/ch-01-intro#^book-x-ch01-0001]]\n"
        "[[ch-01-intro#^book-x-ch01-0002|^ch01-0002]]\n",
    )
    assert [f["status"] for f in findings] == ["noncanonical_target", "noncanonical_target"]
    assert findings[1]["embed"] is False


def test_finalization_requires_audit_and_reaches_done(tmp: Path) -> None:
    from domain_library import library_audit
    wiki = tmp / "wiki"
    slug = "book-final"
    root = wiki / "_meta" / "extractions" / slug
    (root / "gates").mkdir(parents=True)
    report = wiki / "_meta" / "reports" / "audit.json"
    phase5 = root / "gates" / "phase-5.json"
    phase5.write_text(json.dumps({"phase": "5", "status": "PASS", "slug": slug}), encoding="utf-8")
    (root / "pipeline-state.json").write_text(json.dumps({"slug": slug, "status": "READY_FOR_POST", "current_phase": "5", "completed_phases": ["5"], "gates": {"5": str(phase5.relative_to(wiki))}}), encoding="utf-8")
    assert library_audit.finalize_state(wiki, slug, False, True, report) is False
    assert json.loads((root / "pipeline-state.json").read_text(encoding="utf-8"))["status"] == "READY_FOR_POST"
    assert library_audit.finalize_state(wiki, slug, True, True, report) is True
    assert json.loads((root / "pipeline-state.json").read_text(encoding="utf-8"))["status"] == "DONE"
    assert json.loads((root / "gates" / "phase-post.json").read_text(encoding="utf-8"))["status"] == "PASS"
