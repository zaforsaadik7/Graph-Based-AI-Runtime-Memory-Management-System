"""Evaluation adapter for the public DocVortex native PDF predictor."""

from __future__ import annotations

import math
import sys
from contextlib import contextmanager
from hashlib import sha256
from importlib import import_module
from importlib.abc import MetaPathFinder
from importlib.metadata import distribution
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
from memory_service.core.parsing.pdf_preflight import has_form_fields

DOCVORTEX_NAME = "docvortex-native-pdf-evaluation"
DOCVORTEX_VERSION = "0.7.2"
_PYPDF_VERSION = "7.3.0"
_ROUTE = (InputFamily.PDF, "pdf")
_FRAME = "normalized display CropBox; top-left origin"
_TEXT_TYPES = frozenset(
    {
        "text",
        "doc_title",
        "paragraph_title",
        "header",
        "footer",
        "page_number",
        "footnote",
        "caption",
        "code",
    }
)
_TEXT_SPANS = frozenset({"text", "code_inline"})
_RASTER = "pdf_raster_region_not_transcribed"
_VISUAL = "pdf_visual_content_not_interpreted"
_CONTENT = "pdf_unrepresented_page_content"
_BOX = "pdf_block_location_unavailable"
_PAGE_LIMIT = "page_limit_reached"
_OUTPUT_LIMIT = "adapter_output_byte_limit_reached"
_PAGE_REASONS = frozenset({_RASTER, _VISUAL, _CONTENT, _BOX})
_DOCUMENT_STATES = {
    "pdf_password_required": ProcessingState.UNSUPPORTED,
    "pdf_form_fields_out_of_scope": ProcessingState.UNSUPPORTED,
    "pdf_preflight_failed": ProcessingState.FAILED,
    "pdf_no_pages": ProcessingState.FAILED,
    "pdf_native_analysis_failed": ProcessingState.FAILED,
}
_PDF_ERRORS = (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError)
_REGION_KEYS = {
    "bbox_normalized_top_left",
    "page_width_user_units",
    "page_height_user_units",
    "coordinate_frame",
}


class DocVortexRuntimeError(RuntimeError):
    """The verified native-only runtime could not run as configured."""


class _ModelImportBlocker(MetaPathFinder):
    blocked_roots = frozenset({"magika", "onnxruntime"})

    def __init__(self) -> None:
        self.attempted = False

    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] in self.blocked_roots:
            self.attempted = True
            raise ImportError("model imports are outside the native PDF candidate")
        return None


@contextmanager
def _native_only_imports():
    blocker = _ModelImportBlocker()
    if blocker.blocked_roots.intersection(name.partition(".")[0] for name in sys.modules):
        raise DocVortexRuntimeError("a model module was already loaded")
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        sys.meta_path.remove(blocker)
        if blocker.attempted:
            raise DocVortexRuntimeError("native PDF analysis attempted a model import")


def _verified_package(name: str, version: str, package_root: Path):
    try:
        installed = distribution(name)
        if installed.version != version or installed.locate_file("").resolve() != package_root:
            raise ValueError("package version or root differs from the verified deployment")
        module = import_module(name)
        if not Path(module.__file__).resolve().is_relative_to(package_root):
            raise ValueError("package modules lie outside the verified deployment")
        return module
    except (ImportError, RuntimeError, *_PDF_ERRORS) as exc:
        raise DocVortexRuntimeError(f"{name} could not load from the verified deployment") from exc


def _document_result(reason: str) -> AdapterOutput:
    return AdapterOutput(status=_DOCUMENT_STATES[reason], warnings=(reason,))


