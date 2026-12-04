use std::fmt::Write as _;

use super::{Inspection, RoutingCause, LOPDF_REVISION, PDF_INSPECTOR_REVISION, SCAN_STRATEGY};

pub(crate) fn print_version_json() {
    println!(
        r#"{{"pdf_inspector_revision":"{PDF_INSPECTOR_REVISION}","lopdf_revision":"{LOPDF_REVISION}","scan_strategy":"{SCAN_STRATEGY}"}}"#
    );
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

impl Inspection {
    /// @cc [label:product] pdf-inspector-router.inspection-json
    /// Field order and escaping are part of the sidecar's byte-level output contract.
    pub(crate) fn to_json(&self) -> String {
        let mut output = String::with_capacity(
            256 + self
                .pages
                .iter()
                .map(|page| page.markdown.len())
                .sum::<usize>(),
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
