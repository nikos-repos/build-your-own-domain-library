#!/usr/bin/env python3
"""Domain Library Phase 3.1 deterministic source-index runner."""
from __future__ import annotations

import argparse
import json
import re
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from domain_library.common import pipeline_parser, rel, utc_now, validate_slug, write_json
from typing import Any


from domain_library.chapter_format import (
    ExtractionUnit,
    block_text,
    discover_units,
    iter_block_candidates,
    parse_frontmatter,
    split_frontmatter,
)

CATEGORIES = [
    "Definitions",
    "Formulas",
    "Examples / Figures",
    "Warnings / Caveats",
    "Historical / Empirical References",
    "Transitional / Structural",
]

DEFINITION_KEYWORDS = [
    "is known as", "is defined as", "denoted", "let ", "we define", "refers to",
    "concept", "notion", "consists of", "main types", "known as", "represents",
    "means ", "signifies", "by definition", "differs from", "is called", "can be defined",
    "is a type of", "is the", "are the", "is an", "are an", "also called",
    "in general", "broadly speaking", "refers to the", "defined as the",
    "can be categorized", "can be classified", "is characterized by",
]
FORMULA_PATTERNS = [
    r"\\tag\{", r"\$\$", r"\\begin\{array\}", r"\\operatorname\*",
    r"\\sum_", r"\\min_", r"\\max_", r"\\int_", r"\\frac\{", r"\\left", r"\\right",
    r"\\begin\{equation\}", r"\\begin\{align\}", r"\\\[", r"\\\]", r"\$[^$]+\$",
    r"\\begin\{gather\}", r"\\begin\{multline\}", r"\\begin\{split\}",
    r"\\sqrt\{", r"\\alpha", r"\\beta", r"\\gamma", r"\\delta", r"\\sigma", r"\\mu",
    r"\\mathbb\{", r"\\mathcal\{", r"\\mathrm\{", r"\\mathbf\{",
]
EXAMPLE_KEYWORDS = [
    "Figure", "Table", "Algorithm", "Example", "Listing", "parameters", "numerical", "simulation",
    "pseudocode", "procedure", "steps", "python", "code", "import ", "def ", "print(",
    "output", "result", "returns", "yield", "plot", "chart", "graph", "visualize",
    "interactive", "candlestick", "time series",
]
WARNING_KEYWORDS = [
    "however", "caution", "limitation", "fragile", "assumes", "contradiction",
    "not confirmed", "differs from", "unlike", "too large", "too many", "too small",
    "only affects", "violation", "penalty", "risk", "danger", "problematic",
    "underestimate", "overestimate", "sensitive", "unstable", "drawback", "shortcoming",
    "important to note", "must be careful", "beware", "warning", "note that",
    "care must", "should not", "cannot be", "may not", "might not", "does not guarantee",
    "it is worth noting", "keep in mind", "be aware", "caveat", "pitfall",
]
# ponytail: generic citation cues only; domain-specific author names can be
# added per-library if classification recall needs a boost.
HISTORICAL_KEYWORDS = [
    "et al.", "study", "empirical", "paper", "work", "framework", "research",
    "according to", "proposed by", "introduced by", "developed by",
    "in their seminal", "classic paper", "well-known", "widely used",
    "first described", "originally published", "prior work", "previous studies",
    "literature", "citation", "reference", "survey",
]
TRANSITIONAL_PHRASES = [
    "the next section", "in this chapter", "in the following", "we will look",
    "let us look", "the following section", "in a nutshell", "to summarize",
    "in summary", "to conclude", "first, ", "second, ", "third, ", "finally, ",
    "lastly, ", "the next chapter", "as mentioned earlier", "as we have seen",
    "we start by", "we then switch", "we now turn", "we next", "before we",
    "after we", "in the previous", "in the next",
]
CODE_DATA_PATTERNS = [
    r"^```\w*\s*$",
    r"^(import |from \S+ import |def |class |print\(|>>> |\.\.\. )",
    r"^[%\w]+\s*=\s*",
    r"^\w+\.\w+\(",
    r"^\w+\(",
    r"^%\w+",
    r"^\d{4}-\d{2}-\d{2}\s+\d",
    r"^\d+\.\d+\s+\d+\.\d+",
    r"^\d+\.\d+$",
    r"^\d+$",
    r"^Epoch\s+\d+",
    r"^['\"]\w+['\"]:\s*['\"\d\[{]",
    r"^\{['\"]\w+['\"]:",
    r"^[\w\-]+,\s*[\w\-]+,",
]
SOURCE_JSON_RE = re.compile(r"<!--\s*source_index_json\s*\n(?P<json>.*?)\n\s*-->", re.DOTALL)