def _output(context, total, attempted, completed, reasons, interrupted=None) -> AdapterOutput:
    analyzed = 0 if _PAGE_LIMIT in reasons else total
    ledgers = (
        CompletenessLedger(
            unit_name="pdf_evidence_pages",
            expected=total,
            attempted=attempted,
            completed=completed,
            skipped=total - attempted,
            failed=attempted - completed,
            reasons=reasons,
            verifiable=True,
        ),
        _analyzed_pages(total, analyzed),
    )
    if interrupted is not None:
        ledgers += (_interrupted_page(interrupted),)
    return AdapterOutput(
        blocks=context.partial_output_blocks(),
        status=ProcessingState.PARTIAL if reasons else ProcessingState.COMPLETE,
        warnings=reasons,
        completeness=ledgers,
    )


def _analyzed_pages(total: int, analyzed: int) -> CompletenessLedger:
    return CompletenessLedger(
        unit_name="pdf_native_analysis_pages",
        expected=total,
        attempted=analyzed,
        completed=analyzed,
        skipped=total - analyzed,
        failed=0,
        reasons=() if analyzed else (_PAGE_LIMIT,),
        verifiable=True,
    )


def _finite_positive(value) -> bool:
    return type(value) in (int, float) and 0 < value < math.inf


def _interrupted_page(reasons: tuple[str, ...]) -> CompletenessLedger:
    return CompletenessLedger(
        unit_name="pdf_last_attempted_page",
        expected=1,
        attempted=1,
        completed=0,
        skipped=0,
        failed=1,
        reasons=(*reasons, _OUTPUT_LIMIT),
        verifiable=True,
    )


def _display_size(page) -> tuple[float, float] | None:
    try:
        media, crop = tuple(map(float, page.mediabox)), tuple(map(float, page.cropbox))
        if (
            not all(map(math.isfinite, (*media, *crop)))
            or page.rotation % 360 not in (0, 90, 180, 270)
            or not _finite_positive(float(page.user_unit))
        ):
            return None
        left, bottom = max(media[0], crop[0]), max(media[1], crop[1])
        right, top = min(media[2], crop[2]), min(media[3], crop[3])
        width, height = right - left, top - bottom
        if not all(map(_finite_positive, (width, height))):
            return None
        return (height, width) if page.rotation % 180 else (width, height)
    except (*_PDF_ERRORS, OverflowError):
        return None


def _valid_box(box) -> bool:
    return (
        isinstance(box, (list, tuple))
        and len(box) == 4
        and all(type(x) in (int, float) and 0 <= x <= 1 for x in box)
        and box[0] < box[2]
        and box[1] < box[3]
    )


def _region(box, reader_size, native_size) -> dict:
    if (
        reader_size is None
        or not _valid_box(box)
        or not isinstance(native_size, (tuple, list))
        or len(native_size) != 2
        or not all(map(_finite_positive, native_size))
        or not all(
            math.isclose(a, b, rel_tol=1e-6, abs_tol=0.02)
            for a, b in zip(reader_size, native_size, strict=True)
        )
    ):
        return {}
    return {
        "bbox_normalized_top_left": list(box),
        "page_width_user_units": native_size[0],
        "page_height_user_units": native_size[1],
        "coordinate_frame": _FRAME,
    }


def _text(block_type, content, character_limit) -> str | None:
    if isinstance(content, str):
        if len(content) > character_limit:
            raise ParserOutputBudgetExceeded("native PDF block exceeds its character limit")
        return content if content.strip() else None
    if not isinstance(content, list) or block_type == "code":
        return None
    length = 0
    spans = []
    for span in content:
        if not isinstance(span, dict):
            return None
        children = span.get("content") if span.get("type") == "hyperlink" else (span,)
        if not isinstance(children, (list, tuple)) or not children:
            return None
        for child in children:
            if (
                not isinstance(child, dict)
                or not isinstance(child.get("type"), str)
                or child["type"] not in _TEXT_SPANS
                or not isinstance(child.get("content"), str)
            ):
                return None
            length += len(child["content"])
            if length > character_limit:
                raise ParserOutputBudgetExceeded("native PDF block exceeds its character limit")
            spans.append(child["content"])
    text = "".join(spans)
    return text if text.strip() else None


