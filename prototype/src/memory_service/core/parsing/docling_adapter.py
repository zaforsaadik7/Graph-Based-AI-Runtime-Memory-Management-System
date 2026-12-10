"""Evaluation-only extraction of embedded PDF words and page evidence."""

from __future__ import annotations

import hashlib
import math
from importlib import import_module
from importlib.metadata import distribution
from importlib.util import find_spec
from io import BytesIO
from pathlib import Path

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    InputFamily,
    ParseContext,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded

DOCLING_NAME = "docling-parse-pdf-evaluation"
DOCLING_VERSION = "7.28.0"
_FRAME = "display CropBox PDF user units; top-left origin"
_ROUTE = (InputFamily.PDF, "pdf")
_PAGE_FAILURES = {
    "pdf_page_decode_failed", "pdf_raster_page_requires_ocr", "pdf_page_without_embedded_text",
    "pdf_word_location_unavailable",
}
_DOCUMENT_FAILURES = {
    "pdf_password_required": ProcessingState.UNSUPPORTED,
    "pdf_document_load_failed": ProcessingState.FAILED,
    "pdf_no_pages": ProcessingState.FAILED,
}
_PAGE_LIMIT = "page_limit_reached"
_OUTPUT_LIMIT = "adapter_output_byte_limit_reached"


class DoclingRuntimeError(RuntimeError):
    """The pinned PDF parser could not be loaded in the candidate worker."""


def _load_docling(package_root: Path):
    try:
        dist = distribution("docling-parse")
        spec = find_spec("docling_parse")
        if (
            dist.version != DOCLING_VERSION
            or Path(dist.locate_file("")).resolve() != package_root
            or spec is None
            or spec.origin is None
            or not Path(spec.origin).resolve().is_relative_to(package_root)
        ):
            raise DoclingRuntimeError("Docling package differs from the pinned runtime")
        return import_module("docling_parse.pdf_parser"), import_module("docling_parse.pdf_errors")
    except (ImportError, AttributeError, OSError, RuntimeError, ValueError) as exc:
        raise DoclingRuntimeError("Docling PDF parser could not load") from exc


def _valid_geometry(width, height, box) -> bool:
    if not all(type(v) in (int, float) and 0 < v < math.inf for v in (width, height)):
        return False
    if not isinstance(box, list) or len(box) != 4:
        return False
    if not all(type(v) in (int, float) and 0 <= v < math.inf for v in box):
        return False
    left, top, right, bottom = box
    return 0 <= left < right <= width and 0 <= top < bottom <= height


def _page_status(total, attempted, failed, reasons) -> ProcessingState:
    if not reasons:
        return ProcessingState.COMPLETE
    if attempted == failed == total and set(reasons) == {"pdf_page_decode_failed"}:
        return ProcessingState.FAILED
    return ProcessingState.PARTIAL


