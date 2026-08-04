use lopdf::{content::Content, Dictionary, Document, Error as LopdfError, Object, ObjectId, Stream};
use pdf_inspector::{
    detect_pdf_type_mem_with_config, extract_pages_markdown_mem, DetectionConfig, ScanStrategy,
};
use std::collections::BTreeSet;
use std::fmt::{self, Write as _};
use std::path::Path;

const PDF_INSPECTOR_REVISION: &str = "20f24d1f8d4ade4f76224ef7c930c83f4423390a";
const LOPDF_REVISION: &str = "7a05512d831415b1f2b1ce522391d6beab8a1284";
const SCAN_STRATEGY: &str = "full";
const MAX_FORM_DEPTH: usize = 64;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum RoutingCause {
    FullScanDetection,
    PageQuality,
    ImageXobject,
}

impl RoutingCause {
    fn as_str(self) -> &'static str {
        match self {
            Self::FullScanDetection => "full_scan_detection",
            Self::PageQuality => "page_quality",
            Self::ImageXobject => "image_xobject",
        }
    }
}

#[derive(Debug)]
struct PageRecord {
    page: u32,
    markdown: String,
    needs_ocr: bool,
    routing_causes: Vec<RoutingCause>,
}

#[derive(Debug)]
struct LayoutPages {
    tables: Vec<u32>,
    columns: Vec<u32>,
}

#[derive(Debug)]
struct Inspection {
    page_count: u32,
    pages_sampled: u32,
    pages: Vec<PageRecord>,
    pages_needing_ocr: Vec<u32>,
    image_xobject_pages: Vec<u32>,
    layout_pages: LayoutPages,
}

impl Inspection {
    fn to_json(&self) -> String {
        let mut output = String::with_capacity(
            256 + self.pages.iter().map(|page| page.markdown.len()).sum::<usize>(),
        );
        output.push('{');
        append_json_field_name(&mut output, "schema_version");
        output.push_str("1,");
        append_json_field_name(&mut output, "pdf_inspector_revision");
        append_json_string(&mut output, PDF_INSPECTOR_REVISION);
        output.push(',');
        append_json_field_name(&mut output, "lopdf_revision");
        append_json_string(&mut output, LOPDF_REVISION);
        output.push(',');
        append_json_field_name(&mut output, "scan_strategy");
        append_json_string(&mut output, SCAN_STRATEGY);
        output.push(',');
        append_json_field_name(&mut output, "page_count");
        write!(&mut output, "{}", self.page_count).expect("writing to a String cannot fail");
        output.push(',');
        append_json_field_name(&mut output, "pages_sampled");
        write!(&mut output, "{}", self.pages_sampled).expect("writing to a String cannot fail");
        output.push(',');
        append_json_field_name(&mut output, "pages");
        output.push('[');
        for (index, page) in self.pages.iter().enumerate() {
            if index != 0 {
                output.push(',');
            }
            output.push('{');
            append_json_field_name(&mut output, "page");
            write!(&mut output, "{}", page.page).expect("writing to a String cannot fail");
            output.push(',');
            append_json_field_name(&mut output, "markdown");
            append_json_string(&mut output, &page.markdown);
            output.push(',');
            append_json_field_name(&mut output, "needs_ocr");
            output.push_str(if page.needs_ocr { "true" } else { "false" });
            output.push(',');
            append_json_field_name(&mut output, "routing_causes");
            output.push('[');
            for (cause_index, cause) in page.routing_causes.iter().enumerate() {
                if cause_index != 0 {
                    output.push(',');
                }
                append_json_string(&mut output, cause.as_str());
            }
            output.push_str("]}");
        }
        output.push_str("],");
        append_json_field_name(&mut output, "pages_needing_ocr");
        append_json_u32_array(&mut output, &self.pages_needing_ocr);
        output.push(',');
        append_json_field_name(&mut output, "image_xobject_pages");
        append_json_u32_array(&mut output, &self.image_xobject_pages);
        output.push(',');
        append_json_field_name(&mut output, "layout_pages");
        output.push('{');
        append_json_field_name(&mut output, "tables");
        append_json_u32_array(&mut output, &self.layout_pages.tables);
        output.push(',');
        append_json_field_name(&mut output, "columns");
        append_json_u32_array(&mut output, &self.layout_pages.columns);
        output.push_str("}}");
        output
    }
}

#[derive(Debug)]
enum RouterError {
    EncryptedPdf,
    Io(std::io::Error),
    Inspector(pdf_inspector::PdfError),
    Invariant(String),
    Visual(String),
}

impl fmt::Display for RouterError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::EncryptedPdf => formatter.write_str("encrypted PDF rejected: passwords are not supported"),
            Self::Io(error) => write!(formatter, "failed to read PDF: {error}"),
            Self::Inspector(error) => write!(formatter, "PDF inspection failed: {error}"),
            Self::Invariant(message) | Self::Visual(message) => formatter.write_str(message),
        }
    }
}

impl From<std::io::Error> for RouterError {
    fn from(error: std::io::Error) -> Self {
        Self::Io(error)
    }
}

impl From<pdf_inspector::PdfError> for RouterError {
    fn from(error: pdf_inspector::PdfError) -> Self {
        Self::Inspector(error)
    }
}

fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    match args.as_slice() {
        [version, json] if version == "--version" && json == "--json" => println!(
            r#"{{"pdf_inspector_revision":"{PDF_INSPECTOR_REVISION}","lopdf_revision":"{LOPDF_REVISION}","scan_strategy":"{SCAN_STRATEGY}"}}"#
        ),
        [version] if version == "--version" => {
            println!("pdf-inspector-router {PDF_INSPECTOR_REVISION}");
        }
        [path] => match inspect_file(Path::new(path)) {
            Ok(inspection) => println!("{}", inspection.to_json()),
            Err(error) => {
                eprintln!("pdf-inspector-router: {error}");
                std::process::exit(1);
            }
        },
        _ => {
            eprintln!("usage: pdf-inspector-router PDF | --version [--json]");
            std::process::exit(2);
        }
    }
}

fn inspect_file(path: &Path) -> Result<Inspection, RouterError> {
    inspect_bytes(&std::fs::read(path)?)
}

fn inspect_bytes(pdf_bytes: &[u8]) -> Result<Inspection, RouterError> {
    let visual_doc = preflight_document(pdf_bytes)?;
    let detection = detect_pdf_type_mem_with_config(
        pdf_bytes,
        DetectionConfig {
            strategy: ScanStrategy::Full,
            ..DetectionConfig::default()
        },
    )?;

    if detection.pages_sampled != detection.page_count {
        return Err(RouterError::Invariant(format!(
            "full scan incomplete: sampled {} of {} pages",
            detection.pages_sampled, detection.page_count
        )));
    }

    let page_ids: Vec<u32> = (0..detection.page_count).collect();
    let extraction = extract_pages_markdown_mem(pdf_bytes, &page_ids)?;
    validate_page_records(&extraction.pages, detection.page_count)?;

    let document_page_count = visual_doc.get_pages().len() as u32;
    if document_page_count != detection.page_count {
        return Err(RouterError::Invariant(format!(
            "preflight page count {document_page_count} does not match detector page count {}",
            detection.page_count
        )));
    }

    let pages_needing_ocr = validate_page_numbers(
        &detection.pages_needing_ocr,
        detection.page_count,
        "detector OCR pages",
    )?;
    let image_xobject_pages = image_xobject_pages(&visual_doc)?;
    let image_xobject_pages = validate_page_numbers(
        &image_xobject_pages,
        detection.page_count,
        "image XObject pages",
    )?;
    let tables = validate_page_numbers(
        &extraction.pages_with_tables,
        detection.page_count,
        "table layout pages",
    )?;
    let columns = validate_page_numbers(
        &extraction.pages_with_columns,
        detection.page_count,
        "column layout pages",
    )?;

    let extracted_markdown = extraction
        .pages
        .iter()
        .map(|page| (page.page, page.markdown.as_str()))
        .collect::<Vec<_>>();
    let malformed_table_pages = malformed_pipe_table_pages(&extracted_markdown);

    let mut pages = Vec::with_capacity(extraction.pages.len());
    for page in extraction.pages {
        let page_number = page.page + 1;
        let needs_ocr = page.needs_ocr
            || malformed_table_pages.binary_search(&page.page).is_ok();
        let mut routing_causes = Vec::with_capacity(3);
        if pages_needing_ocr.contains(&page_number) {
            routing_causes.push(RoutingCause::FullScanDetection);
        }
        if needs_ocr || page.markdown.trim().is_empty() {
            routing_causes.push(RoutingCause::PageQuality);
        }
        if image_xobject_pages.contains(&page_number) {
            routing_causes.push(RoutingCause::ImageXobject);
        }
        pages.push(PageRecord {
            page: page.page,
            markdown: page.markdown,
            needs_ocr,
            routing_causes,
        });
    }

    Ok(Inspection {
        page_count: detection.page_count,
        pages_sampled: detection.pages_sampled,
        pages,
        pages_needing_ocr: pages_needing_ocr.into_iter().collect(),
        image_xobject_pages: image_xobject_pages.into_iter().collect(),
        layout_pages: LayoutPages {
            tables: tables.into_iter().collect(),
            columns: columns.into_iter().collect(),
        },
    })
}

fn preflight_document(pdf_bytes: &[u8]) -> Result<Document, RouterError> {
    match Document::load_mem(pdf_bytes) {
        Err(LopdfError::Decryption(_)) | Err(LopdfError::InvalidPassword) => {
            Err(RouterError::EncryptedPdf)
        }
        Err(error) => Err(RouterError::Visual(format!(
            "PDF preflight failed: {error}"
        ))),
        Ok(document) if document.is_encrypted() || document.was_encrypted() => {
            // lopdf accepts an empty password during a password-free load; reject it too.
            Err(RouterError::EncryptedPdf)
        }
        Ok(document) => Ok(document),
    }
}

fn validate_page_records(
    pages: &[pdf_inspector::PageMarkdown],
    page_count: u32,
) -> Result<(), RouterError> {
    if pages.len() != page_count as usize {
        return Err(RouterError::Invariant(format!(
            "page extraction returned {} records for {page_count} pages",
            pages.len()
        )));
    }
    for (expected, page) in pages.iter().enumerate() {
        if page.page != expected as u32 {
            return Err(RouterError::Invariant(format!(
                "page extraction record {expected} has page ID {}",
                page.page
            )));
        }
    }
    Ok(())
}