def _verified_blank(page) -> bool:
    if "/Annots" in page:
        return False
    contents = page.get_contents()
    return contents is None or not contents.get_data().strip()


def _has_other_visual_content(page, raster: bool) -> bool:
    if "/Annots" in page and page["/Annots"]:
        return True
    # PdfReader.pages flattens the page tree and copies inherited /Resources.
    if "/Resources" not in page:
        return False
    resources = page["/Resources"]
    if not isinstance(resources, dict):
        raise ValueError("PDF page resources are not a dictionary")
    # Path and image inventories do not cover shading, patterns, or every Form XObject.
    # A resource can be unused, so this is deliberately conservative for text-only coverage.
    resource_kinds = ("/Shading", "/Pattern") if raster else ("/Shading", "/Pattern", "/XObject")
    return any(key in resources and resources[key] for key in resource_kinds)


class DocVortexNativePdfAdapter:
    name = DOCVORTEX_NAME
    version = DOCVORTEX_VERSION
    requires_isolation = True
    supported_routes = frozenset({_ROUTE})

    def __init__(self, limits: ParserLimits, package_root: Path) -> None:
        self.limits = limits
        self.package_root = package_root

    def parse(self, data: bytes, context: ParseContext) -> AdapterOutput:
        with _native_only_imports():
            return self._parse_native(data, context)

    def _parse_native(self, data: bytes, context: ParseContext) -> AdapterOutput:
        pdf = _verified_package("pypdf", _PYPDF_VERSION, self.package_root)
        try:
            reader = pdf.PdfReader(BytesIO(data), strict=True)
            if reader.is_encrypted:
                return _document_result("pdf_password_required")
            total = len(reader.pages)
            if total == 0:
                return _document_result("pdf_no_pages")
            if total > self.limits.max_pages:
                return _output(context, total, 0, 0, (_PAGE_LIMIT,))
            if has_form_fields(reader):
                return _document_result("pdf_form_fields_out_of_scope")
        except (pdf.errors.PyPdfError, *_PDF_ERRORS):
            return _document_result("pdf_preflight_failed")

        _verified_package("docvortex", DOCVORTEX_VERSION, self.package_root)
        try:
            model = import_module("docvortex.analyzers.native").PdfModel()
            document_type = import_module("docvortex.document.pdf").PDFDocument
            pdfium_error = import_module("pypdfium2").PdfiumError
        except (ImportError, RuntimeError, *_PDF_ERRORS) as exc:
            raise DocVortexRuntimeError("DocVortex native PDF API could not load") from exc
        try:
            with document_type(data) as document:
                if document.page_count != total:
                    return _document_result("pdf_native_analysis_failed")
                pages = model.predict(document, collect_layout_diagnostics=False)
                if (
                    not isinstance(pages, list)
                    or len(pages) != total
                    or any(not isinstance(page, list) for page in pages)
                ):
                    return _document_result("pdf_native_analysis_failed")
                return self._emit(document, reader, pages, context)
        except (pdfium_error, pdf.errors.PyPdfError, *_PDF_ERRORS):
            return _document_result("pdf_native_analysis_failed")

    def _emit(self, document, reader, pages, context) -> AdapterOutput:
        reasons = {}
        completed = index = emitted_characters = 0
        for attempted, blocks in enumerate(pages, 1):
            page_index = attempted - 1
            source_page = reader.pages[page_index]
            coordinates = {"page_index": page_index, "page_number_one_based": attempted}
            native_size = document.page_size(page_index)
            reader_size = _display_size(source_page)
            page_reasons = {}
            raster = bool(document.get_page_image_bboxes(page_index))
            if raster:
                page_reasons[_RASTER] = None
            if _has_other_visual_content(source_page, raster) or any(
                path.fill_visible or path.stroke_visible
                for path in document.get_page_path_infos(page_index)
            ):
                page_reasons[_VISUAL] = None
            try:
                emitted = 0
                for block in blocks:
                    block_type = block.get("type") if isinstance(block, dict) else None
                    if block_type == "image":
                        page_reasons[_RASTER] = None
                        continue
                    if not isinstance(block_type, str) or block_type not in _TEXT_TYPES:
                        page_reasons[_CONTENT] = None
                        continue
                    text = _text(
                        block_type,
                        block.get("content"),
                        self.limits.max_text_characters - emitted_characters,
                    )
                    if text is None:
                        page_reasons[_CONTENT] = None
                        continue
                    region = _region(block.get("bbox"), reader_size, native_size)
                    if not region:
                        page_reasons[_BOX] = None
                    _block(
                        context,
                        index=index,
                        kind="pdf_text_element",
                        text=text,
                        value={"category": block_type},
                        locator=Locator(
                            kind="pdf_page_region" if region else "pdf_page",
                            coordinates={**coordinates, "element_index": emitted, **region},
                        ),
                    )
                    index += 1
                    emitted += 1
                    emitted_characters += len(text)
                if not emitted and not page_reasons and not _verified_blank(source_page):
                    page_reasons[_CONTENT] = None
                page_state = "partial" if page_reasons else ("complete" if emitted else "blank")
                _block(
                    context,
                    index=index,
                    kind="pdf_page_status",
                    value={"status": page_state, "reasons": list(page_reasons)},
                    locator=Locator(kind="pdf_page", coordinates=coordinates),
                )
            except ParserOutputBudgetExceeded:
                reasons.update(page_reasons)
                reasons[_OUTPUT_LIMIT] = None
                return _output(
                    context, len(pages), attempted, completed, tuple(reasons), tuple(page_reasons)
                )
            reasons.update(page_reasons)
            completed += not page_reasons
            index += 1
        return _output(context, len(pages), len(pages), completed, tuple(reasons))