def keyword_matcher(keywords: list[str]) -> Callable[[str], bool]:
    """Whether lowercased text holds any keyword: a word-like keyword as a whole phrase, any other
    keyword as a plain lowercase substring.

    Word-like phrases start and end with [a-z0-9], so \\b on both sides is exactly the
    (?<!\\w)/(?!\\w) guard, and one alternation between them lets the regex engine scan once.
    """
    phrases: list[str] = []
    substrings: list[str] = []
    for keyword in keywords:
        phrase = keyword.strip().lower()
        if re.fullmatch(r"[a-z0-9]+(?: [a-z0-9]+)*", phrase):
            phrases.append(re.escape(phrase))
        else:
            substrings.append(keyword.lower())
    pattern = re.compile(rf"\b(?:{'|'.join(phrases)})\b")
    return lambda text: pattern.search(text) is not None or any(substring in text for substring in substrings)


HAS_DEFINITION_KEYWORD = keyword_matcher(DEFINITION_KEYWORDS)
HAS_EXAMPLE_KEYWORD = keyword_matcher(EXAMPLE_KEYWORDS)
HAS_WARNING_KEYWORD = keyword_matcher(WARNING_KEYWORDS)
HAS_HISTORICAL_KEYWORD = keyword_matcher(HISTORICAL_KEYWORDS)


from domain_library.phases import PhaseRun, run_phase


def classify(text: str) -> str:
    t = text.lower()
    word_count = len(text.split())
    stripped = text.strip()
    for pattern in FORMULA_PATTERNS:
        if re.search(pattern, text):
            return "Formulas"
    for pattern in CODE_DATA_PATTERNS:
        if re.search(pattern, stripped):
            return "Examples / Figures"
    if re.search(r"^(```|\{|\[)\s*$", stripped):
        return "Examples / Figures"
    if re.search(r"^[A-Z][A-Za-z\s\-/]+:\s", stripped) and word_count >= 5:
        return "Definitions"
    if word_count >= 8 and HAS_DEFINITION_KEYWORD(t):
        return "Definitions"
    if word_count >= 5 and re.search(r"\b(is defined as|is known as|also called|refers to)\b", t):
        return "Definitions"
    if word_count >= 5 and HAS_WARNING_KEYWORD(t):
        return "Warnings / Caveats"
    if HAS_HISTORICAL_KEYWORD(t):
        return "Historical / Empirical References"
    if re.search(r"\b(Figure|Table|Algorithm|Listing|Example)\s+[\d\-]+", text):
        return "Examples / Figures"
    if word_count >= 8:
        if HAS_EXAMPLE_KEYWORD(t):
            return "Examples / Figures"
        if re.search(r"\d+\.\d+", text) or re.search(r"\d+%", text) or re.search(r"\$\d+", text):
            return "Examples / Figures"
    if word_count <= 3:
        return "Transitional / Structural"
    if re.search(r"^#{1,6}\s+", stripped) or re.search(r"^---+\s*$", stripped):
        return "Transitional / Structural"
    if any(phrase in t for phrase in TRANSITIONAL_PHRASES):
        return "Transitional / Structural"
    if word_count >= 12:
        if re.search(r"\b(is a|are a|refers to|used to|involves|consists of|contains|provides|describes|represents|denotes|signifies)\b", t):
            return "Definitions"
        if re.search(r"\b(such as|for example|e\.g\.|i\.e\.|namely|specifically|in particular|consider the|suppose|assume that)\b", t):
            return "Examples / Figures"
        if re.search(r"\b(should|must|need to|important|note|beware|careful|avoid|ensure|verify|check that)\b", t):
            return "Warnings / Caveats"
        if re.search(r"\b(data|dataset|sample|observation|empirical|measurement|performance|result|finding)\b", t):
            return "Historical / Empirical References"
    return "Transitional / Structural"


