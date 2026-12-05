#!/usr/bin/env python3
"""Domain Library Phase 5 canonical page writer.

Pages are created only after Phase 4 user-confirmation PASS and only from the
validated team-presentation layer. Phase 4 concepts choose what to write; team
presentations provide the source-grounded prose and evidence blocks.
"""
from __future__ import annotations

import argparse
import json
import re
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from domain_library.common import (
    SLOP_RE,
    append_log,
    confirmation_path,
    confirmed_path,
    extraction_root,
    gate_path,
    load_domain_config,
    pipeline_parser,
    pool_map,
    read_json,
    rel,
    resolve_path,
    utc_now,
    validate_slug,
    worker_pool,
    write_json,
)
from typing import Any


from domain_library import latex_slug_filter
from domain_library import rebuild_index
from domain_library import team_presentation_assembler as presentation_assembler
from domain_library import wiki_integrity
from domain_library.chapter_format import iter_block_definitions

RUNNER = "library_phase5_pages.py"
SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,120}$")
PAGE_SECTIONS = [
    ("Author's Words", "Author's Words"),
    ("Source-grounded definition", "Rich Definitions"),
    ("Author's Formulation", "Author's Formulation"),
    ("Specific Example", "Specific Example"),
    ("Implementation Details", "Implementation Details"),
    ("Figures and Diagrams", "Figures and Diagrams"),
    ("Author's Warnings", "Author's Warnings"),
    ("Limitations and Counter-Arguments", "Limitations and Counter-Arguments"),
    ("Historical / Empirical Context", "Historical / Empirical Context"),
]


@dataclass
class Presentation:
    unit_id: str
    path: Path
    text: str
    sections: dict[str, str]
    block_ids: set[str]
    embeds: list[str]


from domain_library.phases import PhaseRun, run_phase


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def concepts_dir(wiki: Path) -> Path:
    return wiki / "concepts"


def page_report_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "page-build-report.json"


def presentation_report_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "presentation-report.json"


def phase4_confirmed(wiki: Path, slug: str, phase4_gate: dict[str, Any]) -> dict[str, Any]:
    """master-confirmed.json behind the Phase 4 gate, after checking both confirmation records are non-empty PASSes."""
    confirmation_ref = phase4_gate.get("confirmation") or rel(confirmation_path(wiki, slug), wiki)
    confirmation_file = resolve_path(confirmation_ref, wiki)
    if not confirmation_file.exists():
        raise FileNotFoundError(f"Phase 4 confirmation not found: {confirmation_file}")
    confirmation = read_json(confirmation_file)
    if confirmation.get("status") != "PASS" or int(confirmation.get("selected_count", 0)) <= 0:
        raise RuntimeError(f"Phase 4 confirmation is not a non-empty PASS: {confirmation_file}")
    master_ref = phase4_gate.get("master_confirmed") or rel(confirmed_path(wiki, slug), wiki)
    master_file = resolve_path(master_ref, wiki)
    if not master_file.exists():
        raise FileNotFoundError(f"master-confirmed.json not found: {master_file}")
    confirmed = read_json(master_file)
    if confirmed.get("status") != "PASS" or int(confirmed.get("selected_concepts", 0)) <= 0:
        raise RuntimeError(f"master-confirmed.json is not a non-empty PASS: {master_file}")
    return confirmed


def require_phase35_presentations(wiki: Path, slug: str) -> dict[str, Any]:
    gate = gate_path(wiki, slug, "3.5")
    if not gate.exists():
        raise FileNotFoundError(f"Phase 3.5 gate not found: {gate}")
    gate_data = read_json(gate)
    if gate_data.get("status") != "PASS":
        raise RuntimeError(f"Phase 3.5 gate is not PASS: {gate}")
    report = resolve_path(gate_data.get("presentation_report") or rel(presentation_report_path(wiki, slug), wiki), wiki)
    if not report.exists():
        raise FileNotFoundError(f"presentation-report.json not found: {report}")
    data = read_json(report)
    if data.get("status") != "PASS" or int(data.get("checked", 0)) <= 0:
        raise RuntimeError(f"presentation-report.json is not a non-empty PASS: {report}")
    return data


