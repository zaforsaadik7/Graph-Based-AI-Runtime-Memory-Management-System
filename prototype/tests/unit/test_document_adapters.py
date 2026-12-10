from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from memory_service.core.contracts import ContentDigest, ProcessingState, Provenance, SourceItem
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.document_adapters import (
    DocumentAdapter,
    _validate_office_container,
)
from memory_service.core.parsing.models import InputFamily, ParseContext, ParserLimits


def _context(data: bytes, family: InputFamily, subtype: str, filename: str) -> ParseContext:
    source = SourceItem(
        source_id="source:document-fixture",
        scope_id="scope:fixture",
        payload_ref="filecas://fixture",
        declared_media_type="application/octet-stream",
        recorded_at="2026-12-03T00:00:00Z",
        provenance=Provenance(kind="fixture"),
        content_digest=ContentDigest(algorithm="sha256", value=sha256(data).hexdigest()),
        source_metadata={"filename": filename},
    )
    detected = detect_input(
        data,
        declared_media_type=source.declared_media_type,
        source_metadata=source.source_metadata,
    ).model_copy(update={"family": family, "subtype": subtype, "supported": True})
    return ParseContext(
        source_id=source.source_id,
        scope_id=source.scope_id,
        digest=source.content_digest,
        run_id="processing-run:fixture",
        parser_version="test-document-adapter.v1",
        source=source,
        detection=detected,
    )


def test_pdf_exposes_page_and_region_provenance():
    pytest.importorskip("pdfplumber")
    data = (
        Path(__file__).parents[3]
        / "data"
        / "prototype_corpus"
        / "sources"
        / "documents"
        / "fieldnote_release.pdf"
    ).read_bytes()

    output = DocumentAdapter().parse(data, _context(data, InputFamily.PDF, "pdf", "case.pdf"))

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].text == "Fieldnote"
    assert output.blocks[0].locator.coordinates["page_number_one_based"] == 1
    assert output.blocks[0].locator.coordinates["coordinate_frame"].startswith("pdfplumber")
    assert output.completeness[0].is_complete()


def test_pdf_unrelated_wrapped_error_does_not_become_truncation(monkeypatch):
    import pdfplumber
    from pdfplumber.utils.exceptions import PdfminerException

    def fail_open(_stream):
        raise PdfminerException(ValueError("Unexpected EOF"))

    monkeypatch.setattr(pdfplumber, "open", fail_open)
    data = b"%PDF-1.4"
    with pytest.raises(PdfminerException):
        DocumentAdapter().parse(data, _context(data, InputFamily.PDF, "pdf", "control.pdf"))


def test_docx_preserves_body_order_and_table_cells():
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_paragraph("Opening paragraph")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Name"
    table.cell(0, 1).text = "Value"
    document.add_paragraph("Closing paragraph")
    buffer = BytesIO()
    document.save(buffer)
    data = buffer.getvalue()

    output = DocumentAdapter().parse(
        data, _context(data, InputFamily.DOCUMENT, "docx", "record.docx")
    )

    assert output.status == ProcessingState.COMPLETE
    assert [block.kind for block in output.blocks] == [
        "docx_paragraph",
        "docx_table_row",
        "docx_paragraph",
    ]
    assert output.blocks[1].value["cells"] == ["Name", "Value"]
    assert [block.locator.coordinates["body_order_index"] for block in output.blocks] == [0, 1, 2]


def test_pptx_preserves_slide_and_shape_locations():
    pytest.importorskip("pptx")
    from pptx import Presentation
    from pptx.util import Inches

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    shape = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    shape.text = "Slide note"
    buffer = BytesIO()
    presentation.save(buffer)
    data = buffer.getvalue()

    output = DocumentAdapter().parse(
        data, _context(data, InputFamily.DOCUMENT, "pptx", "slides.pptx")
    )

    assert output.status == ProcessingState.COMPLETE
    assert output.blocks[0].text == "Slide note"
    assert output.blocks[0].locator.coordinates["slide_number_one_based"] == 1
    assert output.blocks[0].locator.coordinates["coordinate_unit"] == "EMU"


def test_xlsx_keeps_formula_and_cached_value_fields_and_honors_cell_cap():
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Budget"
    sheet.append(["Item", "Amount", "Total"])
    sheet.append(["Rent", 1000, "=B2"])
    buffer = BytesIO()
    workbook.save(buffer)
    data = buffer.getvalue()

    output = DocumentAdapter(ParserLimits(max_workbook_cells=6)).parse(
        data, _context(data, InputFamily.TABLE, "xlsx", "budget.xlsx")
    )

    assert output.status == ProcessingState.PARTIAL
    formula_cell = output.blocks[1].value["cells"][2]
    assert formula_cell["formula_or_value"] == "=B2"
    assert formula_cell["is_formula"] is True
    assert formula_cell["cached_value"] is None
    assert "formula_cached_value_missing_or_not_calculated" in output.warnings
    assert output.completeness[0].expected == 6
    assert output.completeness[0].attempted == 6

    limited = DocumentAdapter(ParserLimits(max_workbook_cells=5)).parse(
        data, _context(data, InputFamily.TABLE, "xlsx", "budget.xlsx")
    )
    assert limited.status == ProcessingState.PARTIAL
    assert limited.completeness[0].skipped == 6
    assert "workbook_cell_limit_reached" in limited.warnings


def test_image_metadata_is_not_misreported_as_ocr_or_visual_understanding():
    image_module = pytest.importorskip("PIL.Image")
    image = image_module.new("RGB", (12, 8), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()

    output = DocumentAdapter().parse(data, _context(data, InputFamily.IMAGE, "png", "image.png"))

    assert output.status == ProcessingState.PARTIAL
    assert output.blocks[0].value["width"] == 12
    assert output.completeness[0].completed == 0
    assert "image_text_and_visual_semantics_not_parsed" in output.warnings


def test_office_zip_preflight_rejects_traversal_before_library_open():
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("../outside.xml", "unsafe")

    with pytest.raises(ValueError, match="unsafe_member_path"):
        _validate_office_container(buffer.getvalue(), ParserLimits())


def test_office_zip_preflight_rejects_excessive_compression_ratio():
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", "A" * 100_000)

    with pytest.raises(ValueError, match="compression_ratio_limit"):
        _validate_office_container(buffer.getvalue(), ParserLimits(max_compression_ratio=10))


def test_image_pixel_limit_stops_before_pixel_decoding():
    image_module = pytest.importorskip("PIL.Image")
    image = image_module.new("RGB", (12, 8), "white")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()

    output = DocumentAdapter(ParserLimits(max_image_pixels=20)).parse(
        data, _context(data, InputFamily.IMAGE, "png", "image.png")
    )

    assert output.status == ProcessingState.PARTIAL
    assert output.blocks == ()
    assert "image_pixel_limit_exceeded" in output.warnings
