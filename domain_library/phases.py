"""The single owner of the ingest phase order and the statuses that move a slug through it.

@cc [label:architecture] phases-single-owner
Phase ids, their order, READY statuses and `next` guidance are defined only
here. Table order is pipeline order: a phase's predecessor is the row before
it, and passing a phase writes the next row's READY status (DONE after the
last row). `domain-library rerun` takes its choices and order from PHASES;
`domain-library next` renders its commands and guidance from this module.
deletes: cli.PHASE_ORDER, next.NEXT
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Phase:
    id: str
    runner: str  # module under domain_library that runs the phase
    ready: str  # pipeline-state status that admits the phase
    next_args: str = ""  # appended to `domain-library run <runner> --slug <slug>` by `next`; may use {slug}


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
