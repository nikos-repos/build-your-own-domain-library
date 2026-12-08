#!/usr/bin/env python3
"""Supported operator CLI for the Domain Library pipeline."""
from __future__ import annotations

import argparse
import importlib
import json
import os
import runpy
import shutil
import sys
from pathlib import Path

from domain_library.paths import default_wiki
from domain_library.common import configured_lanes, gate_path, load_domain_config, load_state, read_json, validate_slug, write_gate, write_state
from domain_library.phases import PHASE_IDS, PHASES, previous_pass, rerun_record

RUNNERS = (
    "block_annotator",
    "blockid_validator",
    "chapter_format",
    "chapter_size_splitter",
    "chapter_splitter",
    "fidelity_reconstructor",
    "format_pages",
    "glm_ocr",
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
# Phase 1 and its OCR client launch as a child process, as they always have.
CHILD_RUNNERS = ("library_phase1_ocr", "glm_ocr")


def checkout() -> Path:
    """Resolve the operated checkout from WIKI_PATH or the current directory."""
    return default_wiki()


def run(*parts: str) -> int:
    """Run a packaged module from the library root, for commands that operate on the checkout."""
    import subprocess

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


def pdf_inspector_router_check(root: Path) -> tuple[bool, str]:
    import subprocess

    from domain_library.firecrawl_pdf_inspector import LOPDF_REVISION, PDF_INSPECTOR_REVISION, PDF_INSPECTOR_SCAN_STRATEGY, pdf_inspector_router_binary

    binary = pdf_inspector_router_binary(root)
    if not binary.is_file():
        return False, f"missing {binary.relative_to(root)}; build with cargo build --locked --release in _meta/pdf-inspector-router"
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
    import subprocess

    from domain_library.library_phase1_ocr import PDF_INSPECTOR_PARSER

    root = checkout()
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
    try:
        from domain_library.library_phase33_dispatch import agent_profile_dir, validate_agent_profiles

        profiles = validate_agent_profiles(configured_lanes(root), agent_profile_dir(root))
        checks.append(("agent profiles", True, f"{len(profiles)} valid"))
    except Exception as exc:
        checks.append(("agent profiles", False, str(exc)))
    required = [root / "raw" / "papers", root / "_meta" / "extractions"]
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
    command = ["-m", "domain_library.library_phase1_ocr", "--slug", slug, "--pdf", args.pdf, "--parser", args.parser]
    for flag in ("title", "author"):
        value = getattr(args, flag)
        if value:
            command.extend([f"--{flag}", value])
    return run(*command)


def next_command(args: argparse.Namespace) -> int:
    return run("-m", "domain_library.next", "--slug", validate_slug(args.slug))


def status(args: argparse.Namespace) -> int:
    command = ["-m", "domain_library.next", "--json"]
    command += ["--slug", validate_slug(args.slug)] if args.slug else ["--all"]
    return run(*command)


def run_runner(args: argparse.Namespace) -> int:
    """Run a packaged module exactly as `python -m domain_library.<runner>` would from the caller's directory.

    @cc [label:product] run-as-python-m
    Same argv, cwd, module search order and exit code as a `python -m` child, so the runner resolves
    its own --wiki (an explicit, possibly relative path; otherwise WIKI_PATH or the enclosing library
    root). It runs in this process only when that is the code a child would import: the caller's
    directory holds no other domain_library and this CLI has not loaded the runner. Phase 1 and its
    OCR client (CHILD_RUNNERS) always run as a child. A runner's uncaught exception prints its
    traceback and exits 1, as a child's.
    """
    module = f"domain_library.{args.runner}"
    local = Path.cwd() / "domain_library"
    if args.runner in CHILD_RUNNERS or module in sys.modules or (local.exists() and local.resolve() != Path(__file__).resolve().parent):
        import subprocess

        return subprocess.run([sys.executable, "-m", module, *args.arguments]).returncode
    sys.argv = [module, *args.arguments]
    if not sys.flags.safe_path:  # `python -m` searches the caller's directory first unless -P/PYTHONSAFEPATH
        sys.path[0] = os.getcwd()
    try:
        runpy.run_module(module, run_name="__main__", alter_sys=True)
    except Exception:
        import traceback

        traceback.print_exc()
        return 1
    return 0


def pages_citing(root: Path, slug: str) -> list[Path]:
    """Concept pages whose evidence names the slug's block IDs or whose links or embeds point into raw/papers/<slug>/."""
    pages = sorted((root / "concepts").glob("*.md"))
    if not pages:
        return []
    source_dir = (root / "raw" / "papers" / slug).resolve()
    from domain_library.wiki_integrity import build_vault_index, cited_block_ids, link_targets, resolve_target, short_anchor

    index = build_vault_index(root)

    def cites(text: str) -> bool:
        if any(block_id == f"{slug}-{short_anchor(block_id)}" for block_id in cited_block_ids(text)):
            return True
        for target in link_targets(text):
            if Path(target.strip("/")).parts[:3] == ("raw", "papers", slug):
                return True
            _status, path = resolve_target(index, target)
            if path is not None and source_dir in path.parents:
                return True
        return False

    return [page for page in pages if cites(page.read_text(encoding="utf-8", errors="replace"))]


def restart(args: argparse.Namespace) -> int:
    slug = validate_slug(args.slug)
    if not args.yes:
        print("refusing destructive restart without --yes", file=sys.stderr)
        return 2
    root = checkout()
    # Published pages keep links into raw/papers/<slug>/: deleting it leaves them dead, and a
    # different source reusing the slug would make them cite the wrong text.
    citing = pages_citing(root, slug)
    if citing:
        listed = "".join(f"\n  {page.relative_to(root)}" for page in citing[:10])
        more = f"\n  … and {len(citing) - 10} more" if len(citing) > 10 else ""
        print(
            f"refusing restart: {len(citing)} concept page(s) cite {slug}; deleting its sources would break their "
            "evidence links. Choose a new slug, or remove these pages and run "
            f"`domain-library run rebuild_index` before restarting:{listed}{more}",
            file=sys.stderr,
        )
        return 2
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
    start = PHASE_IDS.index(phase)
    try:
        previous_pass(root, slug, phase, {str(item) for item in state.get("completed_phases") or []})
    except (FileNotFoundError, RuntimeError) as exc:
        print(f"refusing rerun from {phase}: {exc}; rerun from an earlier phase", file=sys.stderr)
        return 2
    phase1 = gate_path(root, slug, "1")
    intake = rerun_record(read_json(phase1)) if phase in ("1", "1.5") and phase1.exists() else {}
    if intake.get("mode") == "SKIPPED_NON_PDF" and not intake.get("source_pdf"):
        print(
            f"refusing rerun from {phase}: {slug} is an HTML article intake from library_add with no source PDF "
            "to re-parse; rerun from 2.1, or fetch the article again under a new slug with "
            f"`domain-library run library_add {intake.get('source_url', '<url>')} --slug <new-slug>`",
            file=sys.stderr,
        )
        return 2
    gates = {str(key): str(value) for key, value in (state.get("gates") or {}).items()}
    for stale_phase in PHASE_IDS[start:]:
        path = gate_path(root, slug, stale_phase)
        if not path.exists():
            continue
        previous = read_json(path)
        gate = write_gate(root, slug, stale_phase, "STALE", {"previous": previous})
        gates[stale_phase] = str(gate.relative_to(root))

    completed = [item for item in state.get("completed_phases", []) if str(item) in PHASE_IDS[:start]]
    status = PHASES[start].ready
    write_state(root, slug, status, phase, [str(item) for item in completed], gates, runner="domain-library rerun")
    print(json.dumps({"status": status, "slug": slug, "from": phase}))
    return 0


def parser(only_run: bool = False) -> argparse.ArgumentParser:
    """The CLI parser; `only_run` builds just `run`, the per-step hot path, so the other commands'
    modules (Phase 1 among them) stay unloaded."""
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    if not only_run:
        from domain_library.library_phase1_ocr import GLM_OCR_PARSER, PDF_INSPECTOR_PARSER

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
    if not only_run:
        p = sub.add_parser(
            "restart",
            help="delete one ingest's generated state so a different PDF can reuse its slug; refused while concept pages cite the slug",
        )
        p.add_argument("--slug", required=True)
        p.add_argument("--yes", action="store_true")
        p.set_defaults(func=restart)
        p = sub.add_parser("rerun", help="mark one phase and later gates stale without deleting artifacts")
        p.add_argument("--slug", required=True)
        p.add_argument("--from", dest="from_phase", choices=PHASE_IDS, required=True)
        p.add_argument("--yes", action="store_true")
        p.set_defaults(func=rerun)
    return ap


def main() -> int:
    args = parser(only_run=sys.argv[1:2] == ["run"]).parse_args()
    try:
        return args.func(args)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
