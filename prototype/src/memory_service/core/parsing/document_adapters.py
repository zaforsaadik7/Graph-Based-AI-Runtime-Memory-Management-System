"""Local parsers for PDF, Office documents, workbooks, and image metadata."""

from __future__ import annotations

import stat
import zipfile
from contextlib import ExitStack
from io import BytesIO
from pathlib import PurePosixPath
from typing import Any

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.xlsx_layout import workbook_layout


class DocumentAdapter:
    name = "local-document-parsers"
    version = "1.0.0"
    requires_isolation = True
    supported_routes = frozenset(
        {
            (InputFamily.PDF, "pdf"),
            (InputFamily.DOCUMENT, "docx"),
            (InputFamily.DOCUMENT, "pptx"),
            (InputFamily.TABLE, "xlsx"),
            (InputFamily.IMAGE, "png"),
            (InputFamily.IMAGE, "jpeg"),
            (InputFamily.IMAGE, "gif"),
            (InputFamily.IMAGE, "tiff"),
            (InputFamily.IMAGE, "bmp"),
            (InputFamily.IMAGE, "webp"),
            (InputFamily.IMAGE, "svg"),
        }
    )

    def __init__(self, limits: ParserLimits | None = None):
        self.limits = limits or ParserLimits()

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        subtype = context.detection.subtype
        if context.detection.family == InputFamily.PDF:
            return self._pdf(data, context)
        if subtype == "docx":
            return self._docx(data, context)
        if subtype == "pptx":
            return self._pptx(data, context)
        if subtype == "xlsx":
            return self._xlsx(data, context)
        if context.detection.family == InputFamily.IMAGE:
            return self._image(data, context)
        return AdapterOutput(
            status=ProcessingState.UNSUPPORTED,
            warnings=(f"unsupported_document_subtype:{subtype}",),
        )

    def _pdf(self, data: bytes, context: ParseContext) -> AdapterOutput:
        import pdfplumber
        from pdfminer.psexceptions import PSEOF
        from pdfplumber.utils.exceptions import PdfminerException

        try:
            document = pdfplumber.open(BytesIO(data))
        except (PSEOF, PdfminerException) as exc:
            # pdfplumber wraps reader exceptions raised while opening the PDF.
            if not isinstance(exc, PSEOF) and not (exc.args and isinstance(exc.args[0], PSEOF)):
                raise
            return AdapterOutput(
                status=ProcessingState.FAILED,
                warnings=("pdf_unexpected_eof",),
            )
        try:
            expected = len(document.pages)
            count = min(expected, self.limits.max_pages)
            blocks = []
            empty_pages = 0
            for page_index in range(count):
                page = document.pages[page_index]
                words = page.extract_words()
                page_text_count = 0
                for word_index, word in enumerate(words):
                    text = str(word.get("text", "")).strip()
                    if not text:
                        continue
                    page_text_count += 1
                    blocks.append(
                        _block(
                            context,
                            index=len(blocks),
                            kind="pdf_word",
                            text=text,
                            locator=Locator(
                                kind="pdf_page_region",
                                coordinates={
                                    "page_index": page_index,
                                    "page_number_one_based": page_index + 1,
                                    "bbox_points_top_left": [
                                        float(word["x0"]),
                                        float(word["top"]),
                                        float(word["x1"]),
                                        float(word["bottom"]),
                                    ],
                                    "page_width_points": float(page.width),
                                    "page_height_points": float(page.height),
                                    "word_index": word_index,
                                    "coordinate_frame": "pdfplumber page points; top-left origin",
                                },
                                original_label="word bounding box on original PDF page",
                            ),
                        )
                    )
                if not page_text_count:
                    empty_pages += 1
            skipped = max(0, expected - count)
            failed = empty_pages
            reasons = []
            if skipped:
                reasons.append("page_limit_reached")
            if empty_pages:
                reasons.append("pages_without_extractable_text_need_ocr_review")
            ledger = CompletenessLedger(
                unit_name="pdf_pages",
                expected=expected,
                attempted=count,
                completed=count - empty_pages,
                skipped=skipped,
                failed=failed,
                reasons=tuple(reasons),
                verifiable=True,
            )
            status = ProcessingState.PARTIAL if skipped or empty_pages else ProcessingState.COMPLETE
            warnings = tuple(reasons)
            return AdapterOutput(
                blocks=tuple(blocks),
                completeness=(ledger,),
                warnings=warnings,
                status=status,
            )
        except Exception as exc:
            if "password" in str(exc).lower() or "encrypted" in str(exc).lower():
                return _failed("encrypted_pdf_requires_password")
            raise
        finally:
            document.close()

    def _docx(self, data: bytes, context: ParseContext) -> AdapterOutput:
        from docx import Document
        from docx.oxml.table import CT_Tbl
        from docx.oxml.text.paragraph import CT_P
        from docx.table import Table
        from docx.text.paragraph import Paragraph

        _validate_office_container(data, self.limits)
        document = Document(BytesIO(data))
        blocks = []
        paragraph_index = 0
        table_index = 0
        order_index = 0
        for child in document.element.body.iterchildren():
            if isinstance(child, CT_P):
                paragraph = Paragraph(child, document)
                blocks.append(
                    _block(
                        context,
                        index=len(blocks),
                        kind="docx_paragraph",
                        text=paragraph.text,
                        locator=Locator(
                            kind="docx_paragraph",
                            coordinates={
                                "paragraph_index": paragraph_index,
                                "body_order_index": order_index,
                            },
                            original_label="document body paragraph order",
                        ),
                    )
                )
                paragraph_index += 1
            elif isinstance(child, CT_Tbl):
                table = Table(child, document)
                for row_index, row in enumerate(table.rows):
                    values = [cell.text for cell in row.cells]
                    blocks.append(
                        _block(
                            context,
                            index=len(blocks),
                            kind="docx_table_row",
                            text="\t".join(values),
                            value={
                                "table_index": table_index,
                                "row_index": row_index,
                                "cells": values,
                            },
                            locator=Locator(
                                kind="docx_table_row",
                                coordinates={
                                    "table_index": table_index,
                                    "row_index": row_index,
                                    "body_order_index": order_index,
                                },
                                original_label="document body table row",
                            ),
                        )
                    )
                table_index += 1
            order_index += 1
        image_count = len(document.inline_shapes)
        member_names = _office_member_names(data)
        image_count = max(image_count, sum(name.startswith("word/media/") for name in member_names))
        warnings = []
        if image_count:
            warnings.append(f"embedded_images_not_ocr_parsed:{image_count}")
        for prefix, label in (
            ("word/header", "header"),
            ("word/footer", "footer"),
            ("word/footnotes", "footnote"),
            ("word/endnotes", "endnote"),
            ("word/comments", "comment"),
        ):
            if any(name.startswith(prefix) for name in member_names):
                warnings.append(f"docx_{label}_part_not_parsed")
        ledger = _ledger("docx_body_elements", order_index, order_index, 0, warnings)
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=tuple(warnings),
            status=ProcessingState.PARTIAL if warnings else ProcessingState.COMPLETE,
        )

    def _pptx(self, data: bytes, context: ParseContext) -> AdapterOutput:
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE

        _validate_office_container(data, self.limits)
        presentation = Presentation(BytesIO(data))
        expected = len(presentation.slides)
        processed = min(expected, self.limits.max_pages)
        blocks = []
        warnings = []
        expected_shapes = 0
        parsed_shapes = 0
        for slide_index in range(processed):
            slide = presentation.slides[slide_index]
            for shape_index, shape in enumerate(slide.shapes):
                expected_shapes += 1
                if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
                    warnings.append(f"slide_{slide_index + 1}_picture_not_ocr_parsed")
                    continue
                if getattr(shape, "has_table", False):
                    table_rows = [[cell.text for cell in row.cells] for row in shape.table.rows]
                    blocks.append(
                        _block(
                            context,
                            index=len(blocks),
                            kind="pptx_table",
                            value={"rows": table_rows},
                            locator=_pptx_locator(slide_index, shape_index, shape),
                        )
                    )
                    parsed_shapes += 1
                elif getattr(shape, "has_text_frame", False):
                    parsed_shapes += 1
                    if not shape.text.strip():
                        continue
                    blocks.append(
                        _block(
                            context,
                            index=len(blocks),
                            kind="pptx_text",
                            text=shape.text,
                            locator=_pptx_locator(slide_index, shape_index, shape),
                        )
                    )
                else:
                    warnings.append(
                        f"slide_{slide_index + 1}_nontext_graphic_not_parsed:{shape.shape_type}"
                    )
        skipped = max(0, expected - processed)
        if skipped:
            warnings.append("slide_limit_reached")
        page_ledger = _ledger("pptx_slides", expected, processed, skipped, tuple(warnings))
        shape_ledger = CompletenessLedger(
            unit_name="pptx_shapes",
            expected=expected_shapes,
            attempted=expected_shapes,
            completed=parsed_shapes,
            skipped=expected_shapes - parsed_shapes,
            failed=0,
            reasons=tuple(warnings),
            verifiable=True,
        )
        status = ProcessingState.PARTIAL if warnings else ProcessingState.COMPLETE
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(page_ledger, shape_ledger),
            warnings=tuple(warnings),
            status=status,
        )

    def _xlsx(self, data: bytes, context: ParseContext) -> AdapterOutput:
        import openpyxl
        from openpyxl.cell.read_only import EmptyCell
        from openpyxl.utils.cell import get_column_letter

        _validate_office_container(data, self.limits)
        with zipfile.ZipFile(BytesIO(data)) as archive:
            layouts = workbook_layout(archive)
            member_names = archive.namelist()
        warnings = []
        if any(name.startswith("xl/charts/") for name in member_names):
            warnings.append("xlsx_charts_not_parsed")
        if any(name.startswith("xl/pivotTables/") for name in member_names):
            warnings.append("xlsx_pivot_tables_not_parsed")
        if any(name.startswith("xl/externalLinks/") for name in member_names):
            warnings.append("xlsx_external_links_not_followed")

        total_expected = sum(layout.slots for layout in layouts)
        admitted = []
        planned = 0
        for layout in layouts:
            planned += layout.slots
            if planned <= self.limits.max_workbook_cells:
                admitted.append(layout)
        skipped = sum(layout.slots for layout in layouts[len(admitted) :])
        blocks = []
        completed = 0
        if admitted:
            with ExitStack() as readers:
                workbooks = []
                for values_only in (False, True):
                    workbook = openpyxl.load_workbook(
                        BytesIO(data), read_only=True, data_only=values_only, keep_links=False
                    )
                    readers.callback(workbook.close)
                    # The pinned reader exposes the original worksheet part here.
                    # Verify both passes use the same parts and order as the safety scan.
                    identity = [
                        (sheet.title, sheet.sheet_state, sheet._worksheet_path)
                        for sheet in workbook.worksheets
                    ]
                    if identity != [(item.name, item.state, item.part) for item in layouts]:
                        raise ValueError("xlsx_reader_layout_mismatch")
                    workbooks.append(workbook)
                for sheet_index, layout in enumerate(admitted):
                    if layout.empty:
                        row_pairs = iter((((EmptyCell(),), (EmptyCell(),)),))
                    else:
                        row_streams = [
                            workbook[layout.name].iter_rows(
                                min_row=1, max_row=layout.height, min_col=1, max_col=layout.width
                            )
                            for workbook in workbooks
                        ]
                        row_pairs = zip(*row_streams, strict=True)
                    row_count = 0
                    for row_index, (row, value_row) in enumerate(row_pairs):
                        if row_index >= layout.height or len(row) != layout.width:
                            raise ValueError("xlsx_reader_grid_mismatch")
                        cells = []
                        for column_index, (cell, saved) in enumerate(
                            zip(row, value_row, strict=True)
                        ):
                            coordinate = f"{get_column_letter(column_index + 1)}{row_index + 1}"
                            present = not isinstance(cell, EmptyCell)
                            if present != (not isinstance(saved, EmptyCell)) or (
                                present
                                and (
                                    cell.coordinate != coordinate or saved.coordinate != coordinate
                                )
                            ):
                                raise ValueError("xlsx_reader_grid_mismatch")
                            is_formula = cell.data_type == "f"
                            cached_value = saved.value if is_formula else None
                            if is_formula and cached_value is None:
                                warnings.append("formula_cached_value_missing_or_not_calculated")
                            cells.append(
                                {
                                    "column_index": column_index,
                                    "cell_coordinate": coordinate,
                                    "cell_present": present,
                                    "formula_or_value": cell.value,
                                    "is_formula": is_formula,
                                    "cached_value": cached_value,
                                }
                            )
                        blocks.append(
                            _block(
                                context,
                                index=len(blocks),
                                kind="xlsx_row",
                                value={
                                    "sheet_name": layout.name,
                                    "sheet_index": sheet_index,
                                    "row_index": row_index,
                                    "sheet_state": layout.state,
                                    "cells": cells,
                                },
                                locator=Locator(
                                    kind="xlsx_row",
                                    coordinates={
                                        "sheet_name": layout.name,
                                        "sheet_index": sheet_index,
                                        "row_index": row_index,
                                        "row_number_one_based": row_index + 1,
                                    },
                                    original_label="workbook row; formulas are not recalculated",
                                ),
                            )
                        )
                        row_count += 1
                        completed += len(cells)
                    if row_count != layout.height:
                        raise ValueError("xlsx_reader_grid_mismatch")
                    if layout.state != "visible":
                        warnings.append(f"nonvisible_sheet_preserved:{layout.name}")
        warnings.extend("workbook_cell_limit_reached" for _ in layouts[len(admitted) :])
        ledger = CompletenessLedger(
            unit_name="xlsx_cells",
            expected=total_expected,
            attempted=completed,
            completed=completed,
            skipped=skipped,
            failed=0,
            reasons=tuple(warnings),
            verifiable=True,
        )
        status = ProcessingState.PARTIAL if warnings else ProcessingState.COMPLETE
        return AdapterOutput(
            blocks=tuple(blocks),
            completeness=(ledger,),
            warnings=tuple(warnings),
            status=status,
        )

    def _image(self, data: bytes, context: ParseContext) -> AdapterOutput:
        if context.detection.subtype == "svg":
            return _failed("svg_vector_content_preserved_but_not_rendered_or_ocr_parsed")
        from PIL import Image

        with Image.open(BytesIO(data)) as image:
            if image.width * image.height > self.limits.max_image_pixels:
                return _failed("image_pixel_limit_exceeded")
            if getattr(image, "n_frames", 1) > self.limits.max_frames:
                return _failed("image_frame_limit_exceeded")
            image.verify()
        with Image.open(BytesIO(data)) as image:
            value = {
                "format": image.format,
                "width": image.width,
                "height": image.height,
                "mode": image.mode,
                "frame_count": getattr(image, "n_frames", 1),
            }
        block = _block(
            context,
            index=0,
            kind="image_metadata",
            value=value,
            locator=Locator(
                kind="whole_image",
                coordinates={
                    "pixel_width": value["width"],
                    "pixel_height": value["height"],
                    "origin": "top_left",
                },
                original_label="image metadata; OCR/visual interpretation not enabled",
            ),
            warnings=("image_text_and_visual_semantics_not_parsed",),
        )
        return AdapterOutput(
            blocks=(block,),
            completeness=(
                CompletenessLedger(
                    unit_name="image_visual_content",
                    expected=1,
                    attempted=1,
                    completed=0,
                    skipped=1,
                    failed=0,
                    reasons=("ocr_or_vision_adapter_not_enabled",),
                    verifiable=True,
                ),
            ),
            warnings=("image_text_and_visual_semantics_not_parsed",),
            status=ProcessingState.PARTIAL,
        )