fn validate_page_numbers(
    page_numbers: &[u32],
    page_count: u32,
    label: &str,
) -> Result<BTreeSet<u32>, RouterError> {
    let mut validated = BTreeSet::new();
    for &page_number in page_numbers {
        if page_number == 0 || page_number > page_count {
            return Err(RouterError::Invariant(format!(
                "{label} contains out-of-range page {page_number} for {page_count} pages"
            )));
        }
        if !validated.insert(page_number) {
            return Err(RouterError::Invariant(format!(
                "{label} contains duplicate page {page_number}"
            )));
        }
    }
    Ok(validated)
}

fn image_xobject_pages(document: &Document) -> Result<Vec<u32>, RouterError> {
    let mut pages = Vec::new();
    for (page_number, page_id) in document.get_pages() {
        let resources = page_resources(document, page_id)?;
        if content_has_image(
            document,
            &page_content(document, page_id, "page")?,
            resources,
            &mut Vec::new(),
            0,
        )? {
            pages.push(page_number);
        }
    }
    Ok(pages)
}

fn page_content(
    document: &Document,
    page_id: ObjectId,
    context: &str,
) -> Result<Vec<u8>, RouterError> {
    let page = document.get_dictionary(page_id).map_err(|error| {
        RouterError::Visual(format!("{context} {page_id:?} is not a valid page dictionary: {error}"))
    })?;
    let contents = match page.get(b"Contents") {
        Ok(contents) => contents,
        Err(LopdfError::DictKey(_)) => return Ok(Vec::new()),
        Err(error) => {
            return Err(RouterError::Visual(format!(
                "{context} {page_id:?} has invalid Contents: {error}"
            )));
        }
    };
    let mut content = Vec::new();
    append_content_object(
        document,
        contents,
        context,
        &mut content,
        &mut BTreeSet::new(),
        0,
    )?;
    Ok(content)
}

fn append_content_object(
    document: &Document,
    object: &Object,
    context: &str,
    content: &mut Vec<u8>,
    active_objects: &mut BTreeSet<ObjectId>,
    depth: usize,
) -> Result<(), RouterError> {
    if depth > MAX_FORM_DEPTH {
        return Err(RouterError::Visual(format!(
            "{context} Contents nesting exceeds {MAX_FORM_DEPTH} levels"
        )));
    }
    let (object_id, object) = document.dereference(object).map_err(|error| {
        RouterError::Visual(format!("{context} Contents cannot be dereferenced: {error}"))
    })?;
    if let Some(object_id) = object_id {
        if !active_objects.insert(object_id) {
            return Err(RouterError::Visual(format!(
                "{context} Contents has a reference cycle at {object_id:?}"
            )));
        }
    }
    let result = match object {
        Object::Stream(stream) => {
            let decoded = stream.get_plain_content().map_err(|error| {
                RouterError::Visual(format!("{context} content stream cannot be decoded: {error}"))
            })?;
            content.extend_from_slice(&decoded);
            Ok(())
        }
        Object::Array(objects) => {
            for object in objects {
                append_content_object(
                    document,
                    object,
                    context,
                    content,
                    active_objects,
                    depth + 1,
                )?;
            }
            Ok(())
        }
        _ => Err(RouterError::Visual(format!(
            "{context} Contents must be a stream or array of streams"
        ))),
    };
    if let Some(object_id) = object_id {
        active_objects.remove(&object_id);
    }
    result
}

fn page_resources(document: &Document, page_id: ObjectId) -> Result<Option<&Dictionary>, RouterError> {
    let mut current = page_id;
    let mut seen = BTreeSet::new();
    loop {
        if !seen.insert(current) {
            return Err(RouterError::Visual(format!(
                "page {page_id:?} has a cyclic resource inheritance chain"
            )));
        }
        let page = document.get_dictionary(current).map_err(|error| {
            RouterError::Visual(format!("page resource dictionary {current:?} is invalid: {error}"))
        })?;
        if let Ok(resources) = page.get(b"Resources") {
            return resolve_dictionary(document, resources, "page resources").map(Some);
        }
        match page.get(b"Parent") {
            Ok(parent) => {
                current = parent.as_reference().map_err(|error| {
                    RouterError::Visual(format!(
                        "page {current:?} has an invalid Parent reference: {error}"
                    ))
                })?;
            }
            Err(_) => return Ok(None),
        }
    }
}

