"""Offline Unstructured fast-PDF comparison, with source-bound element evidence."""

from __future__ import annotations

import hashlib
import math
from contextlib import contextmanager
from functools import partial
from importlib import import_module
from importlib.metadata import distribution
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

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
from memory_service.core.parsing.pdf_preflight import has_form_fields

UNSTRUCTURED_NAME = "unstructured-fast-pdf-evaluation"
UNSTRUCTURED_VERSION = "0.27.39"
_ROUTE = (InputFamily.PDF, "pdf")
_FRAME = "display CropBox PDF user units; top-left origin"
_NO_TEXT = "pdf_page_no_text_returned"
_NO_BOX = "pdf_element_location_unavailable"
_PAGE_LIMIT = "page_limit_reached"
_OUTPUT_LIMIT = "adapter_output_byte_limit_reached"
_DOCUMENT_STATES = {
    "pdf_password_required": ProcessingState.UNSUPPORTED,
    "pdf_form_fields_out_of_scope": ProcessingState.UNSUPPORTED,
    "pdf_preflight_failed": ProcessingState.FAILED,
    "pdf_no_pages": ProcessingState.FAILED,
    "pdf_extraction_failed": ProcessingState.FAILED,
}


class UnstructuredRuntimeError(RuntimeError):
    """The verified local PDF package could not load."""


def _document_result(reason: str) -> AdapterOutput:
    return AdapterOutput(status=_DOCUMENT_STATES[reason], warnings=(reason,))


def _result(context, total, attempted, completed, reasons) -> AdapterOutput:
    partitioned = 0 if _PAGE_LIMIT in reasons else total
    return AdapterOutput(
        blocks=context.partial_output_blocks(),
        status=ProcessingState.PARTIAL if reasons else ProcessingState.COMPLETE,
        warnings=tuple(reasons),
        completeness=(
            CompletenessLedger(
                unit_name="pdf_evidence_pages", expected=total, attempted=attempted,
                completed=completed, skipped=total - attempted, failed=attempted - completed,
                reasons=tuple(reasons), verifiable=True,
            ),
            CompletenessLedger(
                unit_name="pdf_partitioned_pages", expected=total, attempted=partitioned,
                completed=partitioned, skipped=total - partitioned, failed=0,
                reasons=() if partitioned else (_PAGE_LIMIT,), verifiable=True,
            ),
        ),
    )


def _load_verified_package(package: str, root: Path, version: str | None = None):
    try:
        installed = distribution(package.replace("_", "-"))
        if (
            (version and installed.version != version)
            or installed.locate_file("").resolve() != root
        ):
            raise ValueError("package differs from the verified runtime")
        module = import_module(package)
        if not Path(module.__file__).resolve().is_relative_to(root):
            raise ValueError("package modules lie outside the verified runtime")
        return module
    except (ImportError, TypeError, AttributeError, OSError, RuntimeError, ValueError) as exc:
        raise UnstructuredRuntimeError("Unstructured package could not load") from exc


def _supported_page_size(page) -> tuple[float, float] | None:
    media = tuple(float(v) for v in page.mediabox)
    crop = tuple(float(v) for v in page.cropbox)
    if (
        media == crop and media[:2] == (0, 0) and page.rotation % 360 == 0
        and all(0 < side < math.inf for side in media[2:])
    ):
        return media[2], media[3]
    return None


def _valid_box(box, width, height) -> bool:
    return (
        type(width) in (float, int) and type(height) in (float, int)
        and 0 < width < math.inf and 0 < height < math.inf
        and isinstance(box, list) and len(box) == 4
        and all(type(v) in (int, float) and 0 <= v < math.inf for v in box)
        and box[0] < box[2] <= width and box[1] < box[3] <= height
    )


def _region(element, size) -> dict:
    coordinates = element.metadata.coordinates
    if size is None or coordinates is None or not coordinates.points or coordinates.system is None:
        return {}
    width, height = size
    system = coordinates.system
    # Upstream calls this PixelSpace, but its dimensions come from the PDFMiner layout.
    if (system.width, system.height) != size or type(system).__name__ != "PixelSpace":
        return {}
    points = coordinates.points
    if len(points) != 4 or any(
        not isinstance(point, (list, tuple)) or len(point) != 2
        or not all(type(v) in (int, float) and 0 <= v < math.inf for v in point)
        for point in points
    ):
        return {}
    xs, ys = zip(*points, strict=True)
    left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
    box = [left, top, right, bottom]
    if not _valid_box(box, width, height) or set(map(tuple, points)) != {
        (left, top), (left, bottom), (right, top), (right, bottom),
    }:
        return {}
    return {
        "bbox_user_units_top_left": box, "page_width_user_units": width,
        "page_height_user_units": height, "coordinate_frame": _FRAME,
    }