def verify_docvortex_response(data, detection: Detection, output, name, version, limits):
    if not detection.supported or (detection.family, detection.subtype) != _ROUTE:
        if (
            (name, version) == ("unsupported-content-router", "0.1.0")
            and output.status == ProcessingState.UNSUPPORTED
            and not output.blocks
            and not output.completeness
        ):
            return
        raise ValueError("DocVortex returned evidence for a non-PDF route")
    if (name, version) != (DOCVORTEX_NAME, DOCVORTEX_VERSION):
        raise ValueError("DocVortex returned the wrong parser identity")
    if not output.completeness:
        if (
            not output.blocks
            and len(output.warnings) == 1
            and (_DOCUMENT_STATES.get(output.warnings[0]) == output.status)
        ):
            return
        raise ValueError("DocVortex returned an invalid document outcome")
    if len(output.completeness) not in (2, 3):
        raise ValueError("DocVortex returned an invalid number of page ledgers")
    evidence, analyzed, *interrupted = output.completeness
    total = evidence.expected
    stopped = _OUTPUT_LIMIT in evidence.reasons
    if (
        evidence.unit_name != "pdf_evidence_pages"
        or not total
        or not evidence.verifiable
        or total != evidence.attempted + evidence.skipped
        or evidence.attempted != evidence.completed + evidence.failed
        or evidence.reasons != output.warnings
        or len(set(evidence.reasons)) != len(evidence.reasons)
        or output.status
        != (ProcessingState.PARTIAL if evidence.reasons else ProcessingState.COMPLETE)
        or analyzed != _analyzed_pages(total, total if total <= limits.max_pages else 0)
        or bool(interrupted) != stopped
    ):
        raise ValueError("DocVortex returned inconsistent page accounting")
    if total > limits.max_pages:
        if evidence.reasons == (_PAGE_LIMIT,) and evidence.attempted == 0 and not output.blocks:
            return
        raise ValueError("DocVortex did not honor the page limit")
    if not evidence.attempted or (not stopped and evidence.skipped):
        raise ValueError("DocVortex returned unexplained missing pages")

    observed, finished, last_no_box = _verify_page_blocks(
        output.blocks,
        sha256(data).hexdigest(),
        evidence.attempted,
        stopped,
        limits.max_text_characters,
    )
    if stopped:
        last_reasons = interrupted[0].reasons
        if (
            interrupted[0] != _interrupted_page(last_reasons[:-1])
            or set(last_reasons[:-1]) - _PAGE_REASONS
            or len(set(last_reasons)) != len(last_reasons)
            or (last_no_box and _BOX not in last_reasons)
        ):
            raise ValueError("DocVortex returned invalid interrupted-page accounting")
        observed.update(last_reasons)
    if observed != set(evidence.reasons) or finished != evidence.completed:
        raise ValueError("DocVortex returned inconsistent page statuses")


