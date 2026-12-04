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
| Evidence integrity | `domain-library restart --yes` deleted a slug's sources while published concept pages still linked into them; reusing the slug for another PDF could make those pages cite the wrong text. It now refuses, deleting nothing, while any concept page cites the slug's block IDs or has a link or embed (block, whole note, or file such as an image) that points into `raw/papers/<slug>/`. | `domain_library/cli.py` (`pages_citing`), `domain_library/wiki_integrity.py` (`link_targets`) |
| Evidence integrity | A bare chapter filename or partial chapter path resolved in Obsidian, so phase 5 accepted bare names and the vault audit accepted both, despite PAGE_SCHEMA's full-path rule. Both now report `noncanonical_target` and fail. `domain-library run repair_embeds --wiki .` previews the rewrite; `--apply` writes it and also turns unresolved evidence links into inline code. | `domain_library/wiki_integrity.py` (`resolve_target`), `domain_library/repair_embeds.py` |