def title_for_unit(path: Path, fallback: str) -> str:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    frontmatter, body = split_frontmatter(lines)
    title = parse_frontmatter(frontmatter).get("title")
    if title:
        return title
    for line in body[:50]:
        if line.startswith("#"):
            return re.sub(r"^#+\s*", "", line).strip() or fallback
    return fallback


def extract_blocks(unit: ExtractionUnit, slug: str) -> tuple[list[dict[str, Any]], list[str]]:
    path = Path(unit.chapter_path)
    failures: list[str] = []
    blocks: list[dict[str, Any]] = []
    seen_in_file: set[str] = set()
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for index, match, valid in iter_block_candidates(lines, slug):
        block_id = match["id"]
        line_no = index + 1
        if not valid:
            failures.append(f"wrong-slug or malformed block ID in {path}:{line_no}: {block_id}")
            continue
        if int(match["ch"]) != unit.chapter_num:
            failures.append(f"block ID chapter mismatch in {path}:{line_no}: {block_id} expected ch{unit.chapter_num:02d}")
        if block_id in seen_in_file:
            failures.append(f"duplicate block ID within unit {unit.unit_id}: {block_id}")
        seen_in_file.add(block_id)
        clean = block_text(lines, index, match)
        blocks.append({"block_id": block_id, "line": line_no, "text": clean, "category": classify(clean)})
    return blocks, failures


def render_source_index(slug: str, unit: ExtractionUnit, blocks: list[dict[str, Any]], title: str) -> str:
    by_category: dict[str, list[dict[str, Any]]] = {category: [] for category in CATEGORIES}
    for block in blocks:
        by_category[block["category"]].append(block)
    payload = {
        "schema_version": 1,
        "slug": slug,
        "unit_id": unit.unit_id,
        "chapter_file": unit.chapter_path,
        "title": title,
        "generated_at": utc_now(),
        "total_block_ids": len(blocks),
        "categories": {category: [b["block_id"] for b in by_category[category]] for category in CATEGORIES},
        "blocks": blocks,
    }
    path = Path(unit.chapter_path)
    lines = [
        f"# Source Index — {unit.unit_id} {title}",
        "",
        f"**Total block IDs indexed:** {len(blocks)}",
        f"**Unit ID:** `{unit.unit_id}`",
        f"**Source:** `{path.name}` ({len(path.read_text(encoding='utf-8', errors='replace').splitlines())} lines, {path.stat().st_size // 1024} KB)",
        "",
    ]
    for category in CATEGORIES:
        lines.extend([f"## {category}", ""])
        if by_category[category]:
            for block in by_category[category]:
                snippet = block["text"].replace("\n", " ")[:160]
                lines.append(f"- [{block['block_id']}] — {json.dumps(snippet, ensure_ascii=False)} (line {block['line']})")
        else:
            lines.append("- none")
        lines.append("")
    lines.extend(["<!-- source_index_json", json.dumps(payload, ensure_ascii=False, sort_keys=True), "-->"])
    return "\n".join(lines).rstrip() + "\n"