fn content_has_image(
    document: &Document,
    content_bytes: &[u8],
    resources: Option<&Dictionary>,
    active_forms: &mut Vec<ObjectId>,
    depth: usize,
) -> Result<bool, RouterError> {
    if depth > MAX_FORM_DEPTH {
        return Err(RouterError::Visual(format!(
            "Form XObject nesting exceeds {MAX_FORM_DEPTH} levels"
        )));
    }
    let content = Content::decode(content_bytes)
        .map_err(|error| RouterError::Visual(format!("content stream cannot be parsed: {error}")))?;
    let mut has_image = false;
    for operation in content.operations {
        if operation.operator == "BI" {
            has_image = true;
            continue;
        }
        if operation.operator != "Do" {
            continue;
        }
        if operation.operands.len() != 1 {
            return Err(RouterError::Visual(
                "Do operator must have exactly one XObject name operand".to_string(),
            ));
        }
        let name = operation.operands[0].as_name().map_err(|error| {
            RouterError::Visual(format!("Do operator has an invalid XObject name: {error}"))
        })?;
        let (form_id, xobject) = resolve_xobject(document, resources, name)?;
        let subtype = xobject.dict.get(b"Subtype").and_then(Object::as_name).map_err(|error| {
            RouterError::Visual(format!("XObject {:?} has no valid Subtype: {error}", name))
        })?;
        match subtype {
            b"Image" => has_image = true,
            b"Form" => {
                if let Some(form_id) = form_id {
                    if active_forms.contains(&form_id) {
                        return Err(RouterError::Visual(format!(
                            "Form XObject recursion cycle at {form_id:?}"
                        )));
                    }
                    active_forms.push(form_id);
                }
                let form_resources = match xobject.dict.get(b"Resources") {
                    Ok(form_resources) => {
                        Some(resolve_dictionary(document, form_resources, "Form XObject resources")?)
                    }
                    Err(_) => resources,
                };
                let form_content = xobject.get_plain_content().map_err(|error| {
                    RouterError::Visual(format!("Form XObject content cannot be decoded: {error}"))
                })?;
                let form_has_image = content_has_image(
                    document,
                    &form_content,
                    form_resources,
                    active_forms,
                    depth + 1,
                )?;
                if form_id.is_some() {
                    active_forms.pop();
                }
                has_image |= form_has_image;
            }
            _ => {}
        }
    }
    Ok(has_image)
}

fn resolve_xobject<'a>(
    document: &'a Document,
    resources: Option<&'a Dictionary>,
    name: &[u8],
) -> Result<(Option<ObjectId>, &'a Stream), RouterError> {
    let resources = resources.ok_or_else(|| {
        RouterError::Visual(format!(
            "Do operator references {:?} but no Resources dictionary is available",
            name
        ))
    })?;
    let xobjects = resources
        .get(b"XObject")
        .map_err(|error| {
            RouterError::Visual(format!("Resources lacks XObject dictionary for {:?}: {error}", name))
        })
        .and_then(|object| resolve_dictionary(document, object, "XObject resources"))?;
    let object = xobjects.get(name).map_err(|error| {
        RouterError::Visual(format!("XObject resource {:?} cannot be resolved: {error}", name))
    })?;
    let (object_id, object) = document.dereference(object).map_err(|error| {
        RouterError::Visual(format!("XObject resource {:?} cannot be dereferenced: {error}", name))
    })?;
    let stream = object.as_stream().map_err(|error| {
        RouterError::Visual(format!("XObject resource {:?} is not a stream: {error}", name))
    })?;
    Ok((object_id, stream))
}

fn resolve_dictionary<'a>(
    document: &'a Document,
    object: &'a Object,
    context: &str,
) -> Result<&'a Dictionary, RouterError> {
    let (_, object) = document.dereference(object).map_err(|error| {
        RouterError::Visual(format!("{context} cannot be dereferenced: {error}"))
    })?;
    object.as_dict().map_err(|error| {
        RouterError::Visual(format!("{context} is not a dictionary: {error}"))
    })
}

#[derive(Clone, Copy)]
struct TableCaption<'a> {
    id: &'a str,
    continued: bool,
}

struct PipeTablePage {
    page: u32,
    body: Vec<Vec<String>>,
}

struct PipeTableGroup<'a> {
    id: &'a str,
    pages: Vec<PipeTablePage>,
}

fn malformed_pipe_table_pages(pages: &[(u32, &str)]) -> Vec<u32> {
    let mut selected = Vec::new();
    let mut group = None;

    for &(page, markdown) in pages {
        if let Some((caption, body)) = captioned_pipe_table_fragment(markdown) {
            let extends_group = group.as_ref().is_some_and(|group: &PipeTableGroup<'_>| {
                group
                    .pages
                    .last()
                    .is_some_and(|previous| previous.page.checked_add(1) == Some(page))
                    && group.id == caption.id
                    && caption.continued
            });
            if !extends_group {
                if let Some(group) = group.take() {
                    selected.extend(malformed_pages_in_group(&group));
                }
                group = Some(PipeTableGroup {
                    id: caption.id,
                    pages: Vec::new(),
                });
            }
            group.as_mut().unwrap().pages.push(PipeTablePage { page, body });
        } else if let Some(body) = titleless_pipe_table_fragment(markdown) {
            if group.as_ref().is_some_and(|group: &PipeTableGroup<'_>| {
                group
                    .pages
                    .last()
                    .is_some_and(|previous| previous.page.checked_add(1) == Some(page))
            }) {
                group.as_mut().unwrap().pages.push(PipeTablePage { page, body });
            } else if let Some(group) = group.take() {
                selected.extend(malformed_pages_in_group(&group));
            }
        } else if let Some(group) = group.take() {
            selected.extend(malformed_pages_in_group(&group));
        }
    }

    if let Some(group) = group {
        selected.extend(malformed_pages_in_group(&group));
    }
    selected.sort_unstable();
    selected.dedup();
    selected
}

