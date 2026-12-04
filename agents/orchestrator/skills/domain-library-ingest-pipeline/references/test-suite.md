# Smoke Tests

`tests/library_pipeline_test_suite.py` holds the executable contract tests. Test names describe the behavior they protect; read the suite rather than a copied inventory.

Coverage areas:

- Phase 1 intake: source identity, chunk resume, hybrid Firecrawl/GLM routing by original page, sidecar contract validation, OCR asset download bounds, and fidelity image requirements.
- URL intake: scheme and redirect checks, response size limits, arXiv/PDF resolution, and HTML articles reaching Phase 2.3.
- Chapters, blocks, and images (Phases 2.1–2.4): boundary handling, overwrite latches, block-ID coverage and slug checks, fallback chunks, and local image rebasing.
- Vision, source index, and size split (Phases 3.0–3.2): vision-log resolution, anchor classification, split-unit naming, and index regeneration.
- Specialist dispatch and verification (Phases 3.3–3.5): runtime job records, output schema, evidence hygiene, and presentation gates.
- Selection and pages (Phases 4–5): scoring, duplicate flags, the human confirmation gate, page rendering, formatting, and overwrite protection.
- State and integrity: the `next` state machine, stale reruns, gate drift detection, atomic JSON writes, the cost ledger, embed resolution, and final audit.

## Commands

```bash
cd /path/to/build-your-own-domain-library
python3 -m py_compile _meta/scripts/*.py
python -m tests.library_pipeline_test_suite
(cd _meta/pdf-inspector-router && cargo test --locked)
```

## Required before final completion on real ingest

```bash
domain-library run library_audit \
  --slug "$SLUG" \
  --wiki "$WIKI_PATH" \
  --report "_meta/reports/audit-$SLUG-$(date +%Y%m%d).json"
```

A failed final audit means the ingest is not complete.
