#!/usr/bin/env python3
"""Wiki link/embed integrity checker for the Domain Library vault.

Validates that every block embed `![[target#^anchor]]` and block link
`[[target#^anchor]]` resolves: the target must name exactly one note in the
vault and that note must contain the `^anchor`. Also detects the malformed
forms that previous pipeline generations produced:

- bracket-literal anchors copied from prompt templates: `![[source#^[id]]]`
- anchor-less block-id "note" links: `![[<slug>-chNN-NNNN]]`

Used as a library by library_phase5_pages.py / library_phase34_verify.py /
library_audit.py, and as a CLI for whole-wiki reports.

Resolution semantics (conservative subset of Obsidian's):
- Targets containing `/` resolve by exact vault path or unique path suffix.
- Bare targets resolve by unique basename.
- Chapter targets must match the vault path without `.md`. Other notes may
  use a bare name or a unique suffix (`suffix_match`).

Statuses: ok | suffix_match | noncanonical_target | target_missing |
target_ambiguous | anchor_missing | malformed_bracket_anchor | malformed_anchorless_id
"""
from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterator
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from domain_library.chapter_format import iter_block_definitions
from domain_library.common import pipeline_parser, write_json

_EVIDENCE_ID = r"[a-z0-9-]+-ch\d+-\d+"
_EVIDENCE_ID_RE = re.compile(_EVIDENCE_ID)
_CITATION_RE = re.compile(rf"\^({_EVIDENCE_ID})")
# Starts at the literal `[[` so the regex engine can jump between candidates; _block_links takes a
# `!` right before it as the embed marker (a link ends in `]]`, so that `!` is never inside one).
_BLOCK_LINK_RE = re.compile(
    rf"\[\[(?:(?P<target>[^\]\[#|\r\n]+)#\^"
    rf"(?:(?P<anchor>[A-Za-z0-9-]+)(?:\|(?P<alias>[^\]\r\n]*))?\]\]"
    rf"|\[(?P<bracket>[A-Za-z0-9-]+)\]{{2,4}})|(?P<anchorless>{_EVIDENCE_ID})\]\])"
)
_SHORT_ANCHOR_RE = re.compile(r"-(ch\d+-\d+)$")
OBSIDIAN_EMBED_OPEN_RE = re.compile(r"!\[\[")
OBSIDIAN_LINK_RE = re.compile(r"!?\[\[[^\]\n]+\]\]")
OBSIDIAN_BLOCK_ANCHOR_RE = re.compile(r"\^[a-z0-9-]+")
_OBSIDIAN_BLOCK_DEFINITION_RE = re.compile(r"(?<!\S)\^([A-Za-z0-9-]+)[ \t]*$", re.MULTILINE)
_FORMAT_TOKEN_RE = re.compile(r"DLOBSIDIANTOKEN\d{8}X")
# Line starts of blocks that can run past a blank line and a heading: fenced code and HTML blocks.
_CROSS_SECTION_RE = re.compile(r"^ {0,3}(?:```|~~~|<)", re.MULTILINE)