fn captioned_pipe_table_fragment(markdown: &str) -> Option<(TableCaption<'_>, Vec<Vec<String>>)> {
    let mut remaining = markdown;
    while !remaining.is_empty() {
        let (line, after) = split_markdown_line(remaining);
        if let Some(caption) = table_caption(line) {
            if let Some(body) = pipe_table_fragment(after, true) {
                return Some((caption, body));
            }
        }
        remaining = after;
    }
    None
}

fn titleless_pipe_table_fragment(markdown: &str) -> Option<Vec<Vec<String>>> {
    let markdown = markdown.trim();
    markdown
        .starts_with('|')
        .then(|| pipe_table_fragment(markdown, false))
        .flatten()
}

fn pipe_table_fragment(markdown: &str, stop_at_caption: bool) -> Option<Vec<Vec<String>>> {
    let mut remaining = markdown;
    while !remaining.is_empty() {
        let (header, after_header) = split_markdown_line(remaining);
        if stop_at_caption && table_caption(header).is_some() {
            return None;
        }
        if let Some(header_cells) = pipe_table_cells(header) {
            let (divider, after_divider) = split_markdown_line(after_header);
            if let Some(divider_cells) = pipe_table_cells(divider) {
                if is_pipe_table_divider(&divider_cells, header_cells.len()) {
                    let mut body = Vec::new();
                    for line in after_divider.lines() {
                        let Some(cells) = pipe_table_cells(line) else {
                            break;
                        };
                        body.push(cells.into_iter().map(normalize_pipe_table_cell).collect());
                    }
                    return Some(body);
                }
            }
        }
        remaining = after_header;
    }
    None
}

fn malformed_pages_in_group(group: &PipeTableGroup<'_>) -> Vec<u32> {
    let width = group
        .pages
        .iter()
        .flat_map(|page| page.body.iter())
        .map(Vec::len)
        .max()
        .unwrap_or(0);
    let mut selected = Vec::new();

    for (page_index, page) in group.pages.iter().enumerate() {
        if (0..width).any(|column| {
            page.body
                .iter()
                .enumerate()
                .filter(|(row_index, row)| {
                    let Some(cell) = row.get(column) else {
                        return false;
                    };
                    !cell.is_empty()
                        && (row.len() < width
                            || row.get(column + 1).map_or(true, String::is_empty))
                        && group.pages.iter().enumerate().any(|(other_page_index, other_page)| {
                            other_page.body.iter().enumerate().any(
                                |(other_row_index, other_row)| {
                                    (page_index != other_page_index
                                        || *row_index != other_row_index)
                                        && other_row
                                            .iter()
                                            .enumerate()
                                            .skip(column + 1)
                                            .filter(|(_, candidate)| !candidate.is_empty())
                                            .any(|(candidate_column, candidate)| {
                                                (row.len() < width
                                                    || row
                                                        .get(candidate_column)
                                                        .map_or(true, String::is_empty))
                                                    && is_migrated_suffix(cell, candidate)
                                            })
                                },
                            )
                        })
                })
                .take(3)
                .count()
                == 3
        }) {
            selected.push(page.page);
        }
    }
    selected
}

fn is_migrated_suffix(cell: &str, suffix: &str) -> bool {
    suffix.chars().count() >= 3
        && suffix.chars().any(char::is_alphabetic)
        && cell
            .strip_suffix(suffix)
            .is_some_and(|prefix| !prefix.is_empty())
}

fn split_markdown_line(markdown: &str) -> (&str, &str) {
    markdown.split_once('\n').unwrap_or((markdown, ""))
}

fn table_caption(line: &str) -> Option<TableCaption<'_>> {
    let line = line.trim();
    if let Some(caption) = line.strip_prefix("**TABLE ") {
        let (caption, suffix) = caption.split_once("**")?;
        parse_table_caption(caption, suffix)
    } else {
        parse_table_caption(line.strip_prefix("TABLE ")?, "")
    }
}

fn parse_table_caption<'a>(caption: &'a str, suffix: &str) -> Option<TableCaption<'a>> {
    let mut words = caption.split_whitespace();
    let id = words.next()?;
    let continued = words.next() == Some("(Continued)")
        || suffix.trim_start().starts_with("(Continued)");
    Some(TableCaption { id, continued })
}

fn pipe_table_cells(line: &str) -> Option<Vec<&str>> {
    let line = line.trim();
    let mut cells = line.split('|');
    if line.starts_with('|') {
        cells.next();
    }
    let mut cells = cells.collect::<Vec<_>>();
    if line.ends_with('|') {
        cells.pop();
    }
    (cells.len() >= 2).then_some(cells)
}

fn is_pipe_table_divider(cells: &[&str], column_count: usize) -> bool {
    cells.len() == column_count
        && cells.iter().all(|cell| {
            let cell = cell.trim();
            let cell = cell.strip_prefix(':').unwrap_or(cell);
            let cell = cell.strip_suffix(':').unwrap_or(cell);
            cell.len() >= 3 && cell.bytes().all(|byte| byte == b'-')
        })
}

fn normalize_pipe_table_cell(cell: &str) -> String {
    cell.chars().filter(|character| !character.is_whitespace()).collect()
}


fn append_json_field_name(output: &mut String, name: &str) {
    append_json_string(output, name);
    output.push(':');
}

