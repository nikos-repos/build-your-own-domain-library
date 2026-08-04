# Build Your Own Domain Library

[![CI](https://github.com/nikos-repos/build-your-own-domain-library/actions/workflows/ci.yml/badge.svg)](https://github.com/nikos-repos/build-your-own-domain-library/actions/workflows/ci.yml)

An academic book ingestion and extraction pipeline for building a markdown knowledge base from PDFs. Inspired by the LLM Wiki pattern proposed by Andrej Karpathy, but revamped in a way that **actually works.** This gated pipeline turns a raw source document (such as 900+ page books, and academic research articles) into **source-grounded, rich concept pages**.

Concept pages are markdown Library pages where every single claim you can see is backed by a click-through embed of the exact source passage.

For me, this system makes tackling advanced subjects feel like a treasure hunt:

Pick a concept that sounds cool → Read the detailed concept page → Navigate back to the full chapter for anything you don't understand → Repeat.

## What the pipeline does

This customizable workflow runs OCR, reconstructs raw source material into structured markdown, splits chapters, assigns stable block IDs to each text chunk, classifies text blocks, dispatches specialist extraction workers, verifies gathered evidence, scores candidate concepts, waits for human review, and writes final schema-compliant pages per [`_meta/contracts/PAGE_SCHEMA.md`](_meta/contracts/PAGE_SCHEMA.md).

## Who this is for

* Researchers, students, independent scholars, or users new to AI-assisted tools desiring a useful system that isn't just hype.

* Anybody who was disappointed when their "LLM-Wiki" or "AI second-brain" project never actually functioned for reproducible evidence-linked knowledge extraction.

## Quickstart

```bash
git clone https://github.com/nikos-repos/build-your-own-domain-library.git
cd build-your-own-domain-library
python3 -m venv .venv  # Python 3.12+
. .venv/bin/activate
pip install -r requirements.lock
pip install --no-deps .
cp .env.example .env
(cd tools/pdf-inspector-router && cargo build --locked --release)
domain-library doctor
python -m tests.library_pipeline_test_suite
bash _meta/scripts/docs_drift_check.sh .
```

The default Phase 1 parser is hybrid: the local Firecrawl PDF Inspector Rust
sidecar parses every page, and the pages it cannot parse cleanly are routed
automatically to GLM-OCR. The point is to cut OCR spend and speed up ingest by
paying for OCR only where it is actually needed — not to remove OCR from the
pipeline. Expect most books to use both halves.

The local half is locked to `pdf-inspector`
`20f24d1f8d4ade4f76224ef7c930c83f4423390a` and its committed Cargo lockfile;
`doctor` verifies the built binary's revision, `lopdf` revision, and full-scan
metadata, and checks `ZHIPU_API_KEY` so a missing credential fails at preflight
rather than partway through a run. Start a PDF with:

```bash
python3 library.py start --slug "$SLUG" --pdf "$PDF_PATH"
```

That one command runs both halves; there is no separate step to enable GLM
fallback. Use `--parser glm-ocr` to send every page to GLM instead, which is
the pre-hybrid behavior and costs correspondingly more.

### URL and article intake

Use `domain-library run library_add URL [--slug "$SLUG"]`. arXiv and `.pdf`
URLs download to `raw/dropbox/` and print the exact `start` command. For HTML,
first install `pip install -e '.[web]'`; the runner writes
`raw/articles/<slug>/article.md`, skips OCR, and starts the normal pipeline at
Phase 2.1. Video and transcripts are intentionally unsupported.


### Configuration and secrets

Customize `_meta/config/domain.json` for your field. Its `lanes` array defines the specialist prompt contracts and expected outputs. The specialist worker prompt contracts live under `agents/library-workers/` (one folder per lane, referenced by `domain.json`).

`ZHIPU_API_KEY` and `GLM_OCR_TIMEOUT` in the root `.env` cover both halves of
the default hybrid parser and the `--parser glm-ocr` override. Plan on needing
the key for normal PDF ingest; a PDF clean enough that the local scan selects
zero fallback pages is the exception, not the rule. Agent runtimes choose their
own model and authentication;
the repository records the actual runtime, model, task ID, and job ID after
dispatch.

## Output and proof

Published pages are written under `concepts/`. A license-attributed mini example result is available in [`examples/demo-library`](examples/demo-library/README.md).

The canonical phase workflow is the [ingest skill](agents/orchestrator/skills/domain-library-ingest-pipeline/SKILL.md). Page requirements are in [`_meta/contracts/PAGE_SCHEMA.md`](_meta/contracts/PAGE_SCHEMA.md), and security guidance is in [`SECURITY.md`](SECURITY.md).

Setup is intended to take only a few minutes after Python and Rust are
available. Under the hybrid default, GLM cost scales with the fallback pages
the local scan selects rather than with the whole document, which is where the
savings come from.

## Cost and token ledger

GLM responses from hybrid fallback and whole-document runs, plus dispatch tasks that report
tokens, append immutable JSON lines to
`_meta/extractions/<slug>/cost-ledger.jsonl`. OCR responses without token
metadata record their page count as a clearly labeled proxy. The final audit
report includes aggregate input/output tokens and per-phase totals; USD
conversion is intentionally not performed.

## Safe reruns

To re-run a phase without deleting source or generated artifacts:

```bash
domain-library rerun --slug "$SLUG" --from 3.3 --yes
domain-library next --slug "$SLUG"
```

`rerun` marks only existing gates at and after the selected phase `STALE`,
preserves each old gate under `previous`, and moves state back to that phase.
It writes metadata only. For Phase 2, an unchanged `book_fidelity.md` and
optional `chapter-boundaries.json` produce `SKIP (unchanged)` instead of
rewriting chapter artifacts. Do not use a runner's `--force` unless its
documented overwrite behavior is intended.

## Domain Library specific language

* **slug** — set ID of one source book (ex: `davey-2014`). Indexes everything by name.
* **block ID** — `^<slug>-chNN-NNNN` anchor stamped on every substantive chunk in `raw/papers/<slug>/chapters/*.md`.
* **unit** — one extraction work parcel (a chapter, or a ≤2000-line part of one).
* **lane** — one specialist extraction role (definitions, formulas, examples, warnings, empirical context). One agent task per unit × lane.
* **gate** — machine-written JSON under `_meta/extractions/<slug>/gates/` recording PASS/FAIL for a phase. Every phase writes one; every phase checks its predecessor's.
* **STALE gate** — a prior gate invalidated by `domain-library rerun`; its old payload remains nested under `previous`, and `domain-library next` gives the phase command to rebuild it.
* **claim confidence** — `EXTRACTED` is an exact quoted source span, `INFERRED` is a disclosed interpretation marked `⚠` on pages, and `AMBIGUOUS` is retained for Phase 4 human review.
* **embed** — Obsidian transclusion `![[target#^block-id]]` that renders the source passage inside a concept page.

## Maintaining the pipeline

Start with [`CONTRIBUTING.md`](CONTRIBUTING.md). Candidate research belongs in
the maintainer backlog, not in runtime instructions or release claims.

## Planned Upgrades

- Entity pages. The current version records entity mentions in extraction JSON but does not create entity pages; a future version will publish them.

- Automatic run everything mode (no human intervention at page creation).

- Onboarding plugin for popular agent harnesses.

- PDFs use the hybrid parser by default: the pinned local Firecrawl PDF
  Inspector sidecar plus automatic GLM-OCR fallback for the pages it cannot
  parse cleanly. `--parser glm-ocr` still sends every page to OCR.

- Automated specialist agents: Library Auditor and Maintenance roles.
