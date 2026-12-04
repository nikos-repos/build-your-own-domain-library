"""The single owner of the ingest phase order and the statuses that move a slug through it.

@cc [label:architecture] phases-single-owner
Phase ids, their order, READY statuses, `next` guidance and the gate/state
transitions of a runner are defined only here. Table order is pipeline order:
a phase's predecessor is the row before it, and passing a phase writes the
next row's READY status (DONE after the last row). `domain-library rerun`
takes its choices and order from PHASES; `domain-library next` renders its
commands and guidance from this module; runners admit and record their work
through `run_phase`.
deletes: cli.PHASE_ORDER, next.NEXT, the runners' write_state wrappers, preflight_phaseNN and try/except state code
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, NoReturn, TypeVar

from domain_library.common import gate_path, load_state, read_json, rel, state_path, write_gate, write_json, write_state

# Statuses that pause a phase without finishing it; they admit a rerun of that same phase.
PAUSED_STATUSES = ("IN_PROGRESS", "FAILED", "AWAITING_USER_CONFIRMATION")


@dataclass(frozen=True)
class Phase:
    id: str
    runner: str  # module under domain_library that runs the phase
    ready: str  # pipeline-state status that admits the phase
    next_args: str = ""  # appended to `domain-library run <runner> --slug <slug>` by `next`; may use {slug}
    # While the phase's own gate is STALE from `domain-library rerun`, `next` renders the first of these
    # whose {fields} the superseded gate record (or the report it names) supplies, instead of next_args.
    rerun_args: tuple[str, ...] = ()
    # rerun_args fields that name a file (wiki-relative or absolute); a template using one is skipped when it is missing.
    rerun_files: tuple[str, ...] = ()


# The commands mirror agents/orchestrator/skills/domain-library-ingest-pipeline/SKILL.md
# ("Active command table"); if you change a runner's CLI, update both in one change.
PHASES = (
    Phase("1", "library_phase1_ocr", "READY_FOR_1"),
    Phase("1.5", "library_phase1_ocr", "READY_FOR_1.5"),
    Phase("2.1", "library_phase2_chapters", "READY_FOR_2.1"),
    Phase("2.2", "library_phase2_chapters", "READY_FOR_2.2"),
    Phase("2.3", "library_phase23_blocks", "READY_FOR_2.3"),
    Phase("2.4", "library_phase24_images", "READY_FOR_2.4"),
    Phase("3.0", "library_phase30_vision", "READY_FOR_3.0"),
    Phase("3.1", "library_phase31_source_index", "READY_FOR_3.1"),
    Phase("3.2", "library_phase32_size_split", "READY_FOR_3.2"),
    Phase(
        "3.3",
        "library_phase33_dispatch",
        "READY_FOR_3.3",
        " --prepare\n"
        "  then: dispatch specialist agents per agents/orchestrator/skills/domain-library-ingest-pipeline/references/specialist-dispatch-protocol.md\n"
        "  then: domain-library run library_phase33_dispatch --slug {slug} --record "
        "--dispatch-result _meta/extractions/{slug}/dispatch-result.json",
        (
            " --record --dispatch-result {dispatch_result}\n"
            "  re-records the recorded dispatch result and specialist outputs; Phase 3.4 re-verifies them.\n"
            "  To dispatch the specialists again instead: domain-library run library_phase33_dispatch --slug {slug} "
            "--prepare --allow-existing-outputs, then dispatch and --record as usual.",
            " --prepare --allow-existing-outputs\n"
            "  (no recorded dispatch result to re-record) then: dispatch specialist agents per "
            "agents/orchestrator/skills/domain-library-ingest-pipeline/references/specialist-dispatch-protocol.md\n"
            "  then: domain-library run library_phase33_dispatch --slug {slug} --record "
            "--dispatch-result _meta/extractions/{slug}/dispatch-result.json",
        ),
        rerun_files=("dispatch_result",),
    ),
    Phase("3.4", "library_phase34_verify", "READY_FOR_3.4"),
    Phase("3.5", "library_phase35_presentations", "READY_FOR_3.5"),
    Phase("4", "library_phase4_merge_score", "READY_FOR_4", " --prepare"),
    Phase("5", "library_phase5_pages", "READY_FOR_5"),
    Phase("post", "library_audit", "READY_FOR_POST", " --wiki . --report _meta/reports/audit-{slug}.json"),
)
PHASE_IDS = tuple(phase.id for phase in PHASES)
PHASE_BY_READY = {phase.ready: phase for phase in PHASES}
# READY_FOR_2 predates the 2.1/2.2 split; phase 2 still admits it.
PHASE_BY_READY["READY_FOR_2"] = PHASE_BY_READY["READY_FOR_2.1"]


def rerun_record(gate: dict[str, Any]) -> dict[str, Any]:
    """The record a `domain-library rerun` STALE gate superseded, or the gate itself when it is not STALE."""
    while gate.get("status") == "STALE" and isinstance(gate.get("previous"), dict):
        gate = gate["previous"]
    return gate


def previous_pass(wiki: Path, slug: str, phase_id: str, completed: set[str]) -> dict[str, Any]:
    """The PASS gate of the row before `phase_id` ({} for the first row); raises unless that phase passed."""
    index = PHASE_IDS.index(phase_id)
    if not index:
        return {}
    previous = PHASE_IDS[index - 1]
    path = gate_path(wiki, slug, previous)
    if not path.exists():
        raise FileNotFoundError(f"Phase {previous} gate not found: {path}")
    gate = read_json(path)
    if gate.get("status") != "PASS":
        raise RuntimeError(f"Phase {previous} gate is not PASS: {path}")
    if previous not in completed:
        raise RuntimeError(f"pipeline-state.json does not mark Phase {previous} complete")
    return gate


# Statuses outside the READY sequence and the guidance `next` prints for each.
# Templates may use {slug}, and {phase} for the state's current_phase.
STATUS_GUIDANCE = {
    "AWAITING_USER_CONFIRMATION": (
        "HUMAN GATE — do not automate past this point.\n"
        "  1. Present _meta/extractions/{slug}/concept-selection-candidates.md and\n"
        "     concept-selection-rationale-packet.md to the library owner.\n"
        "  2. Write their choices to _meta/extractions/{slug}/phase4-user-selection.json\n"
        "     as {{\"confirmed_slugs\": [...]}}.\n"
        "  3. domain-library run library_phase4_merge_score --slug {slug} --confirm "
        "--selection _meta/extractions/{slug}/phase4-user-selection.json"
    ),
    "DONE": "Nothing. Ingest complete for this slug.",
    "LEGACY_FROZEN": "Nothing. This slug is frozen pre-gate legacy content; do not run phase runners on it.",
    "FAILED": (
        "BLOCKED. Read gates/phase-{phase}.json and the phase report for the "
        "failure detail, fix the cause, and rerun that phase runner. "
        "Never edit gate/state files by hand."
    ),
    "IN_PROGRESS": (
        "A runner is mid-flight or crashed. If no process is running, read the newest gate/report "
        "JSON to see how far it got, then rerun the current phase runner (they are idempotent "
        "up to their overwrite latches). Do not skip ahead."
    ),
}


def status_after(phase_id: str) -> str:
    """The status a slug moves to when `phase_id` passes."""
    index = PHASE_IDS.index(phase_id) + 1
    return PHASES[index].ready if index < len(PHASES) else "DONE"


class Halt(Exception):
    """Stop a run with `ERROR: <message>` and exit 2, leaving every gate and the state untouched."""


class PhaseRun:
    """One runner invocation over its phases: the table rows that share its runner.

    Work callbacks read the admitted state through it, record gates with `passed`
    (or `gate` for a non-PASS status), and may set `status` to end in a status
    other than the one after their last gate.
    """

    def __init__(
        self,
        wiki: Path,
        slug: str,
        phases: tuple[Phase, ...],
        runner: str,
        admit_statuses: frozenset[str] | None,
        report_path: Path | None,
        report: dict[str, Any],
        report_key: str,
        fail_fields: dict[str, Any],
    ) -> None:
        self.wiki = wiki
        self.slug = slug
        self.phases = phases
        self.runner = runner  # name recorded in state and the log
        self.admit_statuses = admit_statuses  # when set, the only statuses (at its phases) that admit the run
        self.report_path = report_path
        self.report = report  # the phase report as last built; marked FAIL on failure
        self.report_key = report_key  # gate field naming the report
        self.fail_fields = fail_fields  # extra fields for the FAIL gate
        self.state: dict[str, Any] = {}  # pipeline state as admitted
        self.status: str | None = None
        self.previous_gate: dict[str, Any] = {}
        self.gates: dict[str, str] = {}
        self.completed: list[str] = []
        self.written: list[str] = []  # phases whose gate this run wrote, in order

    def admit(self) -> None:
        first = self.phases[0]
        if first is PHASES[0] and not state_path(self.wiki, self.slug).exists():
            return  # a fresh intake: only the first phase may start a slug's state
        self.state = state = load_state(self.wiki, self.slug)
        self.previous_gate = previous_pass(self.wiki, self.slug, first.id, {str(x) for x in state.get("completed_phases", [])})
        status = state.get("status")
        own = str(state.get("current_phase")) in {phase.id for phase in self.phases}
        if self.admit_statuses is not None:
            admitted = status in self.admit_statuses and own
        else:
            ready = {ready for ready, phase in PHASE_BY_READY.items() if phase in self.phases}
            ready.add(status_after(self.phases[-1].id))
            admitted = status in ready or (status in PAUSED_STATUSES and own)
        if not admitted:
            raise RuntimeError(f"pipeline-state status is not ready for Phase {first.id}: {status}")
        self.gates = {str(k): str(v) for k, v in state.get("gates", {}).items()}
        self.completed = [str(x) for x in state.get("completed_phases", [])]

    def gate(self, phase_id: str, status: str, payload: dict[str, Any], inputs: list[Path] | None = None) -> str:
        """Write and record `phase_id`'s gate with `status`; returns the gate's wiki-relative path."""
        self.gates[phase_id] = rel(write_gate(self.wiki, self.slug, phase_id, status, payload, inputs), self.wiki)
        self.written.append(phase_id)
        return self.gates[phase_id]

    def passed(self, phase_id: str, payload: dict[str, Any], inputs: list[Path] | None = None) -> str:
        """Write `phase_id`'s PASS gate and mark the phase complete; returns the gate's wiki-relative path."""
        path = self.gate(phase_id, "PASS", payload, inputs)
        if phase_id not in self.completed:
            self.completed.append(phase_id)
        return path

    def finish(self) -> None:
        current = self.written[-1] if self.written else self.phases[0].id
        status = self.status or status_after(self.written[-1])
        write_state(self.wiki, self.slug, status, current, self.completed, self.gates, runner=self.runner)

    def fail(self, exc: Exception) -> NoReturn:
        phase = next((p.id for p in self.phases if p.id not in self.written), self.phases[-1].id)
        payload: dict[str, Any] = {"reason": str(exc), **self.fail_fields}
        if self.report_path is not None:
            if self.report and self.report.get("status") != "FAIL":
                self.report["status"] = "FAIL"
                self.report["failures"] = [str(exc)]
                write_json(self.report_path, self.report)
            payload[self.report_key] = rel(self.report_path, self.wiki) if self.report_path.exists() else ""
        self.gates[phase] = rel(write_gate(self.wiki, self.slug, phase, "FAIL", payload), self.wiki)
        try:
            prior = load_state(self.wiki, self.slug)
        except Exception:  # missing or unreadable state: there are no records to keep
            prior = {}
        gates = {str(k): str(v) for k, v in (prior.get("gates") or {}).items()}
        gates.update(self.gates)
        completed = [str(x) for x in prior.get("completed_phases") or []]
        completed += [p for p in self.completed if p not in completed]
        write_state(self.wiki, self.slug, "FAILED", phase, completed, gates, runner=self.runner)
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)


T = TypeVar("T")


def run_phase(
    first: str,
    wiki: Path,
    slug: str,
    work: Callable[[PhaseRun], T],
    *,
    admit: frozenset[str] | None = None,
    report_path: Path | None = None,
    report: dict[str, Any] | None = None,
    report_key: str = "report",
    fail_fields: dict[str, Any] | None = None,
    record_failures: bool = True,
    runner: str | None = None,
) -> T:
    """Admit, run and record one runner's phases, starting at phase `first`.

    @cc [label:product] phase-run-transitions
    Admission: the previous row's gate is PASS and in completed_phases, and the
    status is a READY status of the runner's phases, the status its last phase
    writes on PASS (rerun of a finished phase), or a paused status
    (IN_PROGRESS/FAILED/AWAITING_USER_CONFIRMATION) with current_phase among its
    phases; `admit` replaces those statuses (still at its phases). The first row
    alone is also admitted without a state file (a fresh intake). Success: state
    moves to `run.status` when work set it, else to the status after the last
    gate work passed; its current_phase is that last gate's phase, else the
    runner's first phase; every on-disk gate and completed record is kept.
    `Halt` from work, or any failure when `record_failures` is false:
    `ERROR: <message>`, exit 2, gates and state untouched. Failure (admission or
    work): a FAIL gate for the first phase not passed in this run (plus
    `fail_fields`), a FAILED state merged with the on-disk gates and completed
    phases, `ERROR: <reason>` on stderr, exit 2. With `report_path`, the FAIL
    gate's `report_key` field names the report and an unfailed `run.report` is
    rewritten as FAIL. State and log record `runner` (default: the phase row's
    runner module), for a second entry point to the same rows.
    """
    module = PHASES[PHASE_IDS.index(first)].runner
    phases = tuple(phase for phase in PHASES if phase.runner == module)
    run = PhaseRun(
        wiki,
        slug,
        phases,
        runner or f"{module}.py",
        admit,
        report_path,
        {} if report is None else report,
        report_key,
        fail_fields or {},
    )
    try:
        run.admit()
        result = work(run)
        run.finish()
    except Exception as exc:
        if isinstance(exc, Halt) or not record_failures:
            print(f"ERROR: {exc}", file=sys.stderr)
            raise SystemExit(2)
        run.fail(exc)
    return result