fn append_json_string(output: &mut String, value: &str) {
    output.push('"');
    for character in value.chars() {
        match character {
            '"' => output.push_str("\\\""),
            '\\' => output.push_str("\\\\"),
            '\u{08}' => output.push_str("\\b"),
            '\u{0C}' => output.push_str("\\f"),
            '\n' => output.push_str("\\n"),
            '\r' => output.push_str("\\r"),
            '\t' => output.push_str("\\t"),
            character if character.is_control() => {
                write!(output, "\\u{:04x}", character as u32)
                    .expect("writing to a String cannot fail");
            }
            character => output.push(character),
        }
    }
    output.push('"');
}

fn append_json_u32_array(output: &mut String, values: &[u32]) {
    output.push('[');
    for (index, value) in values.iter().enumerate() {
        if index != 0 {
            output.push(',');
        }
        write!(output, "{value}").expect("writing to a String cannot fail");
    }
    output.push(']');
}

#[cfg(test)]
mod tests {
    use super::*;
    use lopdf::{dictionary, EncryptionState, EncryptionVersion, Permissions};

    #[derive(Clone, Copy)]
    enum FixturePage {
        Text,
        Blank,
        Image,
        InlineImage,
        FormImage,
    }

    #[test]
    fn full_scan_routes_an_image_page_outside_the_default_sample() {
        let inspection = inspect_bytes(&fixture(&[
            FixturePage::Text,
            FixturePage::Text,
            FixturePage::Text,
            FixturePage::Text,
            FixturePage::Text,
            FixturePage::Blank,
            FixturePage::Blank,
            FixturePage::Image,
            FixturePage::Blank,
            FixturePage::Blank,
        ]))
        .unwrap();

        assert_eq!(inspection.page_count, 10);
        assert_eq!(inspection.pages_sampled, 10);
        assert_eq!(
            inspection.pages.iter().map(|page| page.page).collect::<Vec<_>>(),
            (0..10).collect::<Vec<_>>()
        );
        assert_eq!(inspection.pages_needing_ocr, vec![8]);
        assert!(inspection.pages[7]
            .routing_causes
            .contains(&RoutingCause::FullScanDetection));
    }

    #[test]
    fn invoked_image_xobject_flags_only_its_one_indexed_page() {
        let inspection = inspect_bytes(&fixture(&[
            FixturePage::Text,
            FixturePage::Image,
            FixturePage::Text,
        ]))
        .unwrap();

        assert_eq!(inspection.image_xobject_pages, vec![2]);
        assert!(inspection.pages[1]
            .routing_causes
            .contains(&RoutingCause::ImageXobject));
        assert!(!inspection.pages[0]
            .routing_causes
            .contains(&RoutingCause::ImageXobject));
        assert!(!inspection.pages[2]
            .routing_causes
            .contains(&RoutingCause::ImageXobject));
    }

    #[test]
    fn inline_images_are_visual_routing_pages() {
        let inspection = inspect_bytes(&fixture(&[FixturePage::InlineImage])).unwrap();

        assert_eq!(inspection.image_xobject_pages, vec![1]);
        assert!(inspection.pages[0]
            .routing_causes
            .contains(&RoutingCause::ImageXobject));
    }

    #[test]
    fn direct_page_contents_stream_is_traversed() {
        let mut document = Document::load_mem(&fixture(&[FixturePage::Image])).unwrap();
        let page_id = document.get_pages()[&1];
        let stream = {
            let page = document.get_dictionary(page_id).unwrap();
            let contents = page.get(b"Contents").unwrap();
            document
                .dereference(contents)
                .unwrap()
                .1
                .as_stream()
                .unwrap()
                .clone()
        };
        document
            .get_dictionary_mut(page_id)
            .unwrap()
            .set("Contents", stream);

        assert_eq!(image_xobject_pages(&document).unwrap(), vec![1]);
    }

    #[test]
    fn nested_form_xobjects_are_walked_recursively() {
        let inspection = inspect_bytes(&fixture(&[FixturePage::FormImage])).unwrap();

        assert_eq!(inspection.image_xobject_pages, vec![1]);
    }

    #[test]
    fn unresolved_xobject_resource_fails_closed() {
        let document = Document::with_version("1.5");
        let resources = dictionary! { "XObject" => dictionary! {} };

        let error = content_has_image(
            &document,
            b"/Missing Do",
            Some(&resources),
            &mut Vec::new(),
            0,
        );

        assert!(matches!(
            error,
            Err(RouterError::Visual(message)) if message.contains("cannot be resolved")
        ));
    }

    #[test]
    fn recursive_form_xobject_cycle_fails_closed() {
        let mut document = Document::with_version("1.5");
        let form_id = document.new_object_id();
        document.objects.insert(
            form_id,
            Stream::new(
                dictionary! {
                    "Type" => "XObject",
                    "Subtype" => "Form",
                    "BBox" => vec![0.into(), 0.into(), 10.into(), 10.into()],
                    "Resources" => dictionary! { "XObject" => dictionary! { "Loop" => form_id } },
                },
                b"/Loop Do".to_vec(),
            )
            .into(),
        );
        let resources = dictionary! { "XObject" => dictionary! { "Loop" => form_id } };

        let error = content_has_image(
            &document,
            b"/Loop Do",
            Some(&resources),
            &mut Vec::new(),
            0,
        );

        assert!(matches!(
            error,
            Err(RouterError::Visual(message)) if message.contains("recursion cycle")
        ));
    }

