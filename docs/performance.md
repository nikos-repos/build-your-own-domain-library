# pipeline performance

this page records how phases 2.1 → post got faster on the `hill-climb` branch without changing a single output byte. ocr (phases 1 and 1.5) has a fixed external cost and was out of scope; every measurement starts from a library frozen right after phase 1.5.

## result

| corpus | before (`91f6d4a`) | after (`222737d`) | speedup |
|---|---|---|---|
| large: 175-page book, 15 chapters, 75 specialist tasks, 80 concept pages | 9.27 s | 1.36 s | 6.8× |
| small: two-chapter book built from `tests/fixtures.py` content, 15 concept pages | 1.47 s | 0.58 s | 2.5× |

![total seconds for phases 2.1 to post after each commit, both corpora](performance/progress.svg)

every gate, report, chapter, presentation and concept page the two runs write is byte-identical to the baseline. the round-2 band marks the second pass of the work, which went after process startup once the big compute hotspots were gone.

## where the time went

![seconds per pipeline step before and after, both corpora](performance/phases.svg)

before, four steps held 85% of the large run: phase 5 page formatting (3.8 s), phases 2.3 and 4 --prepare (1.6 s each, almost all of it the same minhash duplicate scan), and the post-phase audit (1.0 s). after, no step takes more than 0.3 s, and the largest single cost is starting python once per step.

## what changed, in four ideas

### 1. do expensive work once

- **minhash duplicate scan** (phases 2.3 and 4): hash each block's shingles in c-level `map` chains (`091b82e`); compare only blocks that share a shingle, because equal minima need a shared shingle (`7243ccc`); screen every pair on 32 of the 128 permutations and give only the survivors the rest (`891ee9a`).

```mermaid
flowchart TD
  b["249 blocks with 20+ words"] --> p["2,528 pairs share a 5-word shingle<br/>(all-pairs would be 30,876)"]
  p --> h["sign 184 blocks on 32 permutations"]
  h --> s["176 pairs can still reach the 0.85 threshold"]
  s --> t["sign their 63 blocks on the other 96 permutations"]
  t --> r["107 near-duplicate suspects, same as the original scan"]
```

- **phase 5 pages repeat their presentations' sections.** the five lane pages of a unit share 11 of their 13 sections, and so do the five 270 KB core-idea pages. pages are now cut before each `## ` heading and each distinct section is formatted once: 336 of 1,040 sections, 739 KB of 2.8 MB (`4d44a3c`).
- **link checks:** parse a page's block links once per text (`6415296`), resolve each link target once per page (`34c5929`), memoize each linked file's canonical path (`219cbe7`), and cache `rel()` per process (`5617686`, `118fad5`).
- **lexical overlap scoring** tokenizes each text once (`886da6c`).

### 2. use every core

- phase 5 formats pages in a process pool (`0bf9871`), validates them on the same workers (`54a6a10`), starts the largest items first so one giant page does not finish alone (`a3989b9`), and loads mdformat once before forking so 24 workers do not each spend ~45 ms warming it up (`5985bb4`).
- minhash signs blocks on workers (`8262d86`).
- one helper owns this pattern: `worker_pool` and `pool_map` in `domain_library/common.py`, results always in input order.

```mermaid
flowchart TD
  c["80 confirmed concepts"] --> r["render 80 pages in the parent"]
  r --> s["cut before each '## ' that follows a blank line<br/>(never inside front matter): 1,040 sections"]
  s --> d["keep the 336 distinct sections"]
  d --> m["load mdformat once, then fork workers"]
  m --> f["format sections, largest first"]
  f --> j["join each page's sections back together"]
  j --> v["check Obsidian embeds and anchors survived,<br/>then validate each page, on the same workers"]
  v --> w["write pages, index and report in the parent"]
```

### 3. stop paying for process launches

each of the 14 steps used to start two python processes: `domain-library run` loaded the whole cli, including phase 1 and the pdf inspector, and then started `python -m domain_library.<runner>`. now:

- the runner runs inside the cli process through `runpy`, with `python -m`'s argv, search path and exit codes (`20e7163`);
- `run` builds only its own argument parser, so other commands' imports stay unloaded (`2ba4d66`);
- record classes are `typing.NamedTuple`, which keeps `dataclasses` and its `inspect` import off every launch (`b758465`).

