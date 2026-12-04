#!/usr/bin/env python3
"""Unified state runner for the Domain-Library ingest pipeline.

One question, one answer: "what is the exact next command for this slug?"

Agent drift — running phases out of order, rerunning finished phases with
--force, treating a prepare step as a PASS, or inventing commands — has caused
most major failures in this project's history. This tool removes the need to
guess: it reads `_meta/extractions/<slug>/pipeline-state.json` plus the gate
JSONs and prints the single canonical next action, or a DRIFT report when the
recorded state and the on-disk gates disagree.

Usage (from the wiki/library root):
    domain-library next --slug <slug>
    domain-library status [--slug <slug>]   # JSON; every slug when --slug is omitted

Exit codes: 0 = clear next step; 2 = drift/blocked (fix before proceeding);
1 = usage error. Fail closed: an unknown status is DRIFT, not a guess.
"""
from __future__ import annotations

import json
import re
import shlex
import string
import sys
from pathlib import Path

from domain_library.common import pipeline_parser, read_json, resolve_path, validate_slug
from domain_library.phases import PHASE_BY_READY, STATUS_GUIDANCE, rerun_record


def template_fields(template: str) -> set[str]:
    return {field for _text, field, _spec, _conversion in string.Formatter().parse(template) if field}


def recorded_values(wiki: Path, gate_file: Path) -> dict[str, str]:
    """Scalar fields of the record a STALE gate superseded, falling back to the report it names."""
    try:
        record = rerun_record(read_json(gate_file))
        report_ref = record.get("report")
        report = read_json(resolve_path(report_ref, wiki)) if isinstance(report_ref, str) and report_ref else {}
    except (OSError, ValueError):
        return {}
    fields = {**report, **record}
    return {
        key: str(value)
        for key, value in fields.items()
        if isinstance(value, (str, int, float)) and not isinstance(value, bool) and value != ""
    }


def expected_gate_status(gate_status: object, gate_phase: str, status: str, current_phase: str) -> bool:
    """Whether a gate's status is consistent with the slug's state.

    PASS and STALE gates are always consistent. Only the current phase may hold a
    FAIL gate (under FAILED, or IN_PROGRESS after a retry began) or an
    AWAITING_USER_CONFIRMATION gate (under that same status).
    """
    if gate_status in ("PASS", "STALE"):
        return True
    if gate_phase != current_phase:
        return False
    if gate_status == "FAIL":
        return status in ("FAILED", "IN_PROGRESS")
    return gate_status == status == "AWAITING_USER_CONFIRMATION"


def phase_one_rerun_command(root: Path, slug: str) -> str:
    path = root / "gates" / "phase-1.json"
    if not path.exists():
        return "BLOCKED. Phase 1 gate is missing; source PDF path is unavailable."
    try:
        gate = rerun_record(read_json(path))
    except ValueError as exc:
        return f"BLOCKED. Phase 1 gate is unreadable: {exc}"
    source_pdf = gate.get("source_pdf")
    if not source_pdf:
        return "BLOCKED. Phase 1 gate does not record a source PDF path."
    command = ["domain-library", "start", "--slug", slug, "--pdf", str(source_pdf)]
    for flag in ("parser", "title", "author"):
        if gate.get(flag):
            command += [f"--{flag}", str(gate[flag])]
    return shlex.join(command)


