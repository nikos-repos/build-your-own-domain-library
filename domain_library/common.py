#!/usr/bin/env python3
"""Shared plumbing for Domain Library pipeline phase runners.

Single source of truth for gate/state artifacts and the action log. Until
2026-06-12 every phase runner carried its own copy of these helpers; the
copies had already drifted (audit finding F7) — do not re-inline them.

`write_state` appends a contract-format line to log.md on every transition,
satisfying the llm-wiki rule "after every wiki write, update log.md".
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, TypeVar

from domain_library.paths import default_wiki

# Shared slop/placeholder detector for phase 3.4/3.5/5 output validators. audit: ponytail-20260624
SLOP_RE = re.compile(r"\b(TODO|FIXME|PLACEHOLDER|Lorem ipsum)\b|\[(?:insert|TODO|PLACEHOLDER)[^\]]*\]|as an AI language model|I cannot access", re.IGNORECASE)
SLUG_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")
T = TypeVar("T")
R = TypeVar("R")


def validate_slug(slug: str) -> str:
    if not isinstance(slug, str) or len(slug) > 80 or not SLUG_RE.fullmatch(slug):
        raise ValueError("slug must be 1-80 lowercase letters/digits with internal hyphens")
    return slug


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def worker_pool(size: int, initializer: Callable[..., object] | None = None, initargs: tuple[Any, ...] = ()) -> Any:
    """Up to `size` worker processes, one per CPU at most, for pool_map; use as a context manager,
    and several maps can share it.

    `initializer(*initargs)` runs once per worker, to hand it shared read-only context.
    """
    from concurrent.futures import ProcessPoolExecutor  # ~13 ms of imports only the callers that fan out pay

    return ProcessPoolExecutor(max_workers=max(1, min(size, os.cpu_count() or 1)), initializer=initializer, initargs=initargs)


def pool_map(pool: Any, fn: Callable[[T], R], items: Sequence[T], cost: Callable[[T], float] | None = None) -> Iterator[R]:
    """Yield fn(item) for each item, in input order, computed in the pool's workers.

    With `cost`, the costliest items start first so one late giant does not finish alone.

    @cc [label:architecture] parallel-map-pure-cpu
    Only for CPU-bound work that writes nothing: fn, the items and the pool's initargs must pickle,
    and a result may depend only on its item, the initargs and inputs that stay unchanged while the
    pool runs, so scheduling never changes an output. Work still pending when the iterator is
    closed is cancelled.
    """
    start_order = sorted(range(len(items)), key=lambda index: -cost(items[index])) if cost else range(len(items))
    futures = {index: pool.submit(fn, items[index]) for index in start_order}
    try:
        for index in range(len(items)):
            yield futures[index].result()
    finally:
        for future in futures.values():
            future.cancel()


def parallel_map(fn: Callable[[T], R], items: Sequence[T], cost: Callable[[T], float] | None = None) -> Iterator[R]:
    """pool_map over a worker pool of its own, started on the first next() and only when there are items."""
    if not items:
        return
    with worker_pool(len(items)) as pool:
        yield from pool_map(pool, fn, items, cost)


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False) as fh:
            temp_path = Path(fh.name)
            fh.write(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)


def read_json(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"expected JSON object: {path}")
    return data


@cache
def _resolved(path: Path) -> Path:
    """Path.resolve(), once per path per process.

    @cc [label:ceiling] resolve-once-per-process
    A runner never creates or retargets a symlink and never changes directory, so a path's
    realpath cannot change while it runs; rel() calls this for every reported path.
    until: a runner creates symlinks or calls os.chdir
    """
    return path.resolve()


def rel(path: Path, root: Path) -> str:
    try:
        return str(_resolved(path).relative_to(_resolved(root)))
    except Exception:
        return str(path)


def resolve_path(path_value: Any, wiki: Path) -> Path:
    path = Path(str(path_value))
    return path if path.is_absolute() else wiki / path


def extraction_root(wiki: Path, slug: str) -> Path:
    return wiki / "_meta" / "extractions" / validate_slug(slug)


def record_cost(
    wiki: Path,
    slug: str,
    phase: str,
    provider: str,
    model: str,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    usd: float | None = None,
    pages: int | None = None,
    *,
    dispatch_identity: tuple[str, str] | None = None,
) -> Path:
    """Append usage, unless this dispatch job and runtime task were already recorded."""
    path = extraction_root(wiki, slug) / "cost-ledger.jsonl"
    if dispatch_identity is not None:
        job_id, runtime_task_id = dispatch_identity
        if path.exists():
            with path.open(encoding="utf-8") as ledger:
                for line in ledger:
                    try:
                        recorded = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(recorded, dict) and (
                        recorded.get("job_id") == job_id and recorded.get("runtime_task_id") == runtime_task_id
                    ):
                        return path
    entry: dict[str, Any] = {
        "generated_at": utc_now(),
        "phase": phase,
        "provider": provider,
        "model": model,
    }
    if dispatch_identity is not None:
        entry["job_id"] = job_id
        entry["runtime_task_id"] = runtime_task_id
    for key, value in (("tokens_in", tokens_in), ("tokens_out", tokens_out), ("usd", usd), ("page_count_proxy", pages)):
        if value is not None:
            entry[key] = value
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    return path


# Canonical per-extraction artifact paths shared across phase runners. audit: ponytail-20260624
def schema_dir(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "schema"


def manifest_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "pipeline-run-manifest.json"


def verification_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "specialist-verification.json"


def confirmation_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "phase4-confirmation.json"


def confirmed_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "master-confirmed.json"


def gate_path(wiki: Path, slug: str, phase: str) -> Path:
    return extraction_root(wiki, slug) / "gates" / f"phase-{phase}.json"


def state_path(wiki: Path, slug: str) -> Path:
    return extraction_root(wiki, slug) / "pipeline-state.json"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def fingerprint_paths(paths: list[Path]) -> dict[str, str]:
    """Return deterministic content fingerprints keyed relative to their parent."""
    resolved = sorted({path.resolve() for path in paths}, key=str)
    if not resolved:
        return {}
    root = Path(os.path.commonpath(resolved))
    if root in resolved:
        root = root.parent

    fingerprints: dict[str, str] = {}
    for path in resolved:
        if path.is_file():
            fingerprints[rel(path, root)] = _sha256_file(path)
        elif path.is_dir():
            digest = hashlib.sha256()
            for child in sorted((item for item in path.rglob("*") if item.is_file()), key=lambda item: str(item.relative_to(path))):
                digest.update(rel(child, path).encode())
                digest.update(b"\0")
                digest.update(_sha256_file(child).encode())
                digest.update(b"\n")
            fingerprints[rel(path, root)] = digest.hexdigest()
        else:
            raise FileNotFoundError(f"cannot fingerprint missing input: {path}")
    return fingerprints


def write_gate(
    wiki: Path,
    slug: str,
    phase: str,
    status: str,
    payload: dict[str, Any],
    inputs: list[Path] | None = None,
) -> Path:
    gate = {"phase": phase, "status": status, "slug": slug, "generated_at": utc_now(), **payload}
    if inputs is not None:
        gate["input_fingerprints"] = fingerprint_paths(inputs)
    path = gate_path(wiki, slug, phase)
    write_json(path, gate)
    return path




def load_state(wiki: Path, slug: str) -> dict[str, Any]:
    path = state_path(wiki, slug)
    if not path.exists():
        raise FileNotFoundError(f"pipeline-state.json not found: {path}")
    return read_json(path)


def append_log(wiki: Path, action: str, subject: str, actor: str) -> None:
    """Append one contract-format entry to log.md:
    `## [YYYY-MM-DD HH:MM] action | subject | actor` (see log.md header)."""
    log = wiki / "log.md"
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    entry = f"## [{stamp}] {action} | {subject} | {actor}\n"
    with log.open("a", encoding="utf-8") as fh:
        fh.write(entry)


def write_state(
    wiki: Path,
    slug: str,
    status: str,
    current_phase: str,
    completed: list[str],
    gates: dict[str, str],
    runner: str,
) -> None:
    write_json(
        state_path(wiki, slug),
        {
            "slug": slug,
            "status": status,
            "current_phase": current_phase,
            "completed_phases": completed,
            "gates": gates,
            "updated_at": utc_now(),
            "runner": runner,
        },
    )
    append_log(wiki, "update", f"phase {current_phase} -> {status} ({slug})", runner)


def domain_config_path(wiki: Path) -> Path:
    return wiki / "_meta" / "config" / "domain.json"


def load_domain_config(wiki: Path) -> dict[str, Any]:
    path = domain_config_path(wiki)
    if not path.exists():
        raise FileNotFoundError(f"domain config missing: {path}")
    data = read_json(path)
    for key in ("library_name", "tenant", "lanes"):
        if key not in data:
            raise ValueError(f"domain config missing key {key!r}: {path}")
    return data


def configured_lanes(wiki: Path) -> dict[str, dict[str, Any]]:
    config = load_domain_config(wiki)
    return {lane["id"]: lane for lane in config["lanes"]}


class _PipelineParser(argparse.ArgumentParser):
    def parse_known_args(self, args=None, namespace=None):
        namespace, extras = super().parse_known_args(args, namespace)
        if namespace.wiki is None:
            try:
                namespace.wiki = default_wiki()
            except FileNotFoundError as exc:
                self.error(str(exc))
        return namespace, extras


def pipeline_parser(description: str) -> argparse.ArgumentParser:
    """Argument parser shared by phase runners: every runner takes --wiki.

    @cc [label:product] pipeline-wiki-arg
    `args.wiki` is always a resolved `Path`. An explicit `--wiki` is used as
    given; root discovery (WIKI_PATH or the enclosing library root) runs only
    at parse time when `--wiki` is omitted, never at import or construction.
    """
    parser = _PipelineParser(description=description)
    parser.add_argument("--wiki", type=lambda value: Path(value).resolve(), help="Library root (default: WIKI_PATH or the enclosing library root)")
    return parser