    #[test]
    fn page_quality_and_full_scan_causes_remain_distinct() {
        let inspection = inspect_bytes(&fixture(&[
            FixturePage::Blank,
            FixturePage::Image,
            FixturePage::Text,
        ]))
        .unwrap();

        assert_eq!(inspection.pages[0].routing_causes, vec![RoutingCause::PageQuality]);
        assert_eq!(
            inspection.pages[1].routing_causes,
            vec![
                RoutingCause::FullScanDetection,
                RoutingCause::PageQuality,
                RoutingCause::ImageXobject,
            ]
        );
        let json = inspection.to_json();
        for field in [
            "\"schema_version\":1",
            "\"pdf_inspector_revision\"",
            "\"lopdf_revision\"",
            "\"scan_strategy\":\"full\"",
            "\"page_count\":3",
            "\"pages_sampled\":3",
            "\"pages\"",
            "\"pages_needing_ocr\":[2]",
            "\"image_xobject_pages\":[2]",
            "\"layout_pages\"",
        ] {
            assert!(json.contains(field), "missing JSON field {field}");
        }
    }

    #[test]
    fn blank_password_encryption_is_rejected_before_inspection() {
        let mut document = Document::load_mem(&fixture(&[FixturePage::Text])).unwrap();
        document.trailer.set(
            "ID",
            vec![
                Object::string_literal(b"pdf-inspector-router-test-id-1"),
                Object::string_literal(b"pdf-inspector-router-test-id-2"),
            ],
        );
        let encryption = EncryptionVersion::V2 {
            document: &document,
            owner_password: "",
            user_password: "",
            key_length: 128,
            permissions: Permissions::all(),
        };
        let state = EncryptionState::try_from(encryption).unwrap();
        document.encrypt(&state).unwrap();
        let mut encrypted = Vec::new();
        document.save_to(&mut encrypted).unwrap();

        assert!(matches!(inspect_bytes(&encrypted), Err(RouterError::EncryptedPdf)));
    }

