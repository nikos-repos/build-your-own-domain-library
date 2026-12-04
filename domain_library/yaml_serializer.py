#!/usr/bin/env python3
"""
YAML Frontmatter Serializer
===========================
Post-processes sub-agent markdown output to ensure valid YAML frontmatter.
Parses the agent's output, extracts metadata, generates YAML via yaml.safe_dump(),
and reassembles the file. Eliminates quoting errors, colons-in-titles, and other
YAML gotchas.

Usage:
    domain-library run yaml_serializer \
        --input concepts/draft-page.md \
        --output concepts/final-page.md \
        --confidence 0.75 \
        --tier semantic
"""

import argparse
import re
from pathlib import Path
from domain_library.paths import default_wiki

from domain_library import common as pipeline_common

from domain_library.wiki_integrity import build_frontmatter, draft_title, split_page_frontmatter


def parse_agent_output(content: str) -> dict:
    """Parse a sub-agent's markdown output into structured components."""
    header, body = split_page_frontmatter(content)
    result = {
        "title": draft_title(header),
        "body_lines": [],
        "classification_predicates": [],
        "relations": [],
    }
    for line in body.split("\n"):
        stripped = line.strip()

        # Classification predicates (after frontmatter, before H1)
        if re.match(r'^- (conforms_to|has_status|in_domain|in_precinct)::', stripped):
            result["classification_predicates"].append(line)
            continue

        # Relations section
        if stripped.startswith('## Relations'):
            result["relations"].append(line)
            continue
        if result["relations"] and stripped.startswith('- '):
            result["relations"].append(line)
            continue
        if result["relations"] and not stripped.startswith('- ') and not stripped.startswith('#'):
            # Annotation line for previous relation
            if result["relations"]:
                result["relations"].append(line)
            continue

        # Regular body content
        result["body_lines"].append(line)

    return result


def reassemble_page(parsed: dict, frontmatter: str, classification_predicates: list = None) -> str:
    """Reassemble the full page with correct frontmatter."""
    parts = [frontmatter]

    if classification_predicates:
        parts.extend(classification_predicates)
        parts.append("\n")

    # Add body, filtering out any accidental duplicate frontmatter artifacts
    body_started = False
    for line in parsed["body_lines"]:
        stripped = line.strip()
        if not body_started and not stripped:
            continue
        if not body_started and stripped:
            body_started = True
        parts.append(line)

    # Ensure Relations section exists
    if parsed["relations"]:
        parts.append("\n")
        parts.extend(parsed["relations"])
    else:
        parts.append("\n## Relations\n\n")

    return '\n'.join(parts)


def process_file(input_path: Path, output_path: Path, confidence: float, tier: str, author: str, scope: str):
    """Main processing pipeline for a single file."""
    with open(input_path) as f:
        content = f.read()

    parsed = parse_agent_output(content)

    # Use extracted title or fallback to filename
    title = parsed["title"] or input_path.stem.replace('-', ' ').title()

    frontmatter = build_frontmatter(title, confidence, tier, author, scope)

    # Rebuild classification predicates if they were missing
    class_preds = parsed["classification_predicates"]
    if not class_preds:
        class_preds = [
            "- conforms_to::[[concept-form-contract]]\n",
            "- has_status::[[growing]]\n",
            f"- in_domain::[[{pipeline_common.load_domain_config(default_wiki())['tenant']}]]\n",
        ]

    final = reassemble_page(parsed, frontmatter, class_preds)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, 'w') as f:
        f.write(final)

    print(f"Serialized: {input_path} -> {output_path}")
    print(f"  Title: {title}")
    print(f"  Confidence: {confidence}")
    print(f"  Tier: {tier}")


def main():
    parser = argparse.ArgumentParser(description="YAML Frontmatter Serializer")
    parser.add_argument("--input", required=True, help="Input markdown file")
    parser.add_argument("--output", required=True, help="Output markdown file")
    parser.add_argument("--confidence", type=float, default=0.75, help="Confidence score (0.0-1.0)")
    parser.add_argument("--tier", default="semantic", choices=["working", "episodic", "semantic", "procedural"])
    parser.add_argument("--author", default="orchestrator")
    parser.add_argument("--scope", default="private", choices=["private", "shared"])
    args = parser.parse_args()

    process_file(Path(args.input), Path(args.output), args.confidence, args.tier, args.author, args.scope)


if __name__ == "__main__":
    main()
