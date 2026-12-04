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

/// Returns the sorted, unique input page IDs whose table fragments need OCR.
pub(crate) fn malformed_pipe_table_pages<'a>(
    pages: impl IntoIterator<Item = (u32, &'a str)>,
) -> Vec<u32> {
    let mut selected = Vec::new();
    let mut group = None;

    for (page, markdown) in pages {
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
            group
                .as_mut()
                .unwrap()
                .pages
                .push(PipeTablePage { page, body });
        } else if let Some(body) = titleless_pipe_table_fragment(markdown) {
            if group.as_ref().is_some_and(|group: &PipeTableGroup<'_>| {
                group
                    .pages
                    .last()
                    .is_some_and(|previous| previous.page.checked_add(1) == Some(page))
            }) {
                group
                    .as_mut()
                    .unwrap()
                    .pages
                    .push(PipeTablePage { page, body });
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
                        && (row.len() < width || row.get(column + 1).map_or(true, String::is_empty))
                        && group
                            .pages
                            .iter()
                            .enumerate()
                            .any(|(other_page_index, other_page)| {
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
    let continued =
        words.next() == Some("(Continued)") || suffix.trim_start().starts_with("(Continued)");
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
    cell.chars()
        .filter(|character| !character.is_whitespace())
        .collect()
}
