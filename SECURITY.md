# Security

## Secrets

`ZHIPU_API_KEY` in the root `.env` (with optional `GLM_OCR_TIMEOUT`) is used by
the default hybrid parser for the fallback pages the local inspector routes to
GLM-OCR, and by an explicit `--parser glm-ocr` whole-document run. Assume the
default path needs the key: only a document whose local scan selects zero
fallback pages completes without it. The `.env` file is gitignored and
`domain-library doctor` verifies that. Never commit a real key;
`.env.example` holds the placeholder form. If a secret does leak, rotate the
credential first, then clean history, and report the exposure privately to the
repository owner.

## OCR endpoint and parser pinning

`domain_library/glm_ocr.py` sends the API key only to the fixed official Zhipu endpoint.
The endpoint is deliberately not configurable, so a malicious config or
environment variable cannot redirect your key to another host. The local half
of the default hybrid parser is pinned to Firecrawl `pdf-inspector`
`20f24d1f8d4ade4f76224ef7c930c83f4423390a`, `lopdf`
`7a05512d831415b1f2b1ce522391d6beab8a1284`, and the committed Cargo lockfile.
Build it with `cargo build --locked --release` in
`_meta/pdf-inspector-router`; `domain-library doctor` checks the binary's
reported revisions and `full` scan strategy, and verifies `ZHIPU_API_KEY` for
either parser. Use `doctor --no-secrets` to skip the credential check on a
machine that is not running ingest.

The sidecar rejects encrypted PDFs during its no-password preflight, including
files decryptable with an empty password. It accepts no supplied password.
For non-encrypted PDFs, only the exact source pages selected by the local full
scan can be sent to Zhipu as GLM fallback; all other inspection stays local.

## Remote URL ingest

`library_add` accepts only HTTP(S) URLs, re-validates every redirect target,
limits a response to 50 MiB, and uses a 60-second timeout. This boundary
prevents local-file redirects; it does not make remote content trustworthy.

GLM fallback crop images download only over HTTPS from the provider's asset
hosts. Redirects are followed manually and every hop is checked against the
same host list, at most three hops; each image is written to a temporary file
and renamed into place only after the size limit passes.

## Private source data

`raw/`, `_meta/extractions/`, `_meta/reports/`, and `concepts/` are gitignored
by default. Ingested books, OCR output, and generated pages never leave your
machine unless you deliberately commit them. Treat PDFs, OCR output, and
generated pages as potentially private: do not publish proprietary sources,
credentials, personal data, or absolute local paths. Red line 26 in the
ingest skill forbids publishing private raw files, secrets, or personal data.

## Pipeline integrity

Phase runners validate slugs and constrain generated paths. Do not bypass
those entry points with hand-written state, gates, or outputs.

## Reporting

Open a GitHub issue (omit sensitive details).