class DoclingPdfAdapter:
    name = DOCLING_NAME
    version = DOCLING_VERSION
    requires_isolation = True
    supported_routes = frozenset({_ROUTE})

    def __init__(self, limits: ParserLimits, package_root: Path) -> None:
        self.limits = limits
        self.package_root = package_root

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        api, errors = _load_docling(self.package_root)
        config = api.ContentConfig(
            char_cells_content_level=api.ContentLevel.SKIP,
            word_cells_content_level=api.ContentLevel.COMPUTE_AND_MATERIALIZE,
            line_cells_content_level=api.ContentLevel.SKIP,
            shapes_content_level=api.ContentLevel.SKIP,
            bitmaps_content_level=api.ContentLevel.COMPUTE_AND_MATERIALIZE,
            include_bitmap_bytes=False,
        )
        try:
            parser = api.DoclingPdfParser(loglevel="fatal")
        except (RuntimeError, OSError) as exc:
            raise DoclingRuntimeError("Docling native parser could not start") from exc
        try:
            document = parser.load(
                BytesIO(data), lazy=True, boundary_type=api.PdfPageBoundaryType.CROP_BOX,
                content_config=config,
            )
        except errors.PdfPasswordError:
            return AdapterOutput(
                status=ProcessingState.UNSUPPORTED, warnings=("pdf_password_required",)
            )
        except errors.PdfLoadError:
            return AdapterOutput(
                status=ProcessingState.FAILED, warnings=("pdf_document_load_failed",)
            )

        try:
            return self._pages(document, context)
        finally:
            document.unload()

    def _pages(self, document, context: ParseContext) -> AdapterOutput:
        total = document.number_of_pages()
        if total <= 0:
            return AdapterOutput(status=ProcessingState.FAILED, warnings=("pdf_no_pages",))
        limit = min(total, self.limits.max_pages)
        attempted, completed, failed, block_count = 0, 0, 0, 0
        reasons = {}
        for page_no in range(1, limit + 1):
            attempted += 1
            try:
                try:
                    page = document.get_page(page_no)
                except (RuntimeError, ValueError):
                    page = None
                if page is None:
                    issue = "pdf_page_decode_failed"
                else:
                    block_count, issue = self._words(page, page_no, context, block_count)
                if issue is None:
                    completed += 1
                else:
                    reasons[issue] = None
                    _block(
                        context, index=block_count, kind="pdf_page_status",
                        locator=Locator(
                            kind="pdf_page",
                            coordinates={
                                "page_index": page_no - 1, "page_number_one_based": page_no,
                            },
                            original_label="Original PDF page",
                        ),
                        value={"status": issue},
                    )
                    block_count += 1
                    failed += 1
            except ParserOutputBudgetExceeded:
                failed += 1
                reasons[_OUTPUT_LIMIT] = None
                break
            finally:
                document.unload_pages((page_no, page_no + 1))
                # The document cache and this loop each hold a page reference.
                page = None

        if total > limit:
            reasons[_PAGE_LIMIT] = None
        return AdapterOutput(
            blocks=context.partial_output_blocks(),
            completeness=(CompletenessLedger(
                unit_name="pdf_pages", expected=total, attempted=attempted,
                completed=completed, skipped=total - attempted, failed=failed,
                reasons=tuple(reasons), verifiable=True,
            ),),
            warnings=tuple(reasons),
            status=_page_status(total, attempted, failed, reasons),
        )

    @staticmethod
    def _words(page, page_no: int, context: ParseContext, block_count: int):
        boundary = page.dimension.rect.to_bounding_box()
        width, height = float(boundary.width), float(boundary.height)
        found_text = False
        lost_location = False
        for index, cell in enumerate(page.word_cells):
            if not cell.text.strip():
                continue
            found_text = True
            top_left = cell.rect.to_bounding_box().to_top_left_origin(height)
            box = [float(top_left.l), float(top_left.t), float(top_left.r), float(top_left.b)]
            if not _valid_geometry(width, height, box):
                lost_location = True
                continue
            _block(
                context, index=block_count, kind="pdf_word", text=cell.text,
                locator=Locator(
                    kind="pdf_page_region",
                    coordinates={
                        "page_index": page_no - 1, "page_number_one_based": page_no,
                        "bbox_user_units_top_left": box, "page_width_user_units": width,
                        "page_height_user_units": height, "word_index": index,
                        "coordinate_frame": _FRAME,
                    },
                    original_label="Embedded word on the displayed PDF page",
                ),
            )
            block_count += 1
        if lost_location:
            return block_count, "pdf_word_location_unavailable"
        if found_text:
            return block_count, None
        if page.bitmap_resources:
            return block_count, "pdf_raster_page_requires_ocr"
        return block_count, "pdf_page_without_embedded_text"