def _verify_page_blocks(blocks, digest, attempted, stopped, character_limit):
    """The last page can lack its closing status only when the output budget stopped it."""
    page, next_element, finished, characters = 1, 0, 0, 0
    no_box, frame = False, None
    observed = set()
    for index, block in enumerate(blocks):
        coords = block.locator.coordinates
        claimed_page = coords.get("page_number_one_based")
        if (
            type(claimed_page) is not int
            or claimed_page != page
            or page > attempted
            or type(coords.get("page_index")) is not int
            or coords["page_index"] != page - 1
            or block.source_digest.algorithm != "sha256"
            or block.source_digest.value != digest
            or block.block_id != f"adapter-block-{index}"
            or block.warnings
        ):
            raise ValueError("DocVortex returned invalid page order or source binding")
        if block.kind == "pdf_page_status":
            reasons = _verify_page_status(block, next_element, no_box)
            observed.update(reasons)
            finished += not reasons
            page, next_element = page + 1, 0
            no_box, frame = False, None
            continue
        size = _verify_text_block(block, next_element)
        if not size:
            no_box = True
        elif frame is not None and frame != size:
            raise ValueError("DocVortex changed the display frame within a page")
        else:
            frame = size
        characters += len(block.text)
        next_element += 1
    if page != attempted + (not stopped) or characters > character_limit:
        raise ValueError("DocVortex did not account for every page or exceeded its text limit")
    return observed, finished, no_box


def _verify_page_status(block, text_count, no_box):
    value = block.value
    if (
        block.text is not None
        or block.locator.kind != "pdf_page"
        or len(block.locator.coordinates) != 2
        or not isinstance(value, dict)
        or set(value) != {"status", "reasons"}
        or not isinstance(value["reasons"], list)
        or any(not isinstance(r, str) or r not in _PAGE_REASONS for r in value["reasons"])
        or len(set(value["reasons"])) != len(value["reasons"])
        or (_BOX in value["reasons"]) != no_box
    ):
        raise ValueError("DocVortex returned an invalid closing page status")
    expected = "partial" if value["reasons"] else ("complete" if text_count else "blank")
    if value["status"] != expected:
        raise ValueError("DocVortex returned a contradictory closing page status")
    return value["reasons"]


def _verify_text_block(block, element_index):
    coords, value = block.locator.coordinates, block.value
    if (
        block.kind != "pdf_text_element"
        or not block.text
        or not block.text.strip()
        or type(coords.get("element_index")) is not int
        or coords["element_index"] != element_index
        or not isinstance(value, dict)
        or set(value) != {"category"}
        or not isinstance(value["category"], str)
        or value["category"] not in _TEXT_TYPES
    ):
        raise ValueError("DocVortex returned an invalid text element")
    if block.locator.kind == "pdf_page" and len(coords) == 3:
        return None
    size = coords.get("page_width_user_units"), coords.get("page_height_user_units")
    if (
        block.locator.kind != "pdf_page_region"
        or len(coords) != 7
        or not _REGION_KEYS <= coords.keys()
        or coords["coordinate_frame"] != _FRAME
        or not _valid_box(coords["bbox_normalized_top_left"])
        or not all(map(_finite_positive, size))
    ):
        raise ValueError("DocVortex returned an invalid text location")
    return size