_FRONTMATTER_OPEN = re.compile(r"\A---[ \t]*\r?\n")
_FRONTMATTER_CLOSE = re.compile(r"^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE)
_PAGE_KEYS = ("title", "created", "updated", "confidence", "last_reinforced", "tier", "quality", "quality_notes", "scope", "author")
REQUIRED_SECTIONS = ("Author's Words", "Source-grounded definition", "Specific Example", "Relations", "Evidence index")
MIN_CONCEPT_LINES = 80
MIN_BLOCK_EMBEDS = 2
MIN_AUTHOR_QUOTES = 2

SKIP_TOP_LEVEL = {"_legacy"}

DEAD_STATUSES = {
    "target_missing",
    "target_ambiguous",
    "noncanonical_target",
    "anchor_missing",
    "malformed_bracket_anchor",
    "malformed_anchorless_id",
}


class BlockLink(NamedTuple):
    raw: str
    start: int
    end: int
    target: str
    anchor: str
    embed: bool
    alias: str | None
    malformation: str = ""

    @property
    def is_evidence(self) -> bool:
        return _EVIDENCE_ID_RE.fullmatch(self.anchor) is not None


def iter_block_links(text: str, *, include_legacy: bool = False) -> Iterator[BlockLink]:
    """Read evidence links in source order, separating aliases from anchors.

    @cc [label:product] page-evidence-links
    Embeds and links use the same target and anchor grammar. Aliases never
    change the anchor. The repair path may also inspect legacy bracketed and
    anchorless forms; these are never accepted as valid evidence links.
    """
    links = _block_links(text)
    return iter(links) if include_legacy else (link for link in links if not link.malformation)


# Validators and the audit re-read each page several times; links are immutable, so equal texts share one parse.
# Sized to hold one pass of a check over a library's pages.
@lru_cache(maxsize=1024)
def _block_links(text: str) -> tuple[BlockLink, ...]:
    links = []
    for match in _BLOCK_LINK_RE.finditer(text):
        start, end = match.span()
        embed = start > 0 and text[start - 1] == "!"
        if embed:
            start -= 1
        malformation = ""
        target = (match["target"] or "").strip()
        if match["bracket"]:
            anchor = match["bracket"]
            malformation = "malformed_bracket_anchor"
        elif match["anchorless"]:
            target = anchor = match["anchorless"]
            malformation = "malformed_anchorless_id"
        else:
            anchor = match["anchor"]
        links.append(BlockLink(text[start:end], start, end, target, anchor, embed, match["alias"], malformation))
    return tuple(links)


def render_block_link(target: str, anchor: str, *, embed: bool = False, alias: str | None = None) -> str:
    bang = "!" if embed else ""
    suffix = f"|{alias}" if alias is not None else ""
    return f"{bang}[[{target}#^{anchor}{suffix}]]"


def short_anchor(anchor: str) -> str:
    match = _SHORT_ANCHOR_RE.search(anchor)
    return match[1] if match else anchor


def cited_block_ids(text: str) -> list[str]:
    """Chapter-like citations, including bare caret references checked by Phase 5."""
    ids = []
    cursor = 0
    for link in iter_block_links(text, include_legacy=True):
        ids.extend(_CITATION_RE.findall(text, cursor, link.start))
        if link.is_evidence:
            ids.append(link.anchor)
        cursor = link.end
    ids.extend(_CITATION_RE.findall(text, cursor))
    return ids


def iter_evidence_links(text: str) -> Iterator[BlockLink]:
    return (link for link in iter_block_links(text) if link.is_evidence)


def block_embeds(text: str) -> list[str]:
    return [link.anchor for link in iter_evidence_links(text) if link.embed]


def link_targets(text: str) -> Iterator[str]:
    """Note or file target of every Obsidian link and embed, without its heading/block anchor or alias."""
    for match in OBSIDIAN_LINK_RE.finditer(text):
        target = match[0].lstrip("!")[2:-2].split("|", 1)[0].split("#", 1)[0].strip()
        if target:
            yield target


def split_page_frontmatter(text: str) -> tuple[str | None, str]:
    """Split only an opening YAML block with a closing delimiter on its own line."""
    if opening := _FRONTMATTER_OPEN.match(text):
        if closing := _FRONTMATTER_CLOSE.search(text, opening.end()):
            return text[opening.end():closing.start()], text[closing.end():]
    return None, text


def parse_frontmatter(text: str) -> dict[str, Any]:
    import yaml

    header, _ = split_page_frontmatter(text)
    if header is None:
        if _FRONTMATTER_OPEN.match(text):
            raise ValueError("malformed YAML frontmatter")
        raise ValueError("missing YAML frontmatter")
    try:
        data = yaml.safe_load(header)
    except yaml.YAMLError as exc:
        raise ValueError(str(exc)) from exc
    if not isinstance(data, dict):
        raise ValueError("YAML frontmatter did not parse to object")
    return data


def frontmatter_key_issues(data: dict[str, Any]) -> list[str]:
    order = list(data)[:len(_PAGE_KEYS)]
    issues = [] if tuple(order) == _PAGE_KEYS else [f"frontmatter key order mismatch: {order}"]
    issues.extend(f"frontmatter missing {key}" for key in _PAGE_KEYS if key not in data)
    return issues


def _title_line(header: str | None) -> str:
    return next((line for line in header.splitlines() if line.startswith("title:")), "") if header else ""


def draft_title(header: str | None) -> str:
    """Salvage a raw title scalar even when a legacy draft is not valid YAML."""
    return _title_line(header).partition(":")[2].strip().strip('"').strip("'")


def unquoted_title_line(text: str) -> str:
    header, _ = split_page_frontmatter(text)
    line = _title_line(header)
    return line if not line.partition(":")[2].lstrip().startswith(('"', "'")) else ""


def build_frontmatter(
    title: str,
    confidence: float,
    tier: str,
    author: str = "orchestrator",
    scope: str = "private",
    quality: float = 0.75,
    quality_notes: str = "source-grounded extraction page generated from validated team presentations",
) -> str:
    import yaml

    title = title.strip()
    today = datetime.now().strftime("%Y-%m-%d")
    fields = {
        "created": today,
        "updated": today,
        "confidence": float(confidence),
        "last_reinforced": today,
        "tier": tier,
        "quality": float(quality),
        "quality_notes": quality_notes,
        "scope": scope,
        "author": author,
    }
    rest = yaml.safe_dump(fields, default_flow_style=False, sort_keys=False, allow_unicode=True)
    # Titles are always quoted, even where YAML permits a bare scalar.
    return f"---\ntitle: {json.dumps(title, ensure_ascii=False)}\n{rest}---\n"


def page_sections(text: str) -> dict[str, str]:
    _, body = split_page_frontmatter(text)
    parts = re.split(r"^##[ \t]+(.+)$", body, flags=re.MULTILINE)
    sections = {}
    for index in range(1, len(parts), 2):
        sections.setdefault(parts[index].strip(), parts[index + 1].strip())
    return sections


def author_quote_count(text: str) -> int:
    return sum(
        1 for line in text.splitlines()
        if (quote := line.strip()).startswith(">") and "![[" not in quote and len(quote) >= 20
    )


def page_depth(text: str, sections: dict[str, str]) -> tuple[int, int, int]:
    """Measure physical lines, evidence embeds, and quotes in Author's Words."""
    return (
        len(text.splitlines()),
        len(block_embeds(text)),
        author_quote_count(sections.get("Author's Words", "")),
    )


def depth_issues(line_count: int, embed_count: int, quote_count: int) -> list[str]:
    issues = []
    if line_count < MIN_CONCEPT_LINES:
        issues.append(f"page has {line_count} lines; minimum is {MIN_CONCEPT_LINES}")
    if embed_count < MIN_BLOCK_EMBEDS:
        issues.append(f"page has {embed_count} block embeds; minimum is {MIN_BLOCK_EMBEDS}")
    if quote_count < MIN_AUTHOR_QUOTES:
        issues.append(f"Author's Words has {quote_count} substantial quote lines; minimum is {MIN_AUTHOR_QUOTES}")
    return issues


def provenance_issues(text: str) -> list[str]:
    issues = []
    if "derived_from::" in text:
        issues.append("uses forbidden derived_from:: predicate")
    if "extracted_from::" not in text:
        issues.append("missing extracted_from:: provenance")
    return issues


def page_pieces(page: str) -> list[str]:
    """The page cut before each `## ` heading that follows a blank line and ends no front matter,
    or the whole page.

    @cc [label:product] page-pieces-format-alone
    Formatting each piece and joining them with join_pieces gives the bytes formatting the whole
    page gives: such a heading closes every open block. A page with a fence or HTML block start,
    a `]:` (link and footnote definitions bind links on the whole page) or token-shaped text stays
    one piece. Front matter (a first line of 3+ dashes) is never cut before a line of only dashes
    at least as long, a close mdformat-frontmatter also accepts, so its block ends no later; with
    no such line the page stays one piece.
    """
    if _CROSS_SECTION_RE.search(page) or "]:" in page or _FORMAT_TOKEN_RE.search(page):
        return [page]
    lines = page.split("\n")
    floor = 0
    if page.startswith("---"):
        opener = len(lines[0]) - len(lines[0].lstrip("-"))
        floor = next((index for index in range(1, len(lines)) if len(lines[index]) >= opener and not lines[index].strip("-")), len(lines))
    starts = [0, *(index for index in range(floor + 1, len(lines)) if lines[index].startswith("## ") and not lines[index - 1])]
    return ["\n".join(lines[start:end]) for start, end in zip(starts, [*starts[1:], len(lines)])]


def preload_formatter() -> None:
    """Import mdformat and let it build its parser and renderer caches now, so worker processes
    forked afterwards inherit them instead of each paying ~45 ms. Output never depends on it."""
    import mdformat

    mdformat.text("---\nt: x\n---\n\n# T\n\n## S\n\n- a *b* `c` [d](e)\n\n> f\n\n1. g\n", extensions={"frontmatter"})


def format_piece(text: str) -> str:
    """mdformat a page or page piece while preserving Obsidian syntax mdformat does not parse."""
    import mdformat

    originals: dict[str, str] = {}

    def protect(match: re.Match[str]) -> str:
        token = f"DLOBSIDIANTOKEN{len(originals):08d}X"
        originals[token] = match[0]
        return token

    protected = OBSIDIAN_LINK_RE.sub(protect, text)
    protected = OBSIDIAN_BLOCK_ANCHOR_RE.sub(protect, protected)
    formatted = mdformat.text(protected, extensions={"frontmatter"})
    if _FORMAT_TOKEN_RE.search(text):
        # Token-shaped text in the page itself, even inside a link, is rewritten by every later token;
        # keep that ordered restore byte for byte.
        for token, original in originals.items():
            formatted = formatted.replace(token, original)
        return formatted
    # No original can hold a token, so one pass over the text restores the same bytes.
    return _FORMAT_TOKEN_RE.sub(lambda match: originals[match[0]], formatted)


def join_pieces(formatted: list[str]) -> str:
    """A page from its formatted pieces, separated as mdformat separates top-level blocks."""
    body = "\n\n".join(piece.removesuffix("\n") for piece in formatted if piece)
    return f"{body}\n" if body else ""


def check_formatted(page: str, formatted: str) -> None:
    """Refuse a formatted page whose Obsidian embeds or block anchors changed in number."""
    before = (len(OBSIDIAN_EMBED_OPEN_RE.findall(page)), len(OBSIDIAN_BLOCK_ANCHOR_RE.findall(page)))
    after = (len(OBSIDIAN_EMBED_OPEN_RE.findall(formatted)), len(OBSIDIAN_BLOCK_ANCHOR_RE.findall(formatted)))
    if after != before:
        raise RuntimeError(f"mdformat changed Obsidian constructs: embeds {before[0]}->{after[0]}, block anchors {before[1]}->{after[1]}")


def format_page(page: str) -> str:
    """Format a page while preserving Obsidian syntax mdformat does not parse."""
    formatted = join_pieces([format_piece(piece) for piece in page_pieces(page)])
    check_formatted(page, formatted)
    return formatted


class VaultIndex:
    def __init__(self, wiki: Path) -> None:
        self.wiki = wiki
        self.by_stem: dict[str, list[Path]] = {}
        self._anchor_cache: dict[Path, set[str]] = {}
        self._anchor_owner_cache: dict[str, list[Path]] | None = None
        self._link_facts_cache: dict[Path, tuple[str, bool]] = {}

    def is_chapter(self, path: Path) -> bool:
        return path.parent.name == "chapters" and path.parent.parent.parent == self.wiki / "raw" / "papers"

    def link_facts(self, path: Path) -> tuple[str, bool]:
        """(vault_ref, is_chapter) of a resolved link target, memoized: a page's links land on a few chapter files."""
        facts = self._link_facts_cache.get(path)
        if facts is None:
            facts = self._link_facts_cache[path] = (vault_ref(path, self.wiki), self.is_chapter(path))
        return facts

    def anchors(self, path: Path) -> set[str]:
        if path not in self._anchor_cache:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            if self.is_chapter(path):
                anchors = {match["id"] for match in iter_block_definitions(text)}
                # Ordinary Obsidian IDs do not use the chapter evidence grammar.
                anchors.update(
                    match[1] for match in _OBSIDIAN_BLOCK_DEFINITION_RE.finditer(text)
                    if not _EVIDENCE_ID_RE.fullmatch(match[1])
                )
                self._anchor_cache[path] = anchors
            else:
                self._anchor_cache[path] = set(re.findall(r"\^([A-Za-z0-9-]+)(?=\s|$)", text))
        return self._anchor_cache[path]

    def anchor_owners(self, anchor: str, under: Path | None = None) -> list[Path]:
        """All vault files containing ^anchor (optionally restricted to a subtree)."""
        if self._anchor_owner_cache is None:
            self._anchor_owner_cache = {}
            for paths in self.by_stem.values():
                for p in paths:
                    for a in self.anchors(p):
                        self._anchor_owner_cache.setdefault(a, []).append(p)
        owners = self._anchor_owner_cache.get(anchor, [])
        if under is not None:
            owners = [p for p in owners if under in p.parents or p == under]
        return owners


def build_vault_index(wiki: Path) -> VaultIndex:
    index = VaultIndex(wiki=wiki.resolve())
    for p in index.wiki.rglob("*.md"):
        rel_parts = p.relative_to(index.wiki).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        if rel_parts and rel_parts[0] in SKIP_TOP_LEVEL:
            continue
        if "_legacy" in rel_parts:
            continue
        index.by_stem.setdefault(p.stem, []).append(p)
    return index


def vault_ref(path: Path, wiki: Path) -> str:
    """Canonical wikilink target for a vault file (vault-absolute, no .md)."""
    rel = path.resolve().relative_to(wiki.resolve())
    return str(rel).replace("\\", "/")[: -len(".md")] if str(rel).endswith(".md") else str(rel).replace("\\", "/")


def resolve_target(index: VaultIndex, target: str) -> tuple[str, Path | None]:
    """Resolve a wikilink target. Returns (status, path); status in
    ok | suffix_match | target_missing | target_ambiguous."""
    name = target.strip()
    if name.endswith(".md"):
        name = name[: -len(".md")]
    note = Path(name)
    if note.is_absolute() or ".." in note.parts:
        return "target_missing", None
    matches = index.by_stem.get(note.name, [])
    if "/" in name:
        exact = index.wiki / (name + ".md")
        if exact.is_file():
            return "ok", exact
        matches = [p for p in matches if p.as_posix().endswith(f"/{name}.md")]
        if len(matches) == 1:
            return "suffix_match", matches[0]
        return ("target_ambiguous", None) if matches else ("target_missing", None)
    if len(matches) == 1:
        return "ok", matches[0]
    if len(matches) > 1:
        return "target_ambiguous", None
    return "target_missing", None


def check_text(index: VaultIndex, text: str) -> list[dict]:
    """All block-link findings in a markdown text.

    @cc [label:product] canonical-chapter-link-target
    Chapter block links and embeds must target the vault-relative chapter
    path without .md, even if a short target resolves uniquely.
    """
    findings: list[dict] = []
    # A page repeats a few targets across hundreds of links; nothing is written while one text is checked.
    targets: dict[str, tuple[str, Path | None]] = {}
    for link in iter_block_links(text, include_legacy=True):
        path = None
        resolved = ""
        status = link.malformation
        if not status:
            if link.target not in targets:
                targets[link.target] = resolve_target(index, link.target)
            status, path = targets[link.target]
            if path is not None:
                resolved, chapter = index.link_facts(path)
                if chapter and link.target != resolved:
                    status = "noncanonical_target"
                elif link.anchor not in index.anchors(path):
                    status = "anchor_missing"
        findings.append(
            {
                "raw": link.raw,
                "embed": link.embed,
                "target": link.target,
                "anchor": link.anchor,
                "status": status,
                "resolved_path": resolved,
            }
        )
    return findings


def check_files(index: VaultIndex, files: list[Path]) -> dict:
    rows = []
    totals: dict[str, int] = {}
    for f in sorted(files):
        text = f.read_text(encoding="utf-8", errors="replace")
        findings = check_text(index, text)
        dead = [x for x in findings if x["status"] in DEAD_STATUSES]
        for x in findings:
            totals[x["status"]] = totals.get(x["status"], 0) + 1
        rows.append(
            {
                "file": str(f.resolve().relative_to(index.wiki)),
                "links_checked": len(findings),
                "dead": len(dead),
                "dead_findings": dead,
            }
        )
    return {
        "wiki": str(index.wiki),
        "files_checked": len(rows),
        "files_with_dead_links": sum(1 for r in rows if r["dead"]),
        "links_checked": sum(r["links_checked"] for r in rows),
        "dead_links": sum(r["dead"] for r in rows),
        "status_totals": dict(sorted(totals.items())),
        "files": rows,
    }


def main() -> None:
    ap = pipeline_parser("Check block embed/link integrity across the wiki")
    ap.add_argument("--pages", nargs="*", default=["concepts/*.md"], help="Globs relative to wiki root")
    ap.add_argument("--json-out", help="Write full JSON report here")
    ap.add_argument("--fail-on-dead", action="store_true", help="Exit 2 if any dead link is found")
    args = ap.parse_args()

    wiki = args.wiki
    index = build_vault_index(wiki)
    files: list[Path] = []
    for pattern in args.pages:
        files.extend(p for p in wiki.glob(pattern) if p.suffix == ".md")
    if not files:
        raise SystemExit(f"no files matched {args.pages} under {wiki}")

    report = check_files(index, files)
    if args.json_out:
        out = Path(args.json_out)
        write_json(out, report)
    summary = {k: report[k] for k in ("files_checked", "files_with_dead_links", "links_checked", "dead_links", "status_totals")}
    print(json.dumps(summary, indent=2))
    if args.fail_on_dead and report["dead_links"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