def load_presentations(wiki: Path, slug: str, report: dict[str, Any]) -> dict[str, Presentation]:
    presentations: dict[str, Presentation] = {}
    for item in report.get("presentations", []):
        if not isinstance(item, dict):
            continue
        unit_id = str(item.get("unit_id", ""))
        path_value = item.get("presentation")
        if not unit_id or not path_value:
            raise RuntimeError(f"invalid presentation report row: {item}")
        path = resolve_path(path_value, wiki)
        if not path.exists() or path.stat().st_size == 0:
            raise FileNotFoundError(f"missing presentation file for {unit_id}: {path}")
        text = path.read_text(encoding="utf-8", errors="replace")
        sections = presentation_assembler.extract_sections(text)
        presentations[unit_id] = Presentation(
            unit_id=unit_id,
            path=path,
            text=text,
            sections=sections,
            block_ids=set(wiki_integrity.cited_block_ids(text)),
            embeds=wiki_integrity.block_embeds(text),
        )
    if not presentations:
        raise RuntimeError("no presentations loaded from presentation-report.json")
    return presentations


def block_to_presentations(presentations: dict[str, Presentation]) -> dict[str, list[Presentation]]:
    out: dict[str, list[Presentation]] = {}
    for presentation in presentations.values():
        for block_id in presentation.block_ids:
            out.setdefault(block_id, []).append(presentation)
    return out