    #[test]
    fn committed_calibration_corpus_preserves_expected_page_routing() {
        assert_eq!(
            malformed_pipe_table_pages(&[
                (
                    0,
                    "**TABLE 3.1** Calibration\n| Pattern | Signal | Note |\n| --- | --- | --- |\n| Lower low 3 days in a row | Above 200-day MA | baseline |\n| Lower low 4 days in a row | Above 200-day MA | baseline |\n| Lower low 5 days in a row | Above 200-day MA | baseline |",
                ),
                (
                    1,
                    "| Pattern | Signal | Note |\n| --- | --- | --- |\n| Lower low 3 days in a rowAbove 200-day MA | | baseline |\n| Lower low 4 days in a rowAbove 200-day MA | | baseline |\n| Lower low 5 days in a rowAbove 200-day MA | | baseline |",
                ),
                (
                    2,
                    "**TABLE 3.1** (Continued)\n| Pattern | Note |\n| --- | --- |\n| Lower low 3 days in a rowAbove 200-day MA | baseline |\n| Lower low 4 days in a rowAbove 200-day MA | baseline |\n| Lower low 5 days in a rowAbove 200-day MA | baseline |",
                ),
                (
                    3,
                    "| Pattern | Note |\n| --- | --- |\n| Lower low 3 days in a rowAbove 200-day MA | |\n| Lower low 4 days in a rowAbove 200-day MA | |",
                ),
                (
                    4,
                    "Intervening prose closes TABLE 3.1.\n\n| Pattern | Note |\n| --- | --- |\n| Lower low 3 days in a rowAbove 200-day MA | |\n| Lower low 4 days in a rowAbove 200-day MA | |\n| Lower low 5 days in a rowAbove 200-day MA | |",
                ),
                (
                    5,
                    "**TABLE 3.2** Different caption\n| Pattern | Note |\n| --- | --- |\n| Lower low 3 days in a rowAbove 200-day MA | |\n| Lower low 4 days in a rowAbove 200-day MA | |\n| Lower low 5 days in a rowAbove 200-day MA | |",
                ),
                (
                    6,
                    "**TABLE 3.3** Candidate column control\n| Pattern | Rule 2 | Period |\n| --- | --- | --- |\n| Adv > Dec for 1 day | | 1 day |\n| Adv > Dec for 1 day | | 1 day |\n| Adv > Dec for 1 day | | 1 day |",
                ),
                (
                    7,
                    "**TABLE 3.3** (Continued)\n| Pattern | Rule 2 | Period |\n| --- | --- | --- |\n| Above 200-day MA1day | |\n| Above 200-day MA1day | |\n| Above 200-day MA1day | |",
                ),
            ]),
            vec![1, 2, 7]
        );

        let native = inspect_file(Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/native-text.pdf"
        )))
        .unwrap();
        assert_eq!(native.layout_pages.tables, vec![]);
        assert_eq!(native.layout_pages.columns, vec![]);
        assert_eq!(native.pages_needing_ocr, vec![]);
        assert_eq!(native.pages.len(), 1);
        assert!(!native.pages[0].needs_ocr);
        assert!(native.pages[0].routing_causes.is_empty());
        assert!(!native.pages[0].markdown.trim().is_empty());

        let table = inspect_file(Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/table.pdf"
        )))
        .unwrap();
        assert_eq!(table.layout_pages.tables, vec![1]);
        assert_eq!(table.layout_pages.columns, vec![]);
        assert_eq!(table.pages_needing_ocr, vec![]);
        assert_eq!(table.pages.len(), 1);
        assert!(!table.pages[0].needs_ocr);
        assert!(table.pages[0].routing_causes.is_empty());
        assert!(!table.pages[0].markdown.trim().is_empty());
        assert!(table.pages[0].markdown.contains("header-1-1"));
        assert!(table.pages[0].markdown.contains("value-4-4"));

        let multi_column = inspect_file(Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/multi-column.pdf"
        )))
        .unwrap();
        assert_eq!(multi_column.layout_pages.tables, vec![1]);
        assert_eq!(multi_column.layout_pages.columns, vec![1]);
        assert_eq!(multi_column.pages_needing_ocr, vec![]);
        assert_eq!(multi_column.pages.len(), 1);
        assert!(!multi_column.pages[0].needs_ocr);
        assert!(multi_column.pages[0].routing_causes.is_empty());
        assert!(!multi_column.pages[0].markdown.trim().is_empty());
        assert!(multi_column.pages[0].markdown.contains("left-column-01"));
        assert!(multi_column.pages[0].markdown.contains("right-column-12"));

        let damaged = inspect_file(Path::new(concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/tests/fixtures/damaged-garbled.pdf"
        )))
        .unwrap();
        assert_eq!(damaged.pages_needing_ocr, vec![1]);
        assert!(damaged.pages[0].needs_ocr);
        assert!(damaged.pages[0]
            .routing_causes
            .contains(&RoutingCause::PageQuality));

        for fixture_name in [
            "image-only.pdf",
            "mixed-text-figure.pdf",
            "inline-image.pdf",
        ] {
            let fixture = inspect_file(&Path::new(env!("CARGO_MANIFEST_DIR"))
                .join("tests/fixtures")
                .join(fixture_name))
            .unwrap();
            assert_eq!(fixture.image_xobject_pages, vec![1], "{fixture_name}");
            assert!(fixture.pages[0]
                .routing_causes
                .contains(&RoutingCause::ImageXobject));
        }
    }

    fn fixture(pages: &[FixturePage]) -> Vec<u8> {
        let mut document = Document::with_version("1.5");
        let pages_id = document.new_object_id();
        let catalog_id = document.new_object_id();
        let font_id = document.add_object(dictionary! {
            "Type" => "Font",
            "Subtype" => "Type1",
            "BaseFont" => "Helvetica",
        });
        let mut page_ids = Vec::with_capacity(pages.len());

        for page in pages {
            let mut resources = dictionary! {
                "Font" => dictionary! { "F1" => font_id },
            };
            let content = match page {
                FixturePage::Text => b"BT /F1 12 Tf 72 720 Td (alpha) Tj (bravo) Tj (charlie) Tj ET".to_vec(),
                FixturePage::Blank => Vec::new(),
                FixturePage::Image => {
                    let image_id = add_image(&mut document);
                    resources.set("XObject", dictionary! { "Im0" => image_id });
                    b"q /Im0 Do Q".to_vec()
                }
                FixturePage::InlineImage => {
                    b"q BI /W 1 /H 1 /CS /G /BPC 8 ID \x00 EI Q".to_vec()
                }
                FixturePage::FormImage => {
                    let image_id = add_image(&mut document);
                    let form = Stream::new(
                        dictionary! {
                            "Type" => "XObject",
                            "Subtype" => "Form",
                            "BBox" => vec![0.into(), 0.into(), 10.into(), 10.into()],
                            "Resources" => dictionary! { "XObject" => dictionary! { "Im0" => image_id } },
                        },
                        b"/Im0 Do".to_vec(),
                    );
                    let form_id = document.add_object(form);
                    resources.set("XObject", dictionary! { "Fm0" => form_id });
                    b"q /Fm0 Do Q".to_vec()
                }
            };
            let content_id = document.add_object(Stream::new(dictionary! {}, content));
            let page_id = document.add_object(dictionary! {
                "Type" => "Page",
                "Parent" => pages_id,
                "MediaBox" => vec![0.into(), 0.into(), 612.into(), 792.into()],
                "Resources" => resources,
                "Contents" => content_id,
            });
            page_ids.push(page_id);
        }

        document.objects.insert(
            pages_id,
            dictionary! {
                "Type" => "Pages",
                "Kids" => page_ids.into_iter().map(Object::Reference).collect::<Vec<_>>(),
                "Count" => pages.len() as i64,
            }
            .into(),
        );
        document.objects.insert(
            catalog_id,
            dictionary! {
                "Type" => "Catalog",
                "Pages" => pages_id,
            }
            .into(),
        );
        document.trailer.set("Root", catalog_id);
        let mut bytes = Vec::new();
        document.save_to(&mut bytes).unwrap();
        bytes
    }

    fn add_image(document: &mut Document) -> ObjectId {
        document.add_object(Stream::new(
            dictionary! {
                "Type" => "XObject",
                "Subtype" => "Image",
                "Width" => 1,
                "Height" => 1,
                "ColorSpace" => "DeviceGray",
                "BitsPerComponent" => 8,
            },
            vec![0],
        ))
    }
}