def inspect(wiki: Path, slug: str) -> dict:
    root = wiki / "_meta" / "extractions" / slug
    state_file = root / "pipeline-state.json"
    out = {"slug": slug, "drift": [], "next": None, "status": None}

    if not state_file.exists():
        out["status"] = "NO_STATE"
        out["next"] = (
            "No pipeline-state.json — this slug has not started (or predates the gate system).\n"
            "  Start: domain-library run library_phase1_ocr --slug {slug} "
            '--pdf "$PDF_PATH" --title "$TITLE" --author "$AUTHOR"'
        ).format(slug=slug)
        return out

    try:
        state = read_json(state_file)
    except Exception as exc:  # corrupt state is drift, not a guess
        out["status"] = "CORRUPT_STATE"
        out["drift"].append(f"pipeline-state.json unreadable: {exc}")
        return out

    status = state.get("status", "")
    current_phase = str(state.get("current_phase"))
    out["status"] = status
    out["current_phase"] = state.get("current_phase")
    out["updated_at"] = state.get("updated_at")
    out["runner"] = state.get("runner")

    # Cross-check: recorded values are repository-relative gate paths.
    gates_dir = root / "gates"
    recorded = state.get("gates", {}) or {}
    if not isinstance(recorded, dict):
        out["drift"].append("state gates must be an object of phase -> gate path")
        recorded = {}
    on_disk = {}
    if gates_dir.is_dir():
        for gf in sorted(gates_dir.glob("phase-*.json")):
            phase = gf.stem.replace("phase-", "")
            # Only canonical gate files count; runners may park sidecar artifacts
            # (e.g. phase-1.5-stats.json) in gates/ and those are not gates.
            if not re.fullmatch(r"\d+(\.\d+)?|post", phase):
                continue
            try:
                g = json.loads(gf.read_text(encoding="utf-8"))
                on_disk[phase] = {"path": gf, "phase": g.get("phase"), "status": g.get("status", "?")}
            except Exception:
                out["drift"].append(f"unreadable gate file: {gf.name}")
    out["gates"] = {phase: gate["status"] for phase, gate in on_disk.items()}
    for phase, path_value in recorded.items():
        try:
            gate_path = (wiki / str(path_value)).resolve()
            gate_path.relative_to(wiki.resolve())
            gate = read_json(gate_path)
        except FileNotFoundError:
            out["drift"].append(f"state records missing gate for phase {phase}: {path_value}")
            continue
        except Exception as exc:
            out["drift"].append(f"state gate for phase {phase} is unreadable or unsafe: {path_value}: {exc}")
            continue
        if str(gate.get("phase")) != str(phase):
            out["drift"].append(f"phase {phase}: gate file declares phase {gate.get('phase')!r}")
        if not expected_gate_status(gate.get("status"), str(phase), status, current_phase):
            out["drift"].append(f"phase {phase}: recorded gate status is {gate.get('status')!r}")
        disk = on_disk.get(str(phase))
        if not disk or disk["path"].resolve() != gate_path:
            out["drift"].append(f"phase {phase}: recorded gate path does not match gates/phase-{phase}.json")
    for phase in sorted(set(on_disk) - {str(p) for p in recorded}):
        out["drift"].append(f"unrecorded gate file: gates/phase-{phase}.json")
    bad = [phase for phase, gate in on_disk.items() if not expected_gate_status(gate["status"], phase, status, current_phase)]
    if bad:
        out["drift"].append(f"non-PASS gate(s) {bad} that status {status} at phase {current_phase} does not explain — a phase failed after state advanced")

    phase = PHASE_BY_READY.get(status) if isinstance(status, str) else None
    if phase and phase.id in ("1", "1.5"):
        out["next"] = phase_one_rerun_command(root, slug)
    elif phase:
        template = phase.next_args
        values = {"slug": slug}
        if phase.rerun_args and on_disk.get(phase.id, {}).get("status") == "STALE":
            recorded = {
                key: shlex.quote(value)
                for key, value in recorded_values(wiki, on_disk[phase.id]["path"]).items()
                if key not in phase.rerun_files or resolve_path(value, wiki).is_file()
            }
            recorded.update(values)
            template = next(t for t in phase.rerun_args if all(f in recorded for f in template_fields(t)))
            values = recorded
        out["next"] = f"domain-library run {phase.runner} --slug {slug}" + template.format_map(values)
    elif isinstance(status, str) and status in STATUS_GUIDANCE:
        out["next"] = STATUS_GUIDANCE[status].format(slug=slug, phase=current_phase)
    else:
        out["drift"].append(f"unknown status {status!r} — not in the canonical state machine")
    return out


def render(info: dict) -> str:
    lines = [f"slug: {info['slug']}", f"status: {info['status']}"]
    if info.get("updated_at"):
        lines.append(f"updated: {info['updated_at']} by {info.get('runner')}")
    if info.get("gates"):
        lines.append("gates: " + ", ".join(f"{p}={s}" for p, s in sorted(info["gates"].items())))
    for d in info["drift"]:
        lines.append(f"DRIFT: {d}")
    if info["drift"]:
        lines.append("Resolve drift before running anything. Fail closed.")
    if info.get("next") and not info["drift"]:
        lines.append("NEXT:\n  " + info["next"])
    return "\n".join(lines)


def main() -> int:
    ap = pipeline_parser(__doc__.splitlines()[0])
    ap.add_argument("--slug", help="Book slug to inspect")
    ap.add_argument("--all", action="store_true", help="Inspect every slug under _meta/extractions/")
    ap.add_argument("--json", action="store_true", help="Machine-readable output")
    args = ap.parse_args()

    wiki = args.wiki
    if not (wiki / "_meta").is_dir():
        print(f"error: {wiki} does not look like a library root (no _meta/)", file=sys.stderr)
        return 1
    if not args.slug and not args.all:
        ap.error("--slug or --all required")

    slugs = [validate_slug(args.slug)] if args.slug else sorted(
        p.name for p in (wiki / "_meta" / "extractions").glob("*") if p.is_dir()
    )
    if not slugs:
        print("no extractions found — nothing has been ingested yet")
        return 0

    results = [inspect(wiki, s) for s in slugs]
    if args.json:
        print(json.dumps(results if args.all else results[0], indent=2))
    else:
        print("\n\n".join(render(r) for r in results))
    return 2 if any(r["drift"] or r["status"] == "FAILED" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