@contextmanager
def _pdfminer_workdir(scratch_root: Path):
    directory = scratch_root / f"unstructured-pdf-{uuid4().hex}"
    # Python's Windows tempfile uses mode 0700, which excludes the restricted
    # AppContainer token from its own subdirectory. Inherit this private root's ACL.
    directory.mkdir()
    # Keep repaired files until the supervisor has reaped this one-request worker.
    yield str(directory)


class UnstructuredPdfAdapter:
    name = UNSTRUCTURED_NAME
    version = UNSTRUCTURED_VERSION
    requires_isolation = True
    supported_routes = frozenset({_ROUTE})

    def __init__(self, limits: ParserLimits, package_root: Path, scratch_root: Path) -> None:
        self.limits = limits
        self.package_root = package_root
        self.scratch_root = scratch_root

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        pypdf = _load_verified_package("pypdf", self.package_root)
        try:
            reader = pypdf.PdfReader(BytesIO(data), strict=True)
            if reader.is_encrypted:
                return _document_result("pdf_password_required")
            total = len(reader.pages)
            if total == 0:
                return _document_result("pdf_no_pages")
            if total > self.limits.max_pages:
                return _result(context, total, 0, 0, (_PAGE_LIMIT,))
            if has_form_fields(reader):
                return _document_result("pdf_form_fields_out_of_scope")
            sizes = [_supported_page_size(page) for page in reader.pages]
        except (
            pypdf.errors.PyPdfError, AttributeError, KeyError, TypeError,
            ValueError, RecursionError,
        ):
            return _document_result("pdf_preflight_failed")

        # Reuse the installed model version required by this upstream release. The host verifies
        # the model files before launch; a missing model may not trigger an on-demand install.
        _load_verified_package("en_core_web_sm", self.package_root, "3.8.0")
        _load_verified_package("unstructured", self.package_root, UNSTRUCTURED_VERSION)
        try:
            partition_pdf = import_module("unstructured.partition.pdf").partition_pdf
            pdfminer_utils = import_module("unstructured.partition.pdf_image.pdfminer_utils")
            errors = import_module("unstructured.errors")
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise UnstructuredRuntimeError("Unstructured PDF strategy could not load") from exc
        upstream_tempfile = pdfminer_utils.tempfile
        pdfminer_utils.tempfile = SimpleNamespace(
            TemporaryDirectory=partial(_pdfminer_workdir, self.scratch_root)
        )
        try:
            elements = partition_pdf(
                file=BytesIO(data), strategy="fast", include_page_breaks=True, sort_mode="basic",
                infer_table_structure=False, extract_images_in_pdf=False,
                languages=["eng"], detect_language_per_element=False,
            )
        except (
            errors.UnprocessableEntityError, pypdf.errors.PyPdfError,
            KeyError, OSError, TypeError, ValueError, RecursionError,
        ):
            return _document_result("pdf_extraction_failed")
        finally:
            pdfminer_utils.tempfile = upstream_tempfile
        return self._evidence(elements, sizes, context)

    @staticmethod
    def _evidence(elements, sizes, context: ParseContext) -> AdapterOutput:
        pages = [[] for _ in sizes]
        page_no = 1
        for element in elements:
            if page_no > len(pages):
                return _document_result("pdf_extraction_failed")
            if element.category == "PageBreak":
                if element.text != "":
                    return _document_result("pdf_extraction_failed")
                page_no += 1
                continue
            number = element.metadata.page_number
            if type(number) is not int or number != page_no or not isinstance(element.text, str):
                return _document_result("pdf_extraction_failed")
            if element.text.strip():
                pages[number - 1].append(element)
        if page_no != len(pages) + 1:
            # The upstream extractor can swallow a decode or NLP failure and return [].
            return _document_result("pdf_extraction_failed")

        index = attempted = completed = 0
        reasons = {}
        for number, page in enumerate(pages, 1):
            attempted += 1
            coordinates = {"page_index": number - 1, "page_number_one_based": number}
            missing_box = False
            try:
                for order, element in enumerate(page):
                    region = _region(element, sizes[number - 1])
                    _block(
                        context, index=index, kind="pdf_text_element", text=element.text,
                        value={"category": element.category},
                        locator=Locator(
                            kind="pdf_page_region" if region else "pdf_page",
                            coordinates={**coordinates, "element_index": order, **region},
                            original_label="Unstructured text element on the original PDF page",
                        ),
                    )
                    index += 1
                    if not region:
                        missing_box = True
                        reasons[_NO_BOX] = None
                if not page:
                    _block(
                        context, index=index, kind="pdf_page_status", value={"status": _NO_TEXT},
                        locator=Locator(kind="pdf_page", coordinates=coordinates),
                    )
                    index += 1
                    reasons[_NO_TEXT] = None
                elif not missing_box:
                    completed += 1
            except ParserOutputBudgetExceeded:
                reasons[_OUTPUT_LIMIT] = None
                break
        return _result(context, len(pages), attempted, completed, reasons)


