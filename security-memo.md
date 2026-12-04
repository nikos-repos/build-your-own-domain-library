# Security memo

Security-relevant fixes from the 2026-12 revamp. Each was reproduced before the
fix and re-probed after it; none has a dedicated regression test, by owner
decision. Add one if any of these paths changes.

| Area | Issue fixed | Where |
| --- | --- | --- |
| Shell output | `resolve_ocr_output --shell` printed Python `repr` values that the runbook `eval`s; a path containing `$(...)` or a quote executed. Values are now `shlex.quote`d. | `domain_library/resolve_ocr_output.py` |
| Shell output | `domain-library next` rendered the phase-1 rerun command with an unquoted source PDF path. It now uses `shlex.join`. | `domain_library/next.py` |
| Outbound HTTP | GLM crop downloads followed redirects and only checked the final URL, so an allowlisted URL could bounce through an internal host. Every hop is now validated, with at most three redirects. | `domain_library/glm_ocr.py` (`_open_asset_response`) |
| Filesystem | `prune_raw --apply` joined an unvalidated `--slug` into `shutil.rmtree` paths; an absolute or `..` slug escaped `raw/papers/`. Slugs, including `--all` discoveries, are validated first. | `domain_library/prune_raw.py` |
| Cache integrity | Interrupted crop downloads left partial files that later runs trusted as cached. Downloads now publish atomically. | `domain_library/glm_ocr.py` (`download_assets`) |
| Evidence integrity | `domain-library restart --yes` deleted a slug's sources while published concept pages still linked into them; reusing the slug for another PDF could make those pages cite the wrong text. It now refuses, deleting nothing, while any concept page cites the slug's block IDs or links into `raw/papers/<slug>/`. | `domain_library/cli.py` (`pages_citing`) |

Open, needing an owner decision rather than a code fix:

- `wiki_integrity` resolves a unique bare note name and reports a unique
  partial path as a suffix match, while `_meta/contracts/PAGE_SCHEMA.md` says
  evidence must target the full chapter path. Enforcing the contract could
  fail existing pages.
