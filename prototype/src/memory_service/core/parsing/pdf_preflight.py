"""Checks shared by isolated PDF candidate adapters."""


def has_form_fields(reader) -> bool:
    if "/AcroForm" in reader.root_object or "/XFA" in reader.root_object:
        return True
    for page in reader.pages:
        if "/Annots" not in page:
            continue
        annotations = page["/Annots"]
        if not isinstance(annotations, list):
            raise ValueError("PDF annotations are not an array")
        for reference in annotations:
            annotation = reference.get_object()
            if not isinstance(annotation, dict):
                raise ValueError("PDF annotation did not resolve to a dictionary")
            if annotation.get("/Subtype") == "/Widget":
                return True
    return False