def verify_unstructured_response(data, detection: Detection, output, name, version, limits):
    if not detection.supported or (detection.family, detection.subtype) != _ROUTE:
        if (name, version) == ("unsupported-content-router", "0.1.0") and (
            output.status == ProcessingState.UNSUPPORTED and not output.blocks
            and not output.completeness
        ):
            return
        raise ValueError("Unstructured returned evidence for a non-PDF route")
    if (name, version) != (UNSTRUCTURED_NAME, UNSTRUCTURED_VERSION):
        raise ValueError("Unstructured returned the wrong parser identity")
    if not output.completeness:
        if not output.blocks and len(output.warnings) == 1 and (
            _DOCUMENT_STATES.get(output.warnings[0]) == output.status
        ):
            return
        raise ValueError("Unstructured returned an invalid document result")
    if len(output.completeness) != 2:
        raise ValueError("Unstructured returned an invalid number of page ledgers")
    ledger, partitioned = output.completeness
    stopped = _OUTPUT_LIMIT in ledger.reasons
    expected_status = ProcessingState.PARTIAL if ledger.reasons else ProcessingState.COMPLETE
    if (
        ledger.unit_name != "pdf_evidence_pages" or ledger.expected is None or not ledger.expected
        or not ledger.verifiable or ledger.reasons != output.warnings
        or ledger.expected != ledger.attempted + ledger.skipped
        or ledger.attempted != ledger.completed + ledger.failed
        or output.status != expected_status or len(set(ledger.reasons)) != len(ledger.reasons)
    ):
        raise ValueError("Unstructured returned inconsistent page accounting")
    over_page_limit = ledger.expected > limits.max_pages
    decoded = 0 if over_page_limit else ledger.expected
    if partitioned != CompletenessLedger(
        unit_name="pdf_partitioned_pages", expected=ledger.expected, attempted=decoded,
        completed=decoded, skipped=ledger.expected - decoded, failed=0,
        reasons=(_PAGE_LIMIT,) if over_page_limit else (), verifiable=True,
    ):
        raise ValueError("Unstructured returned inconsistent partitioned page accounting")
    if over_page_limit:
        if ledger.reasons == (_PAGE_LIMIT,) and not ledger.attempted and not output.blocks:
            return
        raise ValueError("Unstructured did not honor the page limit")
    if not ledger.attempted or (not stopped and ledger.attempted != ledger.expected):
        raise ValueError("Unstructured returned an unexplained page count")

    digest = hashlib.sha256(data).hexdigest()
    missing_boxes, empty_pages, text_pages = set(), set(), set()
    frame_sizes = {}
    last_page, next_index = 0, 0
    for block in output.blocks:
        coords = block.locator.coordinates
        page = coords.get("page_number_one_based")
        if (
            type(page) is not int or not max(1, last_page) <= page <= ledger.attempted
            or type(coords.get("page_index")) is not int or coords["page_index"] != page - 1
            or block.source_digest.algorithm != "sha256" or block.source_digest.value != digest
        ):
            raise ValueError("Unstructured returned an invalid page or source digest")
        if page in empty_pages:
            raise ValueError("Unstructured returned contradictory page evidence")
        if page != last_page:
            last_page, next_index = page, 0
        if (
            block.kind == "pdf_page_status" and block.locator.kind == "pdf_page"
            and block.value == {"status": _NO_TEXT} and block.text is None
            and page not in text_pages and len(coords) == 2
        ):
            empty_pages.add(page)
            continue
        if (
            block.kind != "pdf_text_element" or not block.text or not block.text.strip()
            or type(coords.get("element_index")) is not int or coords["element_index"] != next_index
            or not isinstance(block.value, dict) or set(block.value) != {"category"}
            or not isinstance(block.value["category"], str)
            or block.value["category"] == "PageBreak"
        ):
            raise ValueError("Unstructured returned an invalid text element")
        text_pages.add(page)
        next_index += 1
        if block.locator.kind == "pdf_page" and len(coords) == 3:
            missing_boxes.add(page)
            continue
        width, height = coords.get("page_width_user_units"), coords.get("page_height_user_units")
        if (
            block.locator.kind != "pdf_page_region" or coords.get("coordinate_frame") != _FRAME
            or not _valid_box(coords.get("bbox_user_units_top_left"), width, height)
            or frame_sizes.setdefault(page, (width, height)) != (width, height)
        ):
            raise ValueError("Unstructured returned an invalid element location")

    incomplete = {ledger.attempted} if stopped else set()
    observed = ({_NO_BOX} if missing_boxes else set()) | ({_NO_TEXT} if empty_pages else set())
    if stopped:
        observed.add(_OUTPUT_LIMIT)
    if (
        set(ledger.reasons) != observed or incomplete & empty_pages
        or text_pages | empty_pages | incomplete != set(range(1, ledger.attempted + 1))
        or len(text_pages - missing_boxes - incomplete) != ledger.completed
    ):
        raise ValueError("Unstructured returned unsupported page accounting")
