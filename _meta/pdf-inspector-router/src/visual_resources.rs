use lopdf::{
    content::Content, Dictionary, Document, Error as LopdfError, Object, ObjectId, Stream,
};
use std::collections::BTreeSet;

use super::RouterError;

const MAX_FORM_DEPTH: usize = 64;

pub(crate) fn image_xobject_pages(document: &Document) -> Result<Vec<u32>, RouterError> {
    let mut pages = Vec::new();
    for (page_number, page_id) in document.get_pages() {
        let resources = page_resources(document, page_id)?;
        if content_has_image(
            document,
            &page_content(document, page_id)?,
            resources,
            &mut Vec::new(),
            0,
        )? {
            pages.push(page_number);
        }
    }
    Ok(pages)
}

fn page_content(document: &Document, page_id: ObjectId) -> Result<Vec<u8>, RouterError> {
    let page = document.get_dictionary(page_id).map_err(|error| {
        RouterError::Visual(format!(
            "page {page_id:?} is not a valid page dictionary: {error}"
        ))
    })?;
    let contents = match page.get(b"Contents") {
        Ok(contents) => contents,
        Err(LopdfError::DictKey(_)) => return Ok(Vec::new()),
        Err(error) => {
            return Err(RouterError::Visual(format!(
                "page {page_id:?} has invalid Contents: {error}"
            )));
        }
    };
    let mut content = Vec::new();
    append_content_object(document, contents, &mut content, &mut BTreeSet::new(), 0)?;
    Ok(content)
}

fn append_content_object(
    document: &Document,
    object: &Object,
    content: &mut Vec<u8>,
    active_objects: &mut BTreeSet<ObjectId>,
    depth: usize,
) -> Result<(), RouterError> {
    if depth > MAX_FORM_DEPTH {
        return Err(RouterError::Visual(format!(
            "page Contents nesting exceeds {MAX_FORM_DEPTH} levels"
        )));
    }
    let (object_id, object) = document.dereference(object).map_err(|error| {
        RouterError::Visual(format!("page Contents cannot be dereferenced: {error}"))
    })?;
    if let Some(object_id) = object_id {
        if !active_objects.insert(object_id) {
            return Err(RouterError::Visual(format!(
                "page Contents has a reference cycle at {object_id:?}"
            )));
        }
    }
    let result = match object {
        Object::Stream(stream) => {
            let decoded = stream.get_plain_content().map_err(|error| {
                RouterError::Visual(format!("page content stream cannot be decoded: {error}"))
            })?;
            content.extend_from_slice(&decoded);
            Ok(())
        }
        Object::Array(objects) => {
            for object in objects {
                append_content_object(document, object, content, active_objects, depth + 1)?;
            }
            Ok(())
        }
        _ => Err(RouterError::Visual(
            "page Contents must be a stream or array of streams".to_string(),
        )),
    };
    if let Some(object_id) = object_id {
        active_objects.remove(&object_id);
    }
    result
}

fn page_resources(
    document: &Document,
    page_id: ObjectId,
) -> Result<Option<&Dictionary>, RouterError> {
    let mut current = page_id;
    let mut seen = BTreeSet::new();
    loop {
        if !seen.insert(current) {
            return Err(RouterError::Visual(format!(
                "page {page_id:?} has a cyclic resource inheritance chain"
            )));
        }
        let page = document.get_dictionary(current).map_err(|error| {
            RouterError::Visual(format!(
                "page resource dictionary {current:?} is invalid: {error}"
            ))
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
    let content = Content::decode(content_bytes).map_err(|error| {
        RouterError::Visual(format!("content stream cannot be parsed: {error}"))
    })?;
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
        let subtype = xobject
            .dict
            .get(b"Subtype")
            .and_then(Object::as_name)
            .map_err(|error| {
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
                    Ok(form_resources) => Some(resolve_dictionary(
                        document,
                        form_resources,
                        "Form XObject resources",
                    )?),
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
            RouterError::Visual(format!(
                "Resources lacks XObject dictionary for {:?}: {error}",
                name
            ))
        })
        .and_then(|object| resolve_dictionary(document, object, "XObject resources"))?;
    let object = xobjects.get(name).map_err(|error| {
        RouterError::Visual(format!(
            "XObject resource {:?} cannot be resolved: {error}",
            name
        ))
    })?;
    let (object_id, object) = document.dereference(object).map_err(|error| {
        RouterError::Visual(format!(
            "XObject resource {:?} cannot be dereferenced: {error}",
            name
        ))
    })?;
    let stream = object.as_stream().map_err(|error| {
        RouterError::Visual(format!(
            "XObject resource {:?} is not a stream: {error}",
            name
        ))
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
    object
        .as_dict()
        .map_err(|error| RouterError::Visual(format!("{context} is not a dictionary: {error}")))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::{fixture, FixturePage};
    use lopdf::dictionary;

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

        let error = content_has_image(&document, b"/Loop Do", Some(&resources), &mut Vec::new(), 0);

        assert!(matches!(
            error,
            Err(RouterError::Visual(message)) if message.contains("recursion cycle")
        ));
    }
}