def collect_block_ids(value: Any) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        direct = value.get("block_id")
        if isinstance(direct, str) and direct:
            found.append(direct)
        many = value.get("block_ids")
        if isinstance(many, list):
            found.extend(str(item) for item in many if isinstance(item, str) and item)
        for item in value.values():
            found.extend(collect_block_ids(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(collect_block_ids(item))
    return found


def concept_blocks(concept: dict[str, Any]) -> list[str]:
    out = []
    for block_id in collect_block_ids(concept):
        if block_id not in out:
            out.append(block_id)
    return out


def clean_title(value: str) -> str:
    return re.sub(r"^\s*\d+(?:\.\d+)*\s+", "", value.strip())


def chapter_ref_map(wiki: Path, source_slug: str) -> dict[str, str]:
    """block_id -> vault-absolute wikilink target of the owning chapter file.

    Embeds must point at the actual chapter note so they resolve in Obsidian;
    `.orig.` pre-split copies are skipped so every anchor has one owner.
    """
    chapters = wiki / "raw" / "papers" / source_slug / "chapters"
    refs: dict[str, str] = {}
    for md in sorted(chapters.glob("*.md")):
        if ".orig." in md.name:
            continue
        ref = wiki_integrity.vault_ref(md, wiki)
        for match in iter_block_definitions(md.read_text(encoding="utf-8", errors="replace"), source_slug):
            refs.setdefault(match["id"], ref)
    return refs


def section_text(presentations: list[Presentation], section: str) -> str:
    chunks: list[str] = []
    for presentation in presentations:
        text = presentation.sections.get(section, "").strip()
        if text:
            chunks.append(text)
    return "\n\n".join(chunks).strip()


def normalize_section_body(text: str, fallback: str, evidence_blocks: list[str], source_slug: str, refs: dict[str, str]) -> str:
    cleaned = text.strip()
    if cleaned:
        return cleaned
    if evidence_blocks:
        block_id = evidence_blocks[0]
        embed = wiki_integrity.render_block_link(refs.get(block_id, source_slug), block_id, embed=True)
        return f"{fallback} See source block ^{block_id}.\n\n> {embed}"
    return fallback


def inferred_claim_notes(concept: dict[str, Any], source_slug: str, refs: dict[str, str]) -> str:
    lines: list[str] = []
    for claim in concept.get("claims", []):
        if not isinstance(claim, dict) or claim.get("confidence") != "INFERRED":
            continue
        block_id = str(claim.get("block_id", ""))
        if not block_id:
            continue
        embed = wiki_integrity.render_block_link(refs.get(block_id, source_slug), block_id, embed=True)
        lines.append(
            f"⚠ **Inferred claim:** {claim.get('text', '')} "
            f"(interpretation of {embed})"
        )
    return "\n\n".join(lines)


def render_relations(source_slug: str, evidence_blocks: list[str], concept: dict[str, Any], refs: dict[str, str]) -> str:
    lines = ["## Relations", ""]
    primary_name = concept.get("name") or concept.get("slug")

    def edge(predicate: str, block_id: str) -> str:
        target = refs.get(block_id, source_slug)
        link = wiki_integrity.render_block_link(target, block_id, alias=f"^{wiki_integrity.short_anchor(block_id)}")
        return f"- {predicate}::{link}"

    for block_id in evidence_blocks:
        lines.extend(
            [
                edge("extracted_from", block_id),
                f"  - `{primary_name}` is created from the validated team presentation evidence anchored at block `{block_id}`.",
            ]
        )
    if evidence_blocks:
        lines.extend(
            [
                edge("defined_by", evidence_blocks[0]),
                f"  - Primary source-grounded definition evidence for `{primary_name}`.",
            ]
        )
    formula_blocks = collect_block_ids(concept.get("formulas", []))
    for block_id in formula_blocks[:3]:
        lines.extend(
            [
                edge("formulated_by", block_id),
                "  - Formula evidence preserved from schema extraction and team presentation context.",
            ]
        )
    warning_blocks = collect_block_ids(concept.get("warnings", []))
    for block_id in warning_blocks[:3]:
        lines.extend(
            [
                edge("warned_by", block_id),
                "  - Caveat or limitation evidence preserved from source-grounded extraction.",
            ]
        )
    return "\n".join(lines).rstrip()


def render_evidence_index(source_slug: str, evidence_blocks: list[str], presentations: list[Presentation], refs: dict[str, str]) -> str:
    lines = ["## Evidence index", ""]
    by_unit = {presentation.unit_id: presentation for presentation in presentations}
    for idx, block_id in enumerate(evidence_blocks, start=1):
        units = [presentation.unit_id for presentation in presentations if block_id in presentation.block_ids]
        unit_label = ", ".join(units) if units else "unknown unit"
        lines.extend(
            [
                f"{idx}. `^{block_id}` — unit(s): {unit_label}",
                f"   - {wiki_integrity.render_block_link(refs.get(block_id, source_slug), block_id, embed=True)}",
            ]
        )
    if not evidence_blocks:
        lines.append("- No evidence blocks were available; this page should have failed validation.")
    lines.extend(["", "## Source presentation files", ""])
    for unit_id, presentation in sorted(by_unit.items()):
        lines.append(f"- `{unit_id}` — `{presentation.path.name}`")
    return "\n".join(lines).rstrip()


def render_page(source_slug: str, tenant: str, concept: dict[str, Any], relevant_presentations: list[Presentation], evidence_blocks: list[str], refs: dict[str, str]) -> str:
    """Render the page from presentation content only. There is deliberately
    no depth padding: a page below MIN_CONCEPT_LINES fails validation so the
    thin extraction gets fixed upstream instead of papered over (audit T14)."""
    title = clean_title(str(concept.get("name") or concept.get("slug") or "Untitled concept"))
    confidence = min(0.95, float(concept.get("confidence", 0.5) or 0.5))  # PAGE_SCHEMA cap: never absolute
    first_block = evidence_blocks[0]

    authors_words = section_text(relevant_presentations, "Author's Words")
    rich_def = section_text(relevant_presentations, "Rich Definitions") or section_text(relevant_presentations, "Executive Summary")
    section_bodies = [(header, section_text(relevant_presentations, presentation_header)) for header, presentation_header in PAGE_SECTIONS[2:]]

    real_sections = sum(1 for body in [authors_words, rich_def, *[b for _h, b in section_bodies]] if body.strip())
    total_sections = 2 + len(section_bodies)
    quote_count = wiki_integrity.author_quote_count(authors_words)
    quality = round(
        0.5 * (real_sections / total_sections) + 0.3 * min(1.0, quote_count / 4) + 0.2 * min(1.0, len(evidence_blocks) / 8),
        2,
    )
    quality_notes = f"computed at build: {real_sections}/{total_sections} sections with source content, {quote_count} author quote lines, {len(evidence_blocks)} evidence blocks"

    frontmatter = wiki_integrity.build_frontmatter(
        title=title,
        confidence=confidence,
        tier="working",
        author="orchestrator",
        scope="private",
        quality=quality,
        quality_notes=quality_notes,
    )
    parts = [
        frontmatter.rstrip(),
        "",
        "- conforms_to::[[concept-form-contract]]",
        "- has_status::[[growing]]",
        f"- in_domain::[[{tenant}]]",
        "",
        f"# {title}",
        "",
        "> [!abstract] Source-grounded extraction",
        f"> {wiki_integrity.render_block_link(refs.get(first_block, source_slug), first_block, embed=True)}",
        "",
    ]

    definition_body = normalize_section_body(
        rich_def,
        "Definition evidence is source-grounded in the listed blocks.",
        evidence_blocks,
        source_slug,
        refs,
    )
    if inferred_notes := inferred_claim_notes(concept, source_slug, refs):
        definition_body += f"\n\n{inferred_notes}"
    parts.extend(["## Author's Words", "", normalize_section_body(authors_words, "No direct author quote section was available in the team presentation.", evidence_blocks, source_slug, refs), ""])
    parts.extend(["## Source-grounded definition", "", definition_body, ""])
    for page_header, body in section_bodies:
        parts.extend([f"## {page_header}", "", normalize_section_body(body, f"No separate `{page_header}` content was present for this concept; provenance remains anchored below.", evidence_blocks, source_slug, refs), ""])

    parts.extend([render_relations(source_slug, evidence_blocks, concept, refs), "", render_evidence_index(source_slug, evidence_blocks, relevant_presentations, refs), ""])
    return "\n".join(parts).rstrip() + "\n"


def validate_page(text: str, path: Path, wiki: Path, tenant: str, source_slug: str, concept_slug: str, presentation_block_ids: set[str], chapter_block_ids: Collection[str], vault_index: wiki_integrity.VaultIndex) -> dict[str, Any]:
    issues: list[str] = []
    try:
        frontmatter = wiki_integrity.parse_frontmatter(text)
    except ValueError as exc:
        frontmatter = {}
        issues.append(str(exc))
    issues.extend(wiki_integrity.frontmatter_key_issues(frontmatter))
    for required in ["- conforms_to::[[concept-form-contract]]", "- has_status::[[growing]]", f"- in_domain::[[{tenant}]]"]:
        if required not in text:
            issues.append(f"missing classification predicate: {required}")
    issues.extend(wiki_integrity.provenance_issues(text))
    sections = wiki_integrity.page_sections(text)
    for section in wiki_integrity.REQUIRED_SECTIONS:
        if section not in sections:
            issues.append(f"missing required section: {section}")
    line_count, embed_count, quote_count = wiki_integrity.page_depth(text, sections)
    issues.extend(wiki_integrity.depth_issues(line_count, embed_count, quote_count))
    block_ids = set(wiki_integrity.cited_block_ids(text))
    wrong_slug = sorted(block_id for block_id in block_ids if not block_id.startswith(f"{source_slug}-"))
    if wrong_slug:
        issues.append(f"wrong-slug block IDs: {wrong_slug[:10]}")
    outside_presentations = sorted(block_id for block_id in block_ids if block_id.startswith(f"{source_slug}-") and block_id not in presentation_block_ids)
    if outside_presentations:
        issues.append(f"page cites block IDs not present in team presentations: {outside_presentations[:10]}")
    dead = sorted(block_id for block_id in block_ids if block_id.startswith(f"{source_slug}-") and block_id not in chapter_block_ids)
    if dead:
        issues.append(f"page cites dead chapter block IDs: {dead[:10]}")
    slop = SLOP_RE.search(text)
    if slop:
        issues.append(f"slop/placeholder marker found: {slop.group(0)}")
    dead_links = [f for f in wiki_integrity.check_text(vault_index, text) if f["status"] != "ok"]
    if dead_links:
        sample = "; ".join(f"{f['raw']} [{f['status']}]" for f in dead_links[:5])
        issues.append(f"page has {len(dead_links)} unresolvable/non-canonical block links: {sample}")
    return {
        "concept_slug": concept_slug,
        "path": rel(path, wiki),
        "line_count": line_count,
        "block_embed_count": embed_count,
        "quote_count": quote_count,
        "block_id_count": len(block_ids),
        "issues": issues,
    }


def log_pages_created(wiki: Path, source_slug: str, page_paths: Collection[Path]) -> None:
    pages = ", ".join(f"`{path.stem}`" for path in sorted(page_paths, key=lambda p: p.stem))
    append_log(wiki, "create", f"{len(page_paths)} concept page(s) for `{source_slug}`: {pages}", RUNNER)


# Read-only validation context of a page worker, set once per worker process by init_page_worker.
_worker_context: dict[str, Any] = {}


def init_page_worker(context: dict[str, Any]) -> None:
    _worker_context.update(context)


def check_and_validate(job: tuple[str, Path, str, str]) -> dict[str, Any]:
    """Check a formatted page kept its Obsidian constructs, then validate it."""
    concept_slug, page_path, rendered, page_text = job
    wiki_integrity.check_formatted(rendered, page_text)
    return validate_page(page_text, page_path, concept_slug=concept_slug, **_worker_context)


def build_pages(wiki: Path, source_slug: str, force: bool, phase4_gate: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Validate every rendered page before publishing any of the batch.

    @cc [label:product] phase5-validated-publication
    Validation failure does not change pages or the index, or log page
    creation. --force still requires the whole replacement batch to pass.
    """
    confirmed = phase4_confirmed(wiki, source_slug, phase4_gate)
    presentation_report = require_phase35_presentations(wiki, source_slug)
    presentations = load_presentations(wiki, source_slug, presentation_report)
    block_map = block_to_presentations(presentations)
    presentation_block_ids = set(block_map)
    refs = chapter_ref_map(wiki, source_slug)
    chapter_block_ids = set(refs)
    if not chapter_block_ids:
        raise RuntimeError("no chapter block IDs found for Phase 5 validation")
    vault_index = wiki_integrity.build_vault_index(wiki)
    tenant = load_domain_config(wiki)["tenant"]

    concepts = confirmed.get("concepts", {})
    if not isinstance(concepts, dict) or not concepts:
        raise RuntimeError("master-confirmed.json has no concepts object")
    out_dir = concepts_dir(wiki)
    page_rows: list[dict[str, Any]] = []
    failures: list[str] = []
    pending: dict[Path, bytes] = {}

    # Render in concept order; a failure keeps its slot so the report lists failures in the same order.
    slots: list[str | tuple[str, Path, bool, list[Presentation], list[str], str]] = []
    for concept_slug, concept in concepts.items():
        if not isinstance(concept, dict):
            slots.append(f"{concept_slug}: concept payload is not an object")
            continue
        if not SAFE_SLUG_RE.match(concept_slug) or not latex_slug_filter.is_clean_slug(concept_slug):
            slots.append(f"{concept_slug}: unsafe or filtered concept slug")
            continue
        blocks = concept_blocks(concept)
        if not blocks:
            slots.append(f"{concept_slug}: no block IDs in confirmed concept")
            continue
        evidence_blocks = [block_id for block_id in blocks if block_id in presentation_block_ids]
        if not evidence_blocks:
            slots.append(f"{concept_slug}: no confirmed concept block IDs appear in team presentations")
            continue
        relevant: list[Presentation] = []
        seen_units: set[str] = set()
        for block_id in evidence_blocks:
            for presentation in block_map.get(block_id, []):
                if presentation.unit_id not in seen_units:
                    relevant.append(presentation)
                    seen_units.add(presentation.unit_id)
        if not relevant:
            slots.append(f"{concept_slug}: no relevant team presentations found")
            continue
        page_path = out_dir / f"{concept_slug}.md"
        exists = page_path.exists() or page_path.is_symlink()
        if exists and not force:
            slots.append(f"{concept_slug}: page already exists; rerun with --force only for intentional overwrite")
            continue
        slots.append((concept_slug, page_path, exists, relevant, evidence_blocks, render_page(source_slug, tenant, concept, relevant, evidence_blocks, refs)))

    # mdformat is most of this phase, and pages repeat their presentations' sections: format each
    # distinct page piece once (largest first), then check and validate whole pages, both stages on
    # one set of workers.
    jobs = [(slot[0], slot[1], slot[-1]) for slot in slots if not isinstance(slot, str)]
    pieces = [wiki_integrity.page_pieces(rendered) for _, _, rendered in jobs]
    distinct = list(dict.fromkeys(piece for page in pieces for piece in page))
    context = {
        "wiki": wiki,
        "tenant": tenant,
        "source_slug": source_slug,
        "presentation_block_ids": presentation_block_ids,
        "chapter_block_ids": chapter_block_ids,
        "vault_index": vault_index,
    }
    if distinct:
        wiki_integrity.preload_formatter()  # before the fork: workers inherit a loaded mdformat
    with worker_pool(len(jobs), init_page_worker, (context,)) as pool:
        formatted = dict(zip(distinct, pool_map(pool, wiki_integrity.format_piece, distinct, cost=len)))
        checks = [(*job, wiki_integrity.join_pieces([formatted[piece] for piece in page])) for job, page in zip(jobs, pieces)]
        validations = list(pool_map(pool, check_and_validate, checks, cost=lambda check: len(check[3])))
    built = zip(checks, validations)
    for slot in slots:
        if isinstance(slot, str):
            failures.append(slot)
            continue
        concept_slug, page_path, exists, relevant, evidence_blocks, _ = slot
        (*_, page_text), validation = next(built)
        payload = page_text.encode("utf-8")
        if validation["issues"]:
            failures.extend(f"{concept_slug}: {issue}" for issue in validation["issues"])
        page_rows.append({
            **validation,
            "exists": exists,
            "size_bytes": len(payload),
            "source_presentations": [rel(p.path, wiki) for p in relevant],
            "evidence_blocks": evidence_blocks,
        })
        pending[page_path] = payload

    if not failures and pending:
        out_dir.mkdir(parents=True, exist_ok=True)
        for path, payload in pending.items():
            with path.open("wb" if force else "xb") as handle:
                handle.write(payload)
        for row in page_rows:
            row["exists"] = True
        rebuild_index.write_index(wiki)
        log_pages_created(wiki, source_slug, pending.keys())

    report = {
        "schema_version": 1,
        "status": "FAIL" if failures else "PASS",
        "slug": source_slug,
        "generated_at": utc_now(),
        "generated_by": RUNNER,
        "phase_4_gate": phase4_gate,
        "confirmed_concepts": len(concepts),
        "pages_written": len(pending) if not failures else 0,
        "concepts_dir": rel(out_dir, wiki),
        "min_lines": wiki_integrity.MIN_CONCEPT_LINES,
        "min_block_embeds": wiki_integrity.MIN_BLOCK_EMBEDS,
        "min_author_quotes": wiki_integrity.MIN_AUTHOR_QUOTES,
        "pages": page_rows,
        "failures": failures,
    }
    return report, failures


def parse_args() -> argparse.Namespace:
    ap = pipeline_parser("Run Domain Library Phase 5 canonical team-presentation page writer")
    ap.add_argument("--slug", required=True)
    ap.add_argument("--force", action="store_true", help="Overwrite existing concept pages intentionally")
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    wiki = args.wiki
    slug = validate_slug(args.slug)

    def work(run: PhaseRun) -> dict[str, Any]:
        report, failures = build_pages(wiki, slug, args.force, run.previous_gate)
        run.report = report
        write_json(page_report_path(wiki, slug), report)
        if failures:
            raise RuntimeError(f"Phase 5 page validation failed with {len(failures)} issue(s)")
        gate = run.passed(
            "5",
            {
                "page_build_report": rel(page_report_path(wiki, slug), wiki),
                "pages_written": report["pages_written"],
                "confirmed_concepts": report["confirmed_concepts"],
            },
        )
        return {
            "status": "PASS",
            "slug": slug,
            "phase_5_gate": gate,
            "page_build_report": rel(page_report_path(wiki, slug), wiki),
            "pages_written": report["pages_written"],
        }

    # Written as the FAIL report when a run fails before building one and none exists yet.
    failure_report = {"schema_version": 1, "slug": slug, "generated_at": utc_now(), "generated_by": RUNNER, "pages": []}
    result = run_phase(
        "5",
        wiki,
        slug,
        work,
        report_path=page_report_path(wiki, slug),
        report=None if page_report_path(wiki, slug).exists() else failure_report,
        report_key="page_build_report",
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