def _pptx_locator(slide_index: int, shape_index: int, shape: Any) -> Locator:
    return Locator(
        kind="pptx_shape",
        coordinates={
            "slide_index": slide_index,
            "slide_number_one_based": slide_index + 1,
            "shape_index": shape_index,
            "shape_id": shape.shape_id,
            "x_emu": shape.left,
            "y_emu": shape.top,
            "width_emu": shape.width,
            "height_emu": shape.height,
            "coordinate_unit": "EMU",
        },
        original_label="shape ID and position within slide",
    )


def _validate_office_container(data: bytes, limits: ParserLimits) -> None:
    """Reject risky ZIP metadata before Office libraries open any package member."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > limits.max_archive_members:
                raise ValueError("office_container_member_limit_exceeded")
            expanded_bytes = 0
            seen_names: set[str] = set()
            for member in members:
                if member.filename in seen_names:
                    raise ValueError("office_container_duplicate_member_name")
                seen_names.add(member.filename)
                if member.flag_bits & 0x1:
                    raise ValueError("office_container_encrypted_member_rejected")
                path = PurePosixPath(member.filename)
                if (
                    path.is_absolute()
                    or "\\" in member.filename
                    or any(part in {"", ".", ".."} for part in path.parts)
                    or (path.parts and ":" in path.parts[0])
                ):
                    raise ValueError("office_container_unsafe_member_path")
                mode = member.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError("office_container_link_member_rejected")
                expanded_bytes += member.file_size
                if expanded_bytes > limits.max_expanded_bytes:
                    raise ValueError("office_container_expanded_size_limit_exceeded")
                if member.file_size and not member.compress_size:
                    raise ValueError("office_container_invalid_compression_size")
                if (
                    member.compress_size
                    and member.file_size / member.compress_size > limits.max_compression_ratio
                ):
                    raise ValueError("office_container_compression_ratio_limit_exceeded")
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise ValueError("office_container_invalid_zip") from exc


def _office_member_names(data: bytes) -> tuple[str, ...]:
    with zipfile.ZipFile(BytesIO(data)) as archive:
        return tuple(member.filename for member in archive.infolist())


def _ledger(
    unit_name: str, expected: int, completed: int, skipped: int, reasons: tuple[str, ...]
) -> CompletenessLedger:
    attempted = completed
    return CompletenessLedger(
        unit_name=unit_name,
        expected=expected,
        attempted=attempted,
        completed=completed,
        skipped=skipped,
        failed=0,
        reasons=reasons,
        verifiable=True,
    )


def _failed(reason: str) -> AdapterOutput:
    return AdapterOutput(
        blocks=(),
        completeness=(),
        warnings=(reason,),
        status=ProcessingState.PARTIAL,
    )
