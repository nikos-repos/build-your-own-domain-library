"""Source intake, OCR, and sidecar contracts."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from domain_library.paths import default_wiki
from domain_library.resolve_ocr_output import resolve

from tests.fixtures import run


def test_resolver_api_layout(tmp: Path) -> None:
    root = tmp / "wiki" / "raw" / "papers" / "book-1" / "glmocr_output" / "run1"
    (root / "imgs").mkdir(parents=True)
    (root / "run1.json").write_text(json.dumps([{"image_path": "imgs/a.jpg"}]), encoding="utf-8")
    (root / "run1.md").write_text("hello ![](imgs/a.jpg)", encoding="utf-8")
    (root / "imgs" / "a.jpg").write_bytes(b"x")
    legacy = resolve("book-1", tmp / "wiki")
    assert legacy["engine"] == "glm-ocr-api"
    assert legacy["json_path"].endswith("run1.json")
    assert legacy["images_dir"].endswith("imgs")

    hybrid = tmp / "wiki" / "raw" / "papers" / "book-mixed" / "glmocr_output"
    (hybrid / "imgs").mkdir(parents=True)
    (hybrid / "imgs" / "crop.png").write_bytes(b"x")
    (hybrid / "combined.json").write_text(
        json.dumps(
            {
                "ok": True,
                "engine": "firecrawl-pdf-inspector",
                "fallback_engine": "glm-ocr-api",
                "pages": [
                    {"page": 1, "engine": "firecrawl-pdf-inspector", "status": "accepted"},
                    {"page": 2, "engine": "glm-ocr-api", "status": "fallback"},
                ],
                "layout_details": [
                    [{"label": "text", "content": "native text", "index": 0}],
                    [{"label": "image", "image_path": "imgs/crop.png", "index": 0}],
                ],
            }
        ),
        encoding="utf-8",
    )
    (hybrid / "book.md").write_text("native text\n\n![](imgs/crop.png)\n", encoding="utf-8")
    resolved = resolve("book-mixed", tmp / "wiki")
    assert resolved["engine"] == "firecrawl-pdf-inspector"
    assert resolved["json_path"].endswith("glmocr_output/combined.json")
    assert resolved["images_dir"].endswith("glmocr_output/imgs")

def test_resolver_detects_remote_crop_urls(tmp: Path) -> None:
    root = tmp / "wiki" / "raw" / "papers" / "book-remote" / "glmocr_output"
    root.mkdir(parents=True)
    crop_url = "https://maas-watermark.example/ocr%2Fcrop%2Fabc/crop_1.png?token=x"
    (root / "combined.json").write_text(
        json.dumps(
            {
                "ok": True,
                "text": f"<img src='{crop_url}'/>",
                "layout_details": [[{"label": "image", "content": crop_url, "index": 0}]],
            }
        ),
        encoding="utf-8",
    )
    (root / "book.md").write_text("remote image", encoding="utf-8")
    out = resolve("book-remote", tmp / "wiki")
    assert out["has_image_refs"] is True
    assert out["images_dir_required"] is True
    assert out["images_dir"] == ""


def test_fidelity_requires_local_images(tmp: Path) -> None:
    hybrid_json = tmp / "hybrid.json"
    hybrid_output = tmp / "hybrid.md"
    hybrid_json.write_text(
        json.dumps(
            {
                "ok": True,
                "engine": "firecrawl-pdf-inspector",
                "fallback_engine": "glm-ocr-api",
                "pages": [
                    {"page": 1, "engine": "firecrawl-pdf-inspector", "status": "accepted"},
                    {"page": 2, "engine": "glm-ocr-api", "status": "fallback"},
                ],
                "layout_details": [
                    [{"label": "text", "native_label": "firecrawl_pdf_inspector", "index": 0, "content": "native text"}],
                    [{"label": "text", "native_label": "text", "index": 0, "content": "fallback text"}],
                ],
            }
        ),
        encoding="utf-8",
    )
    hybrid = run(
        [
            sys.executable,
            "-m", "domain_library.fidelity_reconstructor",
            "--slug",
            "book-mixed",
            "--input",
            str(hybrid_json),
            "--output",
            str(hybrid_output),
        ]
    )
    assert hybrid.returncode == 0, hybrid.stderr + hybrid.stdout
    header = hybrid_output.read_text(encoding="utf-8")
    assert "<!-- engine: firecrawl-pdf-inspector -->" in header
    assert "<!-- fallback_engine: glm-ocr-api -->" in header
    assert "<!-- page_engines: firecrawl-pdf-inspector=1, glm-ocr-api=1 -->" in header

    input_json = tmp / "ocr.json"
    stats_json = tmp / "stats.json"
    input_json.write_text(
        json.dumps(
            {
                "ok": True,
                "text": "image page",
                "layout_details": [[{"label": "image", "native_label": "chart", "index": 0, "content": ""}]],
            }
        ),
        encoding="utf-8",
    )
    proc = run(
        [
            sys.executable,
            "-m", "domain_library.fidelity_reconstructor",
            "--slug",
            "book-missing-image",
            "--input",
            str(input_json),
            "--output",
            str(tmp / "book_fidelity.md"),
            "--require-images",
            "--stats-json",
            str(stats_json),
        ]
    )
    assert proc.returncode != 0, proc.stdout
    stats = json.loads(stats_json.read_text(encoding="utf-8"))
    assert stats["gate_status"] == "FAIL"
    assert stats["images_missing"] == 1

    slug = "book-local-image"
    glmocr_output = tmp / "wiki" / "raw" / "papers" / slug / "glmocr_output"
    images_dir = glmocr_output / "imgs"
    images_dir.mkdir(parents=True)
    (images_dir / "crop.png").write_bytes(b"crop")
    combined_json = glmocr_output / "combined.json"
    output = glmocr_output.parent / "book_fidelity.md"
    combined_json.write_text(
        json.dumps(
            {
                "ok": True,
                "layout_details": [
                    [{"label": "image", "native_label": "chart", "image_path": "imgs/crop.png", "index": 0}]
                ],
            }
        ),
        encoding="utf-8",
    )
    local_image = run(
        [
            sys.executable,
            "-m", "domain_library.fidelity_reconstructor",
            "--slug",
            slug,
            "--input",
            str(combined_json),
            "--output",
            str(output),
            "--images-dir",
            str(images_dir),
            "--require-images",
        ]
    )
    assert local_image.returncode == 0, local_image.stderr + local_image.stdout
    emitted_url = "glmocr_output/imgs/crop.png"
    assert f"![Chart]({emitted_url})" in output.read_text(encoding="utf-8")
    assert (output.parent / emitted_url).is_file()


def test_websec_rejects_unsafe_urls_redirects_and_oversized_responses(tmp: Path) -> None:
    from urllib.request import Request

    from domain_library import websec

    assert websec.validate_url("http://example.com") == "http://example.com"
    assert websec.validate_url("https://example.com") == "https://example.com"
    for url in ("file:///etc/passwd", "ftp://example.com/file", "data:text/plain,nope", "//example.com"):
        try:
            websec.validate_url(url)
        except ValueError:
            pass
        else:
            raise AssertionError(f"accepted unsafe URL: {url}")
    try:
        websec._NoFileRedirectHandler().redirect_request(Request("https://example.com"), None, 302, "Found", {}, "file:///etc/passwd")
    except ValueError:
        pass
    else:
        raise AssertionError("accepted file redirect")

    class Response:
        status = code = 200

        def __init__(self) -> None:
            self.chunks = iter([b"x" * 65_537, b""])

        def __enter__(self) -> "Response":
            return self

        def __exit__(self, *_: object) -> bool:
            return False

        def read(self, _: int) -> bytes:
            return next(self.chunks)

    class Opener:
        def open(self, *_: object, **__: object) -> Response:
            return Response()

    original_opener = websec._build_opener
    websec._build_opener = lambda: Opener()  # type: ignore[assignment]
    try:
        try:
            websec.safe_fetch("https://example.com/oversized", max_bytes=65_536)
        except OSError:
            pass
        else:
            raise AssertionError("accepted oversized response")
    finally:
        websec._build_opener = original_opener


def test_library_add_detects_arxiv_and_escapes_yaml(tmp: Path) -> None:
    from domain_library import library_add
    import yaml

    url = "https://arxiv.org/abs/1706.03762"
    assert library_add.detect_url_type(url) == "arxiv"
    assert library_add.arxiv_pdf_url(url) == "https://arxiv.org/pdf/1706.03762.pdf"
    injected = 'Hostile"\nmode: INJECTED\t\u2028'
    frontmatter = f'---\ntitle: "{library_add._yaml_str(injected)}"\n---\n'
    parsed = yaml.safe_load(frontmatter.removeprefix("---\n").removesuffix("---\n"))
    assert parsed == {"title": injected}


def test_parser_selection_and_preflight_contract(tmp: Path) -> None:
    root = default_wiki()
    from domain_library import cli as library
    from unittest.mock import patch

    assert library.parser().parse_args(["doctor"]).parser == "firecrawl-pdf-inspector"
    assert library.parser().parse_args(["doctor", "--parser", "glm-ocr"]).parser == "glm-ocr"
    assert library.parser().parse_args(["start", "--pdf", "book.pdf", "--slug", "book"]).parser == "firecrawl-pdf-inspector"
    assert library.parser().parse_args(["start", "--pdf", "book.pdf", "--slug", "book", "--parser", "glm-ocr"]).parser == "glm-ocr"
    with patch.object(library, "run", return_value=0) as forwarded:
        assert library.start(
            argparse.Namespace(pdf="book.pdf", slug="book", parser="glm-ocr", title="Title", author="Author")
        ) == 0
    forwarded_parts = forwarded.call_args.args
    parser_index = forwarded_parts.index("--parser")
    assert forwarded_parts[parser_index : parser_index + 2] == ("--parser", "glm-ocr")

    with patch.object(library, "env_value", side_effect=AssertionError("--no-secrets must bypass ZHIPU_API_KEY")):
        assert library.doctor(argparse.Namespace(no_secrets=True, parser="glm-ocr")) == 0
        assert library.doctor(argparse.Namespace(no_secrets=True, parser="firecrawl-pdf-inspector")) == 0
    for checked_parser in ("glm-ocr", "firecrawl-pdf-inspector"):
        with patch.object(library, "env_value", return_value=""):
            assert library.doctor(argparse.Namespace(no_secrets=False, parser=checked_parser)) == 2
        with patch.object(library, "env_value", return_value="real-key"):
            assert library.doctor(argparse.Namespace(no_secrets=False, parser=checked_parser)) == 0

    from domain_library import library_phase1_ocr as phase1

    with patch.object(
        sys,
        "argv",
        ["library_phase1_ocr", "--slug", "book", "--pdf", "book.pdf"],
    ):
        assert phase1.parse_args().parser == "firecrawl-pdf-inspector"
    with patch.object(
        sys,
        "argv",
        [
            "library_phase1_ocr",
            "--slug",
            "book",
            "--pdf",
            "book.pdf",
            "--parser",
            "glm-ocr",
        ],
    ):
        assert phase1.parse_args().parser == "glm-ocr"

    rejected = run(
        [
            sys.executable,
            "-m",
            "domain_library.library_phase1_ocr",
            "--wiki",
            str(tmp / "early-reject"),
            "--slug",
            "book",
            "--pdf",
            str(tmp / "missing.pdf"),
            "--parser",
            "invalid",
        ],
        cwd=root,
    )
    assert rejected.returncode == 2
    assert not (tmp / "early-reject" / "raw").exists()
    assert not (tmp / "early-reject" / "_meta" / "extractions").exists()


def test_source_hash_collision_rejected(tmp: Path) -> None:
    from domain_library import library_phase1_ocr as phase1
    raw = tmp / "raw"
    raw.mkdir()
    (raw / "source-manifest.json").write_text(json.dumps({"sha256": "a" * 64}), encoding="utf-8")
    try:
        phase1.enforce_source_identity(raw, "same-slug", "b" * 64)
    except RuntimeError as exc:
        assert "different PDF" in str(exc)
    else:
        raise AssertionError("source hash collision accepted")


def test_phase1_chunking_and_resume_contract(tmp: Path) -> None:
    from domain_library import library_phase1_ocr as phase1
    from pypdf import PdfReader, PdfWriter

    source = tmp / "source.pdf"
    writer = PdfWriter()
    for page in range(1, 6):
        writer.add_blank_page(width=70 + page, height=72)
    with source.open("wb") as fh:
        writer.write(fh)
    phase1.PdfReader = PdfReader
    phase1.PdfWriter = PdfWriter

    chunks_dir = tmp / "chunks"
    first = phase1.make_chunks(PdfReader(source), chunks_dir, max_pages=2, max_bytes=1024 * 1024)
    hashes = [phase1.file_identity(row[3])[0] for row in first]
    second = phase1.make_chunks(PdfReader(source), chunks_dir, max_pages=2, max_bytes=1024 * 1024)
    assert [(row[1], row[2]) for row in second] == [(1, 2), (3, 4), (5, 5)]
    assert [phase1.file_identity(row[3])[0] for row in second] == hashes

    result = tmp / "chunk.json"
    result.write_text(json.dumps({"ok": True, "text": "x" * 120}), encoding="utf-8")
    assert phase1.valid_ocr_result(result)
    result.write_text(json.dumps({"ok": False, "text": "x" * 120}), encoding="utf-8")
    assert not phase1.valid_ocr_result(result)

    fallback = phase1.make_fallback_chunks(PdfReader(source), tmp / "fallback-chunks", [2, 3, 4], 100, 1024 * 1024)
    assert [(row["start_page"], row["end_page"], row["source_pages"]) for row in fallback] == [(2, 4, [2, 3, 4])]
    for bad_pages in ([2, 2], [0], [6]):
        try:
            phase1.make_fallback_chunks(PdfReader(source), tmp / "bad-fallback-chunks", bad_pages, 100, 1024 * 1024)
        except ValueError:
            pass
        else:
            raise AssertionError(f"invalid fallback pages accepted: {bad_pages}")



SIDECAR_INSPECTION_JSON = """
{
  "schema_version": 1,
  "pdf_inspector_revision": "20f24d1f8d4ade4f76224ef7c930c83f4423390a",
  "lopdf_revision": "7a05512d831415b1f2b1ce522391d6beab8a1284",
  "scan_strategy": "full",
  "page_count": 4,
  "pages_sampled": 4,
  "pages": [
    {"page": 0, "markdown": "# Native page", "needs_ocr": false, "routing_causes": []},
    {"page": 1, "markdown": "", "needs_ocr": true, "routing_causes": ["full_scan_detection", "page_quality", "image_xobject"]},
    {"page": 2, "markdown": "| Col A | Col B |\\n| --- | --- |\\n| One | Two |", "needs_ocr": false, "routing_causes": []},
    {"page": 3, "markdown": "| First | Last |\\n| AdaLovelace | |\\n| GraceHopper | |\\n| LinusTorvalds | |", "needs_ocr": true, "routing_causes": ["page_quality"]}
  ],
  "pages_needing_ocr": [2],
  "image_xobject_pages": [2],
  "layout_pages": {"tables": [3, 4], "columns": [3]}
}
"""


def test_firecrawl_sidecar_normalizes_ordered_pages_and_preserves_glm_regions(tmp: Path) -> None:
    from domain_library.firecrawl_pdf_inspector import decode_inspection_json
    from domain_library import library_phase1_ocr as phase1

    plan = phase1.plan_firecrawl_normalization(decode_inspection_json(SIDECAR_INSPECTION_JSON))
    assert plan["fallback_pages"] == [2, 4]
    assert plan["pages"] == [
        {"page": 1, "engine": "firecrawl-pdf-inspector", "status": "accepted", "fallback_reasons": [], "markdown_chars": 13},
        {"page": 2, "engine": "glm-ocr-api", "status": "fallback", "fallback_reasons": ["full_scan_detection", "page_quality", "image_xobject"], "markdown_chars": 0},
        {"page": 3, "engine": "firecrawl-pdf-inspector", "status": "accepted", "fallback_reasons": [], "markdown_chars": 45},
        {"page": 4, "engine": "glm-ocr-api", "status": "fallback", "fallback_reasons": ["page_quality"], "markdown_chars": 0},
    ]
    assert plan["layout_details"][0] == [
        {"index": 0, "label": "text", "native_label": "firecrawl_pdf_inspector", "content": "# Native page"}
    ]
    assert plan["layout_details"][1] is None
    assert plan["layout_details"][2] == [
        {"index": 0, "label": "text", "native_label": "firecrawl_pdf_inspector", "content": "| Col A | Col B |\n| --- | --- |\n| One | Two |"}
    ]
    assert plan["layout_details"][3] is None
    assert plan["parse_quality"] == {
        "status": "PASS",
        "page_count": 4,
        "pages_sampled": 4,
        "page_number_base": 1,
        "sidecar_page_number_base": 0,
        "source_revision": "20f24d1f8d4ade4f76224ef7c930c83f4423390a",
        "lopdf_revision": "7a05512d831415b1f2b1ce522391d6beab8a1284",
        "scan_strategy": "full",
        "image_detection": "invoked-xobjects-recursive",
        "pages_needing_ocr": [2],
        "image_xobject_pages": [2],
        "layout_pages": {"tables": [3, 4], "columns": [3]},
        "accepted_pages": [1, 3],
        "fallback_pages": [2, 4],
    }
    glm_regions = [{"index": 0, "label": "image", "native_label": "figure", "image_path": "imgs/crop-2.png"}]
    glm_table_regions = [{"index": 0, "label": "table", "native_label": "table", "content": "GLM table"}]
    assert phase1.merge_firecrawl_layout_details(plan, {2: glm_regions, 4: glm_table_regions}) == [
        plan["layout_details"][0],
        glm_regions,
        plan["layout_details"][2],
        glm_table_regions,
    ]


def test_firecrawl_sidecar_rejects_invalid_contracts_and_keeps_glm_normalization(tmp: Path) -> None:
    from domain_library.firecrawl_pdf_inspector import FirecrawlInspectorError, decode_inspection_json
    from domain_library import library_phase1_ocr as phase1

    cases = {
        "bad pdf-inspector revision": lambda value: value.__setitem__("pdf_inspector_revision", "wrong"),
        "bad lopdf revision": lambda value: value.__setitem__("lopdf_revision", "wrong"),
        "bad strategy": lambda value: value.__setitem__("scan_strategy", "sample"),
        "incomplete scan": lambda value: value.__setitem__("pages_sampled", 2),
        "zero-based image page": lambda value: value.__setitem__("image_xobject_pages", [0]),
        "duplicate page": lambda value: value["pages"][1].__setitem__("page", 0),
        "out-of-range page": lambda value: value["pages"][2].__setitem__("page", 3),
        "incomplete page records": lambda value: value["pages"].pop(),
    }
    for name, mutate in cases.items():
        value = json.loads(SIDECAR_INSPECTION_JSON)
        mutate(value)
        try:
            decode_inspection_json(json.dumps(value))
        except FirecrawlInspectorError:
            pass
        else:
            raise AssertionError(f"{name} sidecar output accepted")
    try:
        decode_inspection_json("{")
    except FirecrawlInspectorError:
        pass
    else:
        raise AssertionError("malformed sidecar JSON accepted")

    glm = {"layout_details": [[{"label": "figure", "content": "https://cdn.bigmodel.cn/crop.png"}]]}
    assert phase1.layout_pages(glm) == glm["layout_details"]
    normalized = phase1.normalize_image_refs(glm, {"https://cdn.bigmodel.cn/crop.png": "imgs/crop.png"})
    assert normalized["layout_details"][0][0]["image_path"] == "imgs/crop.png"