def parse_source_index(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    match = SOURCE_JSON_RE.search(text)
    if not match:
        raise ValueError(f"source_index_json comment missing in {path}")
    data = json.loads(match.group("json"))
    if not isinstance(data, dict):
        raise ValueError(f"source_index_json is not an object in {path}")
    return data


def validate_index(path: Path, unit: ExtractionUnit, chapter_blocks: list[dict[str, Any]]) -> dict[str, Any]:
    data = parse_source_index(path)
    blocks = data.get("blocks")
    if not isinstance(blocks, list):
        raise ValueError(f"source index blocks missing in {path}")
    chapter_ids = [b["block_id"] for b in chapter_blocks]
    indexed_ids = [b.get("block_id") for b in blocks if isinstance(b, dict)]
    failures: list[str] = []
    if Counter(chapter_ids) != Counter(indexed_ids):
        missing = sorted((Counter(chapter_ids) - Counter(indexed_ids)).elements())
        extra = sorted((Counter(indexed_ids) - Counter(chapter_ids)).elements())
        if missing:
            failures.append(f"missing indexed block IDs: {missing[:10]}")
        if extra:
            failures.append(f"extra indexed block IDs: {extra[:10]}")
    if len(indexed_ids) != len(set(indexed_ids)):
        failures.append("duplicate block IDs in source index")
    for block in blocks:
        category = block.get("category") if isinstance(block, dict) else None
        if category not in CATEGORIES:
            failures.append(f"invalid category for block {block!r}")
    if data.get("unit_id") != unit.unit_id:
        failures.append(f"unit_id mismatch: {data.get('unit_id')} != {unit.unit_id}")
    return {
        "valid": not failures,
        "failures": failures,
        "indexed_count": len(indexed_ids),
        "chapter_count": len(chapter_ids),
        "category_counts": {category: len(data.get("categories", {}).get(category, [])) for category in CATEGORIES},
    }


def source_index_path(wiki: Path, slug: str, unit: ExtractionUnit) -> Path:
    return wiki / "_meta" / "extractions" / slug / f"team-{unit.unit_id}" / "orchestrator-source-index.md"


def parse_args() -> argparse.Namespace:
    ap = pipeline_parser("Run Domain Library Phase 3.1 deterministic source-index gate")
    ap.add_argument("--slug", required=True)
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    wiki = args.wiki
    slug = validate_slug(args.slug)
    raw_root = wiki / "raw" / "papers" / slug
    chapters_dir = raw_root / "chapters"
    report_path = raw_root / "source-index-report.json"

    def work(run: PhaseRun) -> dict[str, Any]:
        if not chapters_dir.exists():
            raise FileNotFoundError(f"chapters directory not found: {chapters_dir}")
        units = discover_units(chapters_dir, slug)
        if not units:
            raise RuntimeError(f"no extraction units discovered in {chapters_dir}")

        all_failures: list[str] = []
        unit_reports: list[dict[str, Any]] = []
        all_ids: list[str] = []
        for unit in units:
            vision_log = wiki / "_meta" / "extractions" / slug / f"team-{unit.unit_id}" / "orchestrator-vision-enrichment.md"
            if not vision_log.exists() or vision_log.stat().st_size == 0:
                all_failures.append(f"{unit.unit_id}: missing Phase 3.0 vision enrichment log")
            blocks, failures = extract_blocks(unit, slug)
            if not blocks:
                failures.append(f"unit {unit.unit_id} has no block IDs")
            title = title_for_unit(Path(unit.chapter_path), unit.unit_id)
            out_path = source_index_path(wiki, slug, unit)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(render_source_index(slug, unit, blocks, title), encoding="utf-8")
            validation = validate_index(out_path, unit, blocks)
            failures.extend(validation["failures"])
            all_ids.extend(block["block_id"] for block in blocks)
            all_failures.extend(f"{unit.unit_id}: {failure}" for failure in failures)
            unit_reports.append(
                {
                    "unit_id": unit.unit_id,
                    "chapter_file": unit.chapter_path,
                    "source_index": rel(out_path, wiki),
                    "chapter_block_count": len(blocks),
                    "indexed_block_count": validation["indexed_count"],
                    "category_counts": validation["category_counts"],
                    "failures": failures,
                }
            )

        duplicates = sorted(block_id for block_id, count in Counter(all_ids).items() if count > 1)
        if duplicates:
            all_failures.append(f"duplicate block IDs across units: {duplicates[:10]}")
        report = run.report = {
            "status": "FAIL" if all_failures else "PASS",
            "slug": slug,
            "generated_at": utc_now(),
            "phase_3_0_gate": run.previous_gate,
            "unit_count": len(units),
            "total_block_ids": len(all_ids),
            "unique_block_ids": len(set(all_ids)),
            "units": unit_reports,
            "failures": all_failures,
        }
        write_json(report_path, report)
        if all_failures:
            raise RuntimeError("; ".join(all_failures[:10]))

        gate = run.passed(
            "3.1",
            {
                "report": rel(report_path, wiki),
                "phase_3_0_gate": run.previous_gate,
                "unit_count": len(units),
                "total_block_ids": len(all_ids),
                "unique_block_ids": len(set(all_ids)),
            },
        )
        return {
            "status": "PASS",
            "slug": slug,
            "phase_3_1_gate": gate,
            "report": rel(report_path, wiki),
            "unit_count": len(units),
            "total_block_ids": len(all_ids),
        }

    print(json.dumps(run_phase("3.1", wiki, slug, work, report_path=report_path), indent=2))


if __name__ == "__main__":
    main()
