#!/usr/bin/env python3
"""Supported operator CLI for the Domain Library pipeline."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from domain_library.paths import default_wiki
from domain_library.pipeline.common import gate_path, load_domain_config, load_state, read_json, validate_slug, write_gate, write_state

PHASE_ORDER = ("1", "1.5", "2.1", "2.2", "2.3", "2.4", "3.0", "3.1", "3.2", "3.3", "3.4", "3.5", "4", "5", "post")

PDF_INSPECTOR_PARSER = "firecrawl-pdf-inspector"
GLM_OCR_PARSER = "glm-ocr"
PDF_INSPECTOR_REVISION = "20f24d1f8d4ade4f76224ef7c930c83f4423390a"
LOPDF_REVISION = "7a05512d831415b1f2b1ce522391d6beab8a1284"
PDF_INSPECTOR_SCAN_STRATEGY = "full"
RUNNERS = (
    "block_annotator",
    "blockid_validator",
    "chapter_size_splitter",
    "chapter_splitter",
    "extraction_units",
    "fidelity_reconstructor",
    "format_pages",
    "html_table_converter",
    "image_chapter_mapper",
    "latex_slug_filter",
    "library_add",
    "library_audit",
    "library_phase1_ocr",
    "library_phase23_blocks",
    "library_phase24_images",
    "library_phase2_chapters",
    "library_phase30_vision",
    "library_phase31_source_index",
    "library_phase32_size_split",
    "library_phase33_dispatch",
    "library_phase34_verify",
    "library_phase35_presentations",
    "library_phase4_merge_score",
    "library_phase5_pages",
    "pipeline_run_manifest",
    "prune_raw",
    "rebuild_index",
    "repair_embeds",
    "resolve_ocr_output",
    "scoring_layer",
    "source_grounding_quality",
    "team_presentation_assembler",
    "verify_image_refs",
    "wiki_integrity",
    "yaml_serializer",
)


def checkout() -> Path:
    """Resolve the operated checkout from WIKI_PATH or the current directory."""
    return default_wiki()


def run(*parts: str) -> int:
    return subprocess.run([sys.executable, *parts], cwd=checkout()).returncode


def env_value(name: str) -> str:
    if os.getenv(name):
        return os.environ[name].strip()
    path = checkout() / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == name:
                return value.strip()
    return ""


def supported_python(version: tuple[int, int] = sys.version_info[:2]) -> bool:
    return version >= (3, 12)

def pdf_inspector_router_binary(root: Path) -> Path:
    name = "pdf-inspector-router.exe" if os.name == "nt" else "pdf-inspector-router"
    return root / "tools" / "pdf-inspector-router" / "target" / "release" / name


def pdf_inspector_router_check(root: Path) -> tuple[bool, str]:
    binary = pdf_inspector_router_binary(root)
    if not binary.is_file():
        return False, f"missing {binary.relative_to(root)}; build with cargo build --locked --release in tools/pdf-inspector-router"
    try:
        result = subprocess.run(
            [str(binary), "--version", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError as exc:
        return False, f"cannot run {binary.relative_to(root)}: {exc}"
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        return False, f"version command failed ({result.returncode}): {detail}"
    try:
        provenance = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return False, f"version command emitted invalid JSON: {exc.msg}"
    expected = {
        "pdf_inspector_revision": PDF_INSPECTOR_REVISION,
        "lopdf_revision": LOPDF_REVISION,
        "scan_strategy": PDF_INSPECTOR_SCAN_STRATEGY,
    }
    if not isinstance(provenance, dict):
        return False, "version command emitted a non-object JSON value"
    mismatches = [key for key, value in expected.items() if provenance.get(key) != value]
    if mismatches:
        return False, f"version metadata mismatch: {', '.join(mismatches)}"
    return True, "full scan"


def doctor(args: argparse.Namespace) -> int:
    root = checkout()
    scripts = root / "_meta" / "scripts"
    next_script = root / "agents" / "orchestrator" / "skills" / "domain-library-run-and-operate" / "scripts" / "pipeline_next.py"
    checks: list[tuple[str, bool, str]] = []
    checks.append(("Python >= 3.12", supported_python(), sys.version.split()[0]))
    for module in ("mdformat", "mdformat_frontmatter", "pydantic", "requests", "pypdf", "yaml"):
        try:
            importlib.import_module(module)
            checks.append((f"import {module}", True, "ok"))
        except Exception as exc:
            checks.append((f"import {module}", False, str(exc)))
    try:
        config = load_domain_config(root)
        checks.append(("domain configuration", bool(config["lanes"]), f"{len(config['lanes'])} lane(s)"))
    except Exception as exc:
        checks.append(("domain configuration", False, str(exc)))
    override = None
    try:
        from _meta.scripts import library_phase33_dispatch as dispatch
        override = os.environ.pop("AGENT_PROFILE_DIR", None)
        dispatch._load_lanes(root)
        profiles = dispatch.validate_agent_profiles()
        checks.append(("agent profiles", True, f"{len(profiles)} valid"))
    except Exception as exc:
        checks.append(("agent profiles", False, str(exc)))
    finally:
        if override is not None:
            os.environ["AGENT_PROFILE_DIR"] = override
    required = [scripts / "library_phase1_ocr.py", scripts / "library_audit.py", next_script, root / "raw" / "papers", root / "_meta" / "extractions"]
    checks.append(("required files", all(path.exists() for path in required), "present"))
    ignored = subprocess.run(["git", "check-ignore", "--quiet", ".env"], cwd=root).returncode == 0
    checks.append((".env ignored by Git", ignored, "yes" if ignored else "no"))
    if args.parser == PDF_INSPECTOR_PARSER:
        checks.append(("PDF inspector sidecar", *pdf_inspector_router_check(root)))
    # Both parsers reach GLM: glm-ocr sends every page, and the hybrid default
    # sends whatever pages local inspection cannot parse cleanly. Check the key
    # at preflight either way so a run cannot fail partway through Phase 1.
    if not args.no_secrets:
        key = env_value("ZHIPU_API_KEY")
        checks.append(("ZHIPU_API_KEY", bool(key and key != "replace_me"), "configured" if key and key != "replace_me" else "missing/placeholder"))
    for label, ok, detail in checks:
        print(f"{'PASS' if ok else 'FAIL'} {label}: {detail}")
    return 0 if all(ok for _, ok, _ in checks) else 2


def start(args: argparse.Namespace) -> int:
    slug = validate_slug(args.slug)
    scripts = checkout() / "_meta" / "scripts"
    command = [str(scripts / "library_phase1_ocr.py"), "--slug", slug, "--pdf", args.pdf, "--parser", args.parser]
    for flag in ("title", "author"):
        value = getattr(args, flag)
        if value:
            command.extend([f"--{flag}", value])
    return run(*command)


def next_command(args: argparse.Namespace) -> int:
    return run("-m", "domain_library.pipeline.next", "--slug", validate_slug(args.slug))


def status(args: argparse.Namespace) -> int:
    command = ["-m", "domain_library.pipeline.next", "--json"]
    command += ["--slug", validate_slug(args.slug)] if args.slug else ["--all"]
    return run(*command)


def run_runner(args: argparse.Namespace) -> int:
    return run("-m", f"_meta.scripts.{args.runner}", *args.arguments)


def restart(args: argparse.Namespace) -> int:
    slug = validate_slug(args.slug)
    if not args.yes:
        print("refusing destructive restart without --yes", file=sys.stderr)
        return 2
    root = checkout()
    for path in (root / "raw" / "papers" / slug, root / "_meta" / "extractions" / slug):
        shutil.rmtree(path, ignore_errors=True)
    print(json.dumps({"status": "RESET", "slug": slug}))
    return 0


def rerun(args: argparse.Namespace) -> int:
    slug = validate_slug(args.slug)
    if not args.yes:
        print("refusing rerun without --yes", file=sys.stderr)
        return 2

    root = checkout()
    phase = args.from_phase
    state = load_state(root, slug)
    gates = {str(key): str(value) for key, value in (state.get("gates") or {}).items()}
    for stale_phase in PHASE_ORDER[PHASE_ORDER.index(phase):]:
        path = gate_path(root, slug, stale_phase)
        if not path.exists():
            continue
        previous = read_json(path)
        gate = write_gate(root, slug, stale_phase, "STALE", {"previous": previous})
        gates[stale_phase] = str(gate.relative_to(root))

    completed = [item for item in state.get("completed_phases", []) if str(item) in PHASE_ORDER[:PHASE_ORDER.index(phase)]]
    status = "READY_FOR_POST" if phase == "post" else f"READY_FOR_{phase}"
    write_state(root, slug, status, phase, [str(item) for item in completed], gates, runner="library.py rerun")
    print(json.dumps({"status": status, "slug": slug, "from": phase}))
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("doctor")
    p.add_argument("--parser", choices=(PDF_INSPECTOR_PARSER, GLM_OCR_PARSER), default=PDF_INSPECTOR_PARSER)
    p.add_argument("--no-secrets", action="store_true", help="CI mode: do not require an OCR key")
    p.set_defaults(func=doctor)
    p = sub.add_parser("start", help="run parser-aware Phase 1 PDF intake")
    p.add_argument("--pdf", required=True)
    p.add_argument("--slug", required=True)
    p.add_argument(
        "--parser",
        choices=(PDF_INSPECTOR_PARSER, GLM_OCR_PARSER),
        default=PDF_INSPECTOR_PARSER,
        help="PDF parser (default: %(default)s = local parse with automatic GLM-OCR fallback for pages it cannot parse cleanly); glm-ocr sends every page to OCR",
    )
    p.add_argument("--title", default="")
    p.add_argument("--author", default="")
    p.set_defaults(func=start)
    p = sub.add_parser("next")
    p.add_argument("--slug", required=True)
    p.set_defaults(func=next_command)
    p = sub.add_parser("status")
    p.add_argument("--slug")
    p.set_defaults(func=status)
    p = sub.add_parser("run", help="run a packaged pipeline command")
    p.add_argument("runner", choices=RUNNERS)
    p.add_argument("arguments", nargs=argparse.REMAINDER)
    p.set_defaults(func=run_runner)
    p = sub.add_parser("restart", help="delete one ingest's generated state so a different PDF can reuse its slug")
    p.add_argument("--slug", required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=restart)
    p = sub.add_parser("rerun", help="mark one phase and later gates stale without deleting artifacts")
    p.add_argument("--slug", required=True)
    p.add_argument("--from", dest="from_phase", choices=PHASE_ORDER, required=True)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=rerun)
    return ap


def main() -> int:
    args = parser().parse_args()
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