```mermaid
flowchart TB
  subgraph before["before: two python processes per step"]
    direction LR
    a1["domain-library run X"] --> a2["python 1 loads the full cli:<br/>phase 1, pdf inspector, 3.3 dispatch"] --> a3["python 2:<br/>python -m domain_library.X"]
  end
  subgraph after["after: one python process"]
    direction LR
    b1["domain-library run X"] --> b2["python 1 builds only<br/>the run parser"] --> b3{"same code python -m<br/>would load, and<br/>not phase 1?"}
    b3 -- yes --> b4["runpy runs domain_library.X<br/>as __main__"]
    b3 -- no --> b5["child process:<br/>python -m domain_library.X"]
  end
  before ~~~ after
```

phase 1 and its ocr client always launch as a child process, as before (`CHILD_RUNNERS` in `domain_library/cli.py`). a step that does almost nothing now costs 25–30 ms instead of 65–70 ms.

### 4. remove accidental quadratic and repeated regex work

- restoring protected obsidian links after mdformat ran one full-page `replace` per link; it is now one regex pass (`c4d1c7f`).
- phase 3.1 rebuilt and re-searched a regex per keyword per block (95,000 searches); each keyword list now compiles to one pattern (`15a30dd`).
- the block-link regex began with an optional `!`, so it was tried at every position; it now starts at the literal `[[` and scans 8× faster (`4e58edd`).

## every commit

points in the progress chart, measured the same way for every commit: median of 3 runs (5 for commits 13 to 15, re-timed after a noisy stretch), libraries in ram, each commit run with its own cli.