def verify_docling_response(
    data: bytes, detection: Detection, output: AdapterOutput, name: str, version: str,
    limits: ParserLimits,
) -> None:
    is_pdf = detection.supported and (detection.family, detection.subtype) == _ROUTE
    if not is_pdf:
        if (name, version) == ("unsupported-content-router", "0.1.0") and (
            output.status == ProcessingState.UNSUPPORTED and not output.blocks
        ):
            return
        raise ValueError("Docling returned evidence for a non-PDF route")
    if (name, version) != (DOCLING_NAME, DOCLING_VERSION):
        raise ValueError("Docling candidate response has the wrong parser identity")
    if not output.completeness:
        if (
            not output.blocks and len(output.warnings) == 1
            and _DOCUMENT_FAILURES.get(output.warnings[0]) == output.status
        ):
            return
        raise ValueError("Docling candidate response is missing page accounting")
    if len(output.completeness) != 1 or output.status not in (
        ProcessingState.COMPLETE, ProcessingState.PARTIAL, ProcessingState.FAILED
    ):
        raise ValueError("Docling candidate response has an invalid result status")

    ledger = output.completeness[0]
    stopped = _OUTPUT_LIMIT in ledger.reasons
    if (
        ledger.unit_name != "pdf_pages" or ledger.expected is None
        or ledger.attempted + ledger.skipped != ledger.expected
        or ledger.completed + ledger.failed != ledger.attempted
        or not 0 < ledger.attempted <= limits.max_pages
        or not ledger.verifiable or ledger.reasons != output.warnings
        or not set(ledger.reasons) <= _PAGE_FAILURES | {_PAGE_LIMIT, _OUTPUT_LIMIT}
        or (_PAGE_LIMIT in ledger.reasons) != (ledger.expected > limits.max_pages)
        or (not stopped and ledger.attempted != min(ledger.expected, limits.max_pages))
        or output.status != _page_status(
            ledger.expected, ledger.attempted, ledger.failed, ledger.reasons
        )
        or (output.status == ProcessingState.COMPLETE) != ledger.is_complete()
    ):
        raise ValueError("Docling candidate response has inconsistent page accounting")

    digest = hashlib.sha256(data).hexdigest()
    last_page = 0
    dimensions = {}
    last_word = {}
    page_states = {}
    for block in output.blocks:
        coords = block.locator.coordinates
        page = coords.get("page_number_one_based")
        page_index = coords.get("page_index")
        if (
            type(page) is not int or type(page_index) is not int
            or not max(1, last_page) <= page <= ledger.attempted or page_index != page - 1
            or block.source_digest.algorithm != "sha256" or block.source_digest.value != digest
        ):
            raise ValueError("Docling candidate response has an invalid page or source digest")
        if page in page_states:
            raise ValueError("Docling candidate response has inconsistent page evidence")
        last_page = page
        if block.kind == "pdf_word" and block.locator.kind == "pdf_page_region":
            width = coords.get("page_width_user_units")
            height = coords.get("page_height_user_units")
            box = coords.get("bbox_user_units_top_left")
            index = coords.get("word_index")
            if (
                not _valid_geometry(width, height, box)
                or not block.text or not block.text.strip()
                or coords.get("coordinate_frame") != _FRAME
                or type(index) is not int or index <= last_word.get(page, -1)
                or dimensions.setdefault(page, (width, height)) != (width, height)
            ):
                raise ValueError("Docling candidate response has an invalid word location")
            last_word[page] = index
        elif block.kind == "pdf_page_status" and block.locator.kind == "pdf_page":
            issue = block.value.get("status") if isinstance(block.value, dict) else None
            if (
                block.text is not None or not isinstance(issue, str)
                or issue not in _PAGE_FAILURES or issue not in ledger.reasons
                or (page in last_word and issue != "pdf_word_location_unavailable")
            ):
                raise ValueError("Docling candidate response has an invalid page status")
            page_states[page] = issue
        else:
            raise ValueError("Docling candidate response has an invalid evidence type")

    incomplete_page = {ledger.attempted} if stopped else set()
    successful_pages = set(last_word) - page_states.keys() - incomplete_page
    if len(successful_pages) != ledger.completed or len(page_states) + stopped != ledger.failed:
        raise ValueError("Docling candidate response is missing evidence for counted pages")
    if not stopped and set(page_states.values()) != _PAGE_FAILURES.intersection(ledger.reasons):
        raise ValueError("Docling candidate response reports unobserved page failures")
