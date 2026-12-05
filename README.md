# build your own domain library

[![ci](https://github.com/nikos-repos/build-your-own-domain-library/actions/workflows/ci.yml/badge.svg)](https://github.com/nikos-repos/build-your-own-domain-library/actions/workflows/ci.yml)

an academic-book ingestion and extraction pipeline that builds a markdown knowledge base from pdfs. it follows the llm wiki pattern proposed by andrej karpathy and turns source documents, including 900+-page books and academic articles, into source-grounded concept pages.

each concept page is a markdown library page. every visible claim links to an embed of its exact source passage.
the reading loop is concept page → chapter context → concept page.

## pipeline

the workflow runs ocr, reconstructs source material as structured markdown, splits chapters, assigns stable block ids, classifies text blocks, dispatches specialist extraction workers, verifies gathered evidence, scores candidate concepts, waits for human review, and writes schema-compliant pages under [`_meta/contracts/PAGE_SCHEMA.md`](_meta/contracts/PAGE_SCHEMA.md).

## intended users

- researchers, students, independent scholars, and users new to ai-assisted tools who need evidence-linked knowledge extraction.
- users whose llm wiki or ai second-brain project did not produce reproducible, evidence-linked results.

## quickstart

```bash
git clone https://github.com/nikos-repos/build-your-own-domain-library.git
cd build-your-own-domain-library
python3 -m venv .venv  # Python 3.12+
. .venv/bin/activate
pip install -r requirements.lock
pip install --no-deps .
cp .env.example .env
(cd _meta/pdf-inspector-router && cargo build --locked --release)
domain-library doctor
python -m tests
bash tests/docs_drift_check.sh .
```

the default phase 1 parser is hybrid. the local firecrawl pdf inspector rust sidecar processes each page, then routes pages it cannot parse cleanly to glm-ocr. this limits paid ocr to fallback pages; most books use both engines.

start a pdf with:

```bash
domain-library start --slug "$SLUG" --pdf "$PDF_PATH"
```

this command runs both parsers. no separate step enables glm fallback.

use `--parser glm-ocr` to send every page to glm-ocr instead. this is the pre-hybrid extraction behavior.

### url and article intake

run `domain-library run library_add URL [--slug "$SLUG"]`. arxiv and `.pdf` urls download to `raw/dropbox/` and print the exact `start` command. for html, first run `pip install -e '.[web]'`. the runner writes `raw/articles/<slug>/article.md`, skips ocr, and starts the normal pipeline at phase 2.1.

### configuration and secrets

customize `_meta/config/domain.json` for the field. its `lanes` array defines specialist prompt contracts and expected outputs. specialist worker prompt contracts live under `agents/library-workers/`, one folder per lane referenced by `domain.json`.

set `ZHIPU_API_KEY` and `GLM_OCR_TIMEOUT` in the root `.env` for both the default hybrid parser and the `--parser glm-ocr` override. normal pdf ingestion generally needs the key because the local scan rarely selects zero fallback pages.

agent runtimes select their own model and authentication per worker. the repository records the actual runtime, model, task id, and job id after dispatch.

## output and proof

published pages are written under `concepts/`. a license-attributed example result is available in [`examples/demo-library`](examples/demo-library/README.md).

the canonical phase workflow is the [ingest skill](agents/orchestrator/skills/domain-library-ingest-pipeline/SKILL.md). page requirements are in [`_meta/contracts/PAGE_SCHEMA.md`](_meta/contracts/PAGE_SCHEMA.md), and security guidance is in [`SECURITY.md`](SECURITY.md).

setup takes a few minutes after python and rust are available. under the hybrid default, glm-ocr cost scales with local-scan fallback pages rather than the full document.

## cost and token ledger

glm responses from hybrid fallback and whole-document runs, plus dispatch tasks that report tokens, append immutable json lines to `_meta/extractions/<slug>/cost-ledger.jsonl`. ocr responses without token metadata record page count as a clearly labeled proxy. the final audit report includes input and output tokens with per-phase totals.

## safe reruns

to re-run a phase without deleting source or generated artifacts:

```bash
domain-library rerun --slug "$SLUG" --from 3.3 --yes
domain-library next --slug "$SLUG"
```

`rerun` marks only existing gates at and after the selected phase `STALE`, preserves each old gate under `previous`, and moves state back to that phase. it writes metadata only, and refuses a phase whose predecessor has not passed. for phase 2, an unchanged `book_fidelity.md` and optional `chapter-boundaries.json`, with the chapters and manifest still intact, restore the `STALE` 2.1/2.2 gates to `PASS` instead of rewriting chapter artifacts. do not use a runner's `--force` unless its documented overwrite behavior is intended.

## domain library terms

- **slug** — the id of one source book, such as `davey-2014`. it indexes all material by name.
- **block id** — a `^<slug>-chNN-NNNN` anchor on every substantive chunk in `raw/papers/<slug>/chapters/*.md`.
- **unit** — one extraction work parcel: a chapter or a ≤2000-line chapter segment.
- **lane** — one specialist extraction role for definitions, formulas, examples, warnings, or empirical context. the workflow dispatches one agent task per unit × lane.
- **gate** — machine-written json under `_meta/extractions/<slug>/gates/` that records pass or fail for a phase. every phase writes one and checks its predecessor.
- **stale gate** — a prior gate invalidated by `domain-library rerun`. its old payload remains under `previous`, and `domain-library next` supplies the command to rebuild it.
- **claim confidence** — `EXTRACTED` is an exact source quote, `INFERRED` is a disclosed interpretation marked `⚠` on pages, and `AMBIGUOUS` remains for phase 4 human review.
- **embed** — an obsidian transclusion, `![[target#^block-id]]`, that renders a source passage in a concept page.

## maintenance

start with [`CONTRIBUTING.md`](CONTRIBUTING.md). keep candidate research in the maintainer backlog, not in runtime instructions or release claims.

[`docs/performance.md`](docs/performance.md) charts how phases 2.1 → post went from 9.3 s to 1.4 s on a 175-page book without changing any output, and which assumptions the speedups rely on.

## planned upgrades

- entity pages. the current version records entity mentions in extraction json but does not create entity pages.
- an automatic run-everything mode without human intervention during page creation.
- an onboarding plugin for popular agent harnesses.
- automated specialist agents: library auditor and maintenance roles.