| # | commit | change | large s | small s |
|---|---|---|---|---|
| 0 | `91f6d4a` | baseline (v2) | 9.267 | 1.468 |
| 1 | `091b82e` | perf(minhash): hash signature shingles through c-level map chains | 7.755 | 1.465 |
| 2 | `c4d1c7f` | perf(pages): restore protected obsidian tokens in one regex pass | 6.749 | 1.483 |
| 3 | `219cbe7` | perf(integrity): memoize link target facts per vault index | 5.696 | 1.357 |
| 4 | `0bf9871` | perf(pages): format phase 5 pages in a process pool | 4.221 | 1.235 |
| 5 | `7243ccc` | perf(minhash): compare only blocks that share a shingle | 3.905 | 1.237 |
| 6 | `8262d86` | perf(minhash): sign blocks in worker processes | 2.858 | 1.235 |
| 7 | `15a30dd` † | perf(source-index): match classify keywords with one compiled regex per list | 2.717 | 1.228 |
| 8 | `34c5929` | perf(integrity): resolve each link target once per checked text | 2.459 | 1.204 |
| 9 | `54a6a10` | perf(pages): validate phase 5 pages in the formatting workers | 2.437 | 1.242 |
| 10 | `8dc58b5` | fix(pages): keep ordered token restore when a page holds token-shaped text | 2.467 | 1.245 |
| 11 | `20e7163` | perf(cli): run packaged runners in-process when python -m would load the same code | 2.010 | 0.757 |
| 12 | `5617686` | perf(common): resolve each reported path once per runner | 1.894 | 0.753 |
| 13 | `6415296` | perf(integrity): parse a page's block links once per text | 1.810 | 0.741 |
| 14 | `886da6c` | perf(grounding): tokenize lexical overlap texts once | 1.800 | 0.743 |
| 15 | `a3989b9` † | perf(common): start the costliest parallel items first | 1.787 | 0.745 |
| 16 | `4d44a3c` | perf(pages): format each distinct page section once | 1.623 | 0.729 |
| 17 | `891ee9a` | perf(minhash): screen pairs on 32 permutations before full signatures | 1.591 | 0.724 |
| 18 | `5985bb4` † | perf(pages): load mdformat once before forking page workers | 1.544 | 0.710 |
| 19 | `118fad5` | perf(common): cache rel() results per process | 1.528 | 0.706 |
| 20 | `2ba4d66` | perf(cli): keep the run path free of other commands' imports | 1.441 | 0.639 |
| 21 | `b758465` | perf(core): define records as NamedTuples to keep inspect off every launch | 1.388 | 0.604 |
| 22 | `4e58edd` | perf(integrity): scan block links from the literal [[ | 1.333 | 0.597 |
| 23 | `222737d` | fix(pages): never cut a page inside its front matter | 1.363 | 0.580 |

a single point can move by 0.05–0.2 s from one run to the next; the keep decisions used interleaved measurements, not this series.

† kept on paired evidence, not on the spread rule below. `a3989b9`: over 10 pairs its phase 5 median gain (0.030 s) was smaller than phase 5's run-to-run spread (0.061–0.072 s); phase 5 was faster in 9 of 10 pairs and the total in 10 of 10. `15a30dd`: its total gain (0.226 s, 7.2%) beat the candidate's spread (0.100 s) but not the reference's (0.264 s); the total was faster in all 6 pairs (median 0.206 s). `5985bb4`: over 10 pairs its phase 5 gain (0.044 s large, 0.011 s small) beat the candidate's large spread (0.016 s) but not the reference's (0.062 s), and on small it beat neither; phase 5 was faster in 10 of 10 pairs on both corpora.

## how outputs stayed identical

- **golden outputs.** the baseline run's gates, reports, chapters, presentations and pages (447 files on the large corpus, 105 on the small one) were saved with timestamps, the run date and the temporary library path normalized. every kept commit reproduced them byte for byte.
- **old-versus-new checks.** each rewritten function was run side by side with the original on every markdown file in the repo and the benchmark libraries, plus fuzzed edge cases:

| rewrite | compared on | differences |
|---|---|---|
| section-wise page formatting | 698 texts + 4,000 fuzzed front-matter pages | 0 |
| block-link parser | 698 texts + edge cases (`!![[`, `![[[`, bare `!`) | 0 |
| phase 3.1 keyword matching | 39,056 paragraphs | 0 |
| lexical word sets | 479 texts | 0 |
| minhash suspects | thresholds 0.2, 0.5, 0.85, 1.0 | 0 |

- **contracts.** the assumptions the speedups rest on are written as `@cc` contracts on the code they govern, checked with `ncm`:

| contract | where | what it promises |
|---|---|---|
| `page-pieces-format-alone` | `wiki_integrity.page_pieces` | formatting sections separately gives the same bytes; pages with fences, html blocks, link definitions, token-shaped text or unclosed front matter stay whole |
| `parallel-map-pure-cpu` | `common.pool_map` | only pure cpu work goes to workers, and results come back in input order |
| `run-as-python-m` | `cli.run_runner` | an in-process runner behaves exactly like `python -m`; phase 1 stays a child |
| `resolve-once-per-process` (ceiling) | `common.rel` | a path's realpath cannot change mid-run, because runners never create symlinks or `chdir` |

- **review fixes.** two rewrites changed bytes only for inputs no benchmark page contains. review caught both: a link whose alias spells a placeholder token (`8dc58b5`), and a `## ` comment inside yaml front matter (`222737d`). each fix restores the original bytes and is fuzz-checked.

## how it was measured

- **corpora.** the large corpus is a commercial book, snapshotted after phase 1.5. it is kept local and gitignored; it is never committed or quoted. the small corpus is built from `tests/fixtures.py` content. both run 2.1 → post.
- **replayed operator inputs.** the steps that need a person or agents are replayed from frozen files: the chapter boundaries for 2.1, the 3.3 dispatch result with every lane's markdown and schema output, the phase 4 concept selection, and the audit acknowledgements.
- **one fresh library per run,** built from `git archive HEAD` plus the snapshot, so phase 2's unchanged-input shortcut never skips work.
- **paired runs.** reference and candidate code alternate run by run, each leading half the pairs, with libraries on tmpfs: on the wsl disk any step randomly gained ~100 ms of writeback stall. a change was kept only if its target phase improved at least 5% beyond the run-to-run spread, the total did not get worse (round 1 also required the total to improve 5%), golden outputs matched, and `python -m tests` passed. the three commits marked † in the table were kept on paired evidence instead; every other change that missed the bar was reverted and logged.
- the harness lives with the book under the gitignored `docs/maintainers/bench/`.

## what is left

| cost on the large corpus | share | why it stays |
|---|---|---|
| starting python for each of 14 steps (~23 ms each) | ~25% | 12 ms is the interpreter itself; the rest is `pathlib`, `typing`, `json`, `argparse` and `tempfile`, which every runner needs |
| phase 5 (0.29 s) | 21% | mdformat is pure python: ~0.4 s of cpu for the distinct sections, spread over 12 cores with two threads each |
| post audit (0.25 s) | 18% | word-overlap scoring, yaml frontmatter parsing and image-name scans; the exact faster forms tried gained under 5% |

tried and not kept: capping workers at the physical core count (2–7%), non-blocking pool shutdown (the wait moves to interpreter exit), mapping `str.lower` over the word tokens (3%).
