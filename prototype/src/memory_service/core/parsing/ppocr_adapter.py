"""Bounded evaluation of printed English text using the pinned PP-OCRv6 Small models."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from contextlib import closing
from hashlib import sha256
from importlib import import_module
from io import BytesIO
from math import ceil, isclose, isfinite
from numbers import Real
from pathlib import Path

from memory_service.core.contracts import Locator, ProcessingState
from memory_service.core.parsing.deterministic import _block
from memory_service.core.parsing.models import AdapterOutput, CompletenessLedger, InputFamily
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.pdf_preflight import has_form_fields

PPOCR_NAME = "ppocr-v6-small-cpu-onnx"
PPOCR_VERSION = "3.8.0+m6.1"
PPOCR_MAX_BYTES = 16 * 1024**2
PPOCR_MAX_PIXELS = 8_000_000
PPOCR_MAX_PAGES = 4
PPOCR_ROUTES = {
    (InputFamily.IMAGE, "png"): "image/png",
    (InputFamily.IMAGE, "jpeg"): "image/jpeg",
    (InputFamily.PDF, "pdf"): "application/pdf",
}
PPOCR_DETECTOR = "PP-OCRv6_small_det"
PPOCR_RECOGNIZER = "PP-OCRv6_small_rec"
_PDF_SCALE = 2  # 144 DPI
_MIN_CONFIDENCE = 0.85
_UNCERTAIN = "ocr_source_text_coverage_unverified"
_LOW_CONFIDENCE = "ocr_line_low_confidence"
_CUT = "adapter_output_byte_limit_reached"
_TEXT_CUT = "ocr_text_character_limit_reached"
_TEXT_LAYER = "pdf_text_layer_uncertain"
_MIXED = "pdf_mixed_visual_region_unprocessed"
_INVALID = "ocr_invalid_model_result"
_INVALID_PREFIX = "ocr_valid_prefix_before_invalid_model_result"
_FAILED = frozenset({
    _INVALID, _INVALID_PREFIX, "ocr_image_decode_failed", "pdf_page_render_failed",
})
_RAN = frozenset({"ocr_text_reported", "ocr_no_text_detected"})
_IMAGE_REASONS = frozenset({"ocr_image_decode_failed", "ocr_pixel_limit", "ocr_frame_out_of_scope",
                            "ocr_image_orientation_unknown"})
_PDF_REASONS = frozenset({
    "pdf_native_text_skipped", _MIXED, _TEXT_LAYER, "pdf_blank_source_page",
    "pdf_nonraster_page_skipped", "pdf_raster_composition_out_of_scope",
    "pdf_page_geometry_unverified", "pdf_page_render_failed", "ocr_pixel_limit",
})
_DOCUMENT_REASONS = frozenset({
    "ocr_input_byte_limit", "ocr_declared_media_type_mismatch", "pdf_password_required",
    "pdf_no_pages", "pdf_page_limit", "pdf_form_fields_out_of_scope", "pdf_preflight_failed",
})
_PDF_ERROR = (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError)
_TEXT_OPERATORS = frozenset({b"Tj", b"TJ", b"'", b'"'})
_PAINT_OPERATORS = frozenset({b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"sh"})


class PpocrRuntimeError(RuntimeError):
    """The isolated and verified OCR backend could not initialize or execute."""


class _OcrCharacterLimit(ParserOutputBudgetExceeded):
    """The next recognized line would exceed the text character budget."""


def _limit_reason(error: ParserOutputBudgetExceeded) -> str:
    return _TEXT_CUT if isinstance(error, _OcrCharacterLimit) else _CUT


def configure_ppocr_scratch(scratch: Path) -> None:
    """Create a fresh AppContainer-owned home for import-time and native-library caches."""
    scratch.mkdir()
    tempfile.tempdir = str(scratch)
    os.environ.update(
        USERPROFILE=str(scratch),
        TEMP=str(scratch),
        TMP=str(scratch),
        PADDLE_PDX_CACHE_HOME=str(scratch / "paddlex"),
        PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK="True",
        HF_HUB_OFFLINE="1",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
    )


def create_ppocr_engine(models: Path):
    from paddleocr import PaddleOCR

    return PaddleOCR(
        text_detection_model_name=PPOCR_DETECTOR,
        text_detection_model_dir=str(models / PPOCR_DETECTOR),
        text_recognition_model_name=PPOCR_RECOGNIZER,
        text_recognition_model_dir=str(models / PPOCR_RECOGNIZER),
        text_recognition_batch_size=1,
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        text_rec_score_thresh=0.0,
        engine="onnxruntime",
        engine_config={
            "providers": ["CPUExecutionProvider"],
            "execution_mode": "sequential",
            "intra_op_num_threads": 2,
            "inter_op_num_threads": 1,
        },
        device="cpu",
    )


def _number(value) -> bool:
    return (
        not isinstance(value, bool) and isinstance(value, Real)
        and -1e12 <= value <= 1e12 and isfinite(value)
    )


def _quad(value, width: int = 1, height: int = 1) -> list[list[float]]:
    if getattr(value, "shape", None) == (4, 2):
        value = value.tolist()
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("OCR polygon must be a quadrilateral")
    points = []
    for point in value:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("OCR polygon point is invalid")
        x, y = point
        if not (_number(x) and _number(y) and 0 <= x <= width and 0 <= y <= height):
            raise ValueError("OCR polygon point lies outside the source frame")
        points.append([float(x) / width, float(y) / height])
    turns = []
    for i, (x, y) in enumerate(points):
        a, b = points[(i + 1) % 4]
        c, d = points[(i + 2) % 4]
        turns.append((a - x) * (d - b) - (b - y) * (c - a))
    if not (all(v > 0 for v in turns) or all(v < 0 for v in turns)):
        raise ValueError("OCR polygon must have four distinct, convex corners")
    return points


def _to_stored_orientation(points, orientation):
    # Normalized edge coordinates. Pillow applies EXIF before inference.
    if orientation >= 5:
        points = [[y, x] for x, y in points]
    reflect_x = orientation in (2, 3, 7, 8)
    reflect_y = orientation in (3, 4, 6, 7)
    return [[1 - x if reflect_x else x, 1 - y if reflect_y else y] for x, y in points]


def _recognition_lines(result, width: int, height: int):
    if not isinstance(result, list) or len(result) != 1 or not isinstance(result[0], Mapping):
        raise ValueError("OCR inference did not return one page result")
    page = result[0]
    texts, scores, regions = (page.get(key) for key in ("rec_texts", "rec_scores", "rec_polys"))
    if not all(isinstance(field, (list, tuple)) for field in (texts, scores, regions)):
        raise ValueError("OCR result does not have a consistent line structure")
    if len(texts) != len(scores) or len(texts) != len(regions):
        raise ValueError("OCR text, confidence and region counts do not agree")
    for text, score, polygon in zip(texts, scores, regions, strict=True):
        if not isinstance(text, str) or not text.strip():
            raise ValueError("OCR line is invalid")
        if not (_number(score) and 0 <= score <= 1):
            raise ValueError("OCR line or confidence is invalid")
        yield text, float(score), _quad(polygon, width, height)


def _render_frame(page, native, max_pixels):
    media, crop = page.mediabox, page.cropbox
    if not all(_number(value) for value in (*media, *crop)) or page.user_unit != 1:
        return None, "pdf_page_geometry_unverified"
    bounds = (
        float(max(media.left, crop.left)), float(max(media.bottom, crop.bottom)),
        float(min(media.right, crop.right)), float(min(media.top, crop.top)),
    )
    rotation = page.rotation % 360
    if rotation not in (0, 90, 180, 270) or rotation != native.get_rotation():
        return None, "pdf_page_geometry_unverified"
    if not all(isclose(a, b, rel_tol=0, abs_tol=1e-3)
               for a, b in zip(bounds, native.get_bbox(), strict=True)):
        return None, "pdf_page_geometry_unverified"
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    if rotation in (90, 270):
        width, height = height, width
    actual = native.get_size()
    if not all(_number(v) and v > 0 for v in (width, height, *actual)):
        return None, "pdf_page_geometry_unverified"
    pixels = tuple(ceil(side * _PDF_SCALE) for side in actual)
    if pixels[0] * pixels[1] > max_pixels:
        return None, "ocr_pixel_limit"
    if not all(isclose(a, b, rel_tol=0, abs_tol=1e-3)
               for a, b in zip((width, height), actual, strict=True)):
        return None, "pdf_page_geometry_unverified"
    return {
        "pdf_crop_box_user_units": list(bounds),
        "pdf_clockwise_rotation_degrees": rotation,
        "render_width_pixels": pixels[0],
        "render_height_pixels": pixels[1],
        "render_dpi": 144,
    }, None


def _classify_page(page):
    resources = page.get("/Resources", {})
    resources = resources.get_object() if hasattr(resources, "get_object") else resources
    if not isinstance(resources, dict):
        return _TEXT_LAYER, ()
    xobjects = resources.get("/XObject", {})
    xobjects = xobjects.get_object() if hasattr(xobjects, "get_object") else xobjects
    if not isinstance(xobjects, dict):
        return _TEXT_LAYER, ()
    contents = page.get_contents()
    operations = contents.operations if contents is not None else ()
    raster = text = text_visibility_uncertain = uncertain_layer = False
    other_visual = any(page.get(key) for key in ("/Annots", "/AA", "/Group"))
    other_visual |= any(resources.get(key) for key in ("/Pattern", "/Shading", "/ExtGState"))
    for operands, operator in operations:
        if operator == b"Do":
            target = xobjects.get(operands[0]) if len(operands) == 1 else None
            target = target.get_object() if target is not None else None
            if isinstance(target, dict) and target.get("/Subtype") == "/Image" and not any(
                key in target for key in ("/F", "/Alternates", "/OC", "/OPI")
            ):
                raster = True
            else:
                uncertain_layer = True
        elif operator == b"INLINE IMAGE":
            raster = True
        elif operator in _TEXT_OPERATORS:
            text = True
        elif operator == b"Tr":
            text_visibility_uncertain |= len(operands) != 1 or operands[0] in (3, 7)
        elif operator in (b"gs", b"W", b"W*", b"BDC", b"DP"):
            # Opacity, clipping, and optional-content visibility require separate proof.
            text_visibility_uncertain = True
        elif operator in _PAINT_OPERATORS:
            other_visual = True
    if uncertain_layer or (text and (text_visibility_uncertain or not page.extract_text().strip())):
        return _TEXT_LAYER, (_MIXED,) if raster else ()
    if text:
        return (_MIXED if raster else "pdf_native_text_skipped"), ()
    if raster and not other_visual:
        return None, ()
    if raster:
        return "pdf_raster_composition_out_of_scope", ()
    return ("pdf_nonraster_page_skipped" if operations or other_visual else
            "pdf_blank_source_page"), ()


def _document_rejection(reason):
    return AdapterOutput(status=ProcessingState.UNSUPPORTED, warnings=(reason,))


def _source_summary(blocks, expected, statuses, *, interruption=None):
    warnings = dict.fromkeys([_UNCERTAIN])
    completed = failed = skipped = 0
    for status, details in statuses:
        warnings.update(dict.fromkeys((status, *details)))
        completed += status in _RAN
        failed += status in _FAILED
        skipped += status not in _RAN and status not in _FAILED
    if interruption:
        warnings[interruption] = None
        skipped += 1
    return AdapterOutput(
        status=ProcessingState.PARTIAL,
        blocks=blocks,
        completeness=(CompletenessLedger(
            unit_name="ocr_source_units", expected=expected,
            attempted=len(statuses) + bool(interruption),
            completed=completed, skipped=skipped, failed=failed, reasons=tuple(warnings),
            verifiable=False,
        ),),
        warnings=tuple(warnings),
    )


class PpocrAdapter:
    name = PPOCR_NAME
    version = PPOCR_VERSION
    requires_isolation = True
    supported_routes = frozenset(PPOCR_ROUTES)

    def __init__(self, limits, model_root: Path, scratch: Path) -> None:
        self.limits = limits
        self.model_root = model_root
        self.scratch = scratch
        self.max_pixels = min(limits.max_image_pixels, PPOCR_MAX_PIXELS)
        self._engine = None
        self._characters = 0
        self._block_index = 0

    def parse(self, data: bytes, context) -> AdapterOutput:
        if len(data) > PPOCR_MAX_BYTES:
            return _document_rejection("ocr_input_byte_limit")
        route = context.detection.family, context.detection.subtype
        declared = context.source.declared_media_type.split(";", 1)[0].strip().lower()
        if declared != PPOCR_ROUTES[route]:
            return _document_rejection("ocr_declared_media_type_mismatch")
        try:
            configure_ppocr_scratch(self.scratch)
        except OSError as exc:
            raise PpocrRuntimeError("could not initialize PP-OCR scratch") from exc
        try:
            if route[0] == InputFamily.PDF:
                return self._pdf(data, context)
            return self._image(data, context, route[1])
        finally:
            if self._engine is not None:
                self._engine.close()

    def _image(self, data, context, subtype):
        from PIL import Image, ImageOps

        status = frame = pixels = None
        try:
            with Image.open(BytesIO(data), formats=[subtype.upper()]) as image:
                width, height = image.size
                if not (0 < width * height <= self.max_pixels):
                    status = "ocr_pixel_limit"
                elif getattr(image, "n_frames", 1) != 1:
                    status = "ocr_frame_out_of_scope"
                else:
                    orientation = image.getexif().get(274, 1)
                    if type(orientation) is not int or orientation not in range(1, 9):
                        status = "ocr_image_orientation_unknown"
                    else:
                        with ImageOps.exif_transpose(image) as oriented:
                            with oriented.convert("RGBA") as rgba:
                                with Image.new("RGB", oriented.size, "white") as background:
                                    background.paste(rgba, mask=rgba.getchannel("A"))
                                    rgb = import_module("numpy").asarray(background)
                                    pixels = rgb[:, :, ::-1].copy()
                        frame = {
                            "image_width_pixels": width,
                            "image_height_pixels": height,
                            "image_exif_orientation": orientation,
                        }
        except (Image.DecompressionBombError, OSError, SyntaxError, ValueError, TypeError):
            status = "ocr_image_decode_failed"
        try:
            if status is None:
                status = self._lines(pixels, frame, None, context)
            self._status(context, None, status, ())
        except ParserOutputBudgetExceeded as exc:
            return _source_summary(
                context.partial_output_blocks(), 1, (), interruption=_limit_reason(exc),
            )
        return _source_summary(context.partial_output_blocks(), 1, [(status, ())])

    def _pdf(self, data, context):
        pdf = import_module("pypdf")
        pdfium = import_module("pypdfium2")
        try:
            reader = pdf.PdfReader(BytesIO(data), strict=True)
            if reader.is_encrypted:
                return _document_rejection("pdf_password_required")
            limit = min(self.limits.max_pages, PPOCR_MAX_PAGES)
            if reader.root_object["/Pages"]["/Count"] > limit or len(reader.pages) > limit:
                return _document_rejection("pdf_page_limit")
            if not reader.pages:
                return _document_rejection("pdf_no_pages")
            if has_form_fields(reader):
                return _document_rejection("pdf_form_fields_out_of_scope")
            with pdfium.PdfDocument(data) as document:
                if len(document) != len(reader.pages):
                    return _document_rejection("pdf_preflight_failed")
                return self._pdf_pages(reader, document, pdf, pdfium, context)
        except (pdf.errors.PyPdfError, pdfium.PdfiumError, *_PDF_ERROR):
            return _document_rejection("pdf_preflight_failed")

    def _pdf_pages(self, reader, document, pdf, pdfium, context):
        statuses = []
        for index, page in enumerate(reader.pages):
            details = ()
            try:
                status, details = _classify_page(page)
                if status is None:
                    with closing(document[index]) as native:
                        frame, status = _render_frame(page, native, self.max_pixels)
                        if status is None:
                            with closing(native.render(
                                scale=_PDF_SCALE, draw_annots=False, may_draw_forms=False,
                                force_bitmap_format=pdfium.raw.FPDFBitmap_BGR,
                            )) as bitmap:
                                status = self._lines(bitmap.to_numpy(), frame, index + 1, context)
                self._status(context, index + 1, status, details)
                statuses.append((status, details))
            except ParserOutputBudgetExceeded as exc:
                return _source_summary(
                    context.partial_output_blocks(), len(reader.pages), statuses,
                    interruption=_limit_reason(exc),
                )
            except (pdf.errors.PyPdfError, pdfium.PdfiumError, *_PDF_ERROR):
                try:
                    self._status(context, index + 1, "pdf_page_render_failed", ())
                except ParserOutputBudgetExceeded as exc:
                    return _source_summary(
                        context.partial_output_blocks(), len(reader.pages), statuses,
                        interruption=_limit_reason(exc),
                    )
                statuses.append(("pdf_page_render_failed", ()))
        return _source_summary(context.partial_output_blocks(), len(reader.pages), statuses)

    def _lines(self, pixels, frame, page_number, context):
        height, width = pixels.shape[:2]
        if page_number is not None and (width, height) != (
            frame["render_width_pixels"], frame["render_height_pixels"],
        ):
            return "pdf_page_geometry_unverified"
        try:
            if self._engine is None:
                import_module("cv2").setNumThreads(1)
                self._engine = create_ppocr_engine(self.model_root)
            prediction = self._engine.predict(pixels)
        except Exception as exc:
            raise PpocrRuntimeError("verified PP-OCRv6 Small inference failed") from exc
        count = 0
        try:
            for text, score, points in _recognition_lines(prediction, width, height):
                if self._characters + len(text) > self.limits.max_text_characters:
                    raise _OcrCharacterLimit("OCR text character limit reached")
                if page_number is None:
                    kind = "ocr_source_image_region"
                    points = _to_stored_orientation(points, frame["image_exif_orientation"])
                    coordinates = frame | {"coordinate_frame": "normalized stored image, top-left"}
                else:
                    kind = "ocr_source_pdf_region"
                    coordinates = frame | {
                        "coordinate_frame": "normalized displayed PDF CropBox, top-left",
                        "page_number_one_based": page_number,
                    }
                _block(
                    context, index=self._block_index, kind="ocr_text_line",
                    text=text, value={"recognition_confidence": score},
                    locator=Locator(kind=kind, coordinates=coordinates | {
                        "polygon": points, "line_number_one_based": count + 1,
                    }),
                    warnings=(_LOW_CONFIDENCE,) if score < _MIN_CONFIDENCE else (),
                )
                self._block_index += 1
                self._characters += len(text)
                count += 1
        except ParserOutputBudgetExceeded:
            raise
        except ValueError:
            return _INVALID_PREFIX if count else _INVALID
        return "ocr_text_reported" if count else "ocr_no_text_detected"

    def _status(self, context, page_number, status, details):
        kind = "ocr_source_image" if page_number is None else "pdf_page"
        coordinates = {} if page_number is None else {"page_number_one_based": page_number}
        _block(
            context, index=self._block_index, kind="ocr_source_status",
            locator=Locator(kind=kind, coordinates=coordinates),
            value={"status": status, "details": list(details)},
        )
        self._block_index += 1


def _valid_frame(coordinates, *, pdf, max_pixels):
    if pdf:
        bounds = coordinates.get("pdf_crop_box_user_units")
        rotation = coordinates.get("pdf_clockwise_rotation_degrees")
        width, height = (coordinates.get(key) for key in ("render_width_pixels",
                                                          "render_height_pixels"))
        if (
            not isinstance(bounds, list) or len(bounds) != 4 or not all(map(_number, bounds))
            or not (bounds[0] < bounds[2] and bounds[1] < bounds[3])
            or type(rotation) is not int or rotation not in (0, 90, 180, 270)
            or coordinates.get("render_dpi") != 144
        ):
            return False
        expected = (bounds[2] - bounds[0], bounds[3] - bounds[1])
        if rotation in (90, 270):
            expected = expected[::-1]
        # PDFium reports its page sizes as single-precision values.
        size_agrees = all(
            _number(v) and ceil(d * _PDF_SCALE - 0.002) <= v <= ceil(d * _PDF_SCALE + 0.002)
            for v, d in zip((width, height), expected, strict=True)
        )
        frame = "normalized displayed PDF CropBox, top-left"
    else:
        width, height = (coordinates.get(key) for key in ("image_width_pixels",
                                                          "image_height_pixels"))
        orientation = coordinates.get("image_exif_orientation")
        size_agrees = type(orientation) is int and orientation in range(1, 9)
        frame = "normalized stored image, top-left"
    return (
        size_agrees and type(width) is int and type(height) is int
        and 0 < width and 0 < height and width * height <= max_pixels
        and coordinates.get("coordinate_frame") == frame
    )


def verify_ppocr_response(data, detection, output, name, version, limits):
    """Validate the worker envelope, source attribution, geometry and coverage accounting."""
    route = detection.family, detection.subtype
    if (name, version) == ("unsupported-content-router", "0.1.0"):
        if route in PPOCR_ROUTES or (
            output.blocks or output.completeness or output.status != ProcessingState.UNSUPPORTED
        ):
            raise ValueError("PP-OCR worker returned an invalid unsupported response")
        return
    if ((name, version) != (PPOCR_NAME, PPOCR_VERSION)
            or route not in PPOCR_ROUTES or not detection.supported):
        raise ValueError("PP-OCR worker returned a different candidate or input family")
    pdf = route[0] == InputFamily.PDF
    signatures = {"pdf": b"%PDF-", "png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff"}
    if not data.startswith(signatures[route[1]]):
        raise ValueError("PP-OCR worker detection is inconsistent with the source signature")
    if output.status == ProcessingState.UNSUPPORTED:
        allowed = _DOCUMENT_REASONS if pdf else {"ocr_input_byte_limit",
                                                  "ocr_declared_media_type_mismatch"}
        if (output.blocks or output.completeness or len(output.warnings) != 1
                or output.warnings[0] not in allowed):
            raise ValueError("PP-OCR worker returned a malformed source rejection")
        return
    if output.status != ProcessingState.PARTIAL or len(output.completeness) != 1:
        raise ValueError("PP-OCR worker claimed unverifiable source completeness")
    ledger = output.completeness[0]
    expected = ledger.expected
    maximum = min(limits.max_pages, PPOCR_MAX_PAGES) if pdf else 1
    if expected is None or not 1 <= expected <= maximum:
        raise ValueError("PP-OCR worker returned an invalid source unit count")
    digest = sha256(data).hexdigest()
    statuses = []
    lines = characters = 0
    frame = None
    for index, block in enumerate(output.blocks):
        c = block.locator.coordinates
        page = c.get("page_number_one_based")
        if (
            block.source_digest.algorithm != "sha256" or block.source_digest.value != digest
            or block.run_id != "m6-isolated-worker" or block.block_id != f"adapter-block-{index}"
            or block.selector_version != "m6-locator.v1"
            or len(statuses) >= expected
            or (pdf and (type(page) is not int or page != len(statuses) + 1))
            or (not pdf and "page_number_one_based" in c)
        ):
            raise ValueError("PP-OCR worker returned a block for a different source or page")
        if block.kind == "ocr_source_status":
            status, details = _checked_status(block, pdf, lines)
            statuses.append((status, details))
            lines = 0
            frame = None
            continue
        lines += 1
        characters += _check_line(block, pdf, lines, limits)
        if characters > limits.max_text_characters:
            raise ValueError("PP-OCR worker exceeded the text limit")
        current_frame = {key: value for key, value in c.items()
                         if key not in {"polygon", "line_number_one_based"}}
        if frame is not None and current_frame != frame:
            raise ValueError("PP-OCR worker returned different frames for one source unit")
        frame = current_frame
    interruption = next((reason for reason in (_CUT, _TEXT_CUT) if reason in output.warnings), None)
    if (interruption and len(statuses) >= expected) or (not interruption and (
        lines or len(statuses) != expected
    )):
        raise ValueError("PP-OCR worker left source units unaccounted for")
    reconstructed = _source_summary(output.blocks, expected, statuses, interruption=interruption)
    if (output.completeness != reconstructed.completeness
            or output.warnings != reconstructed.warnings):
        raise ValueError("PP-OCR worker coverage does not match its source-unit results")


def _checked_status(block, pdf, lines):
    value = block.value
    if (
        block.locator.kind != ("pdf_page" if pdf else "ocr_source_image")
        or set(block.locator.coordinates) != ({"page_number_one_based"} if pdf else set())
        or block.text is not None or block.warnings
        or not isinstance(value, dict) or set(value) != {"status", "details"}
    ):
        raise ValueError("PP-OCR worker returned an invalid source status")
    status, details = value["status"], value["details"]
    allowed = _PDF_REASONS if pdf else _IMAGE_REASONS
    if (
        not isinstance(status, str) or status not in allowed | _RAN | {_INVALID, _INVALID_PREFIX}
        or not isinstance(details, list)
        or (details and (not pdf or status != _TEXT_LAYER or details != [_MIXED]))
        or bool(lines) != (status in {"ocr_text_reported", _INVALID_PREFIX})
    ):
        raise ValueError("PP-OCR worker line evidence disagrees with its source status")
    return status, details


def _check_line(block, pdf, number, limits):
    coordinates = block.locator.coordinates
    value = block.value
    score = value.get("recognition_confidence") if isinstance(value, dict) else None
    fields = (
        {"page_number_one_based", "render_width_pixels", "render_height_pixels", "render_dpi",
         "pdf_crop_box_user_units", "pdf_clockwise_rotation_degrees"}
        if pdf else {"image_width_pixels", "image_height_pixels", "image_exif_orientation"}
    )
    if (
        block.kind != "ocr_text_line" or not isinstance(block.text, str) or not block.text.strip()
        or block.locator.kind != ("ocr_source_pdf_region" if pdf else "ocr_source_image_region")
        or set(coordinates) != fields | {"coordinate_frame", "polygon", "line_number_one_based"}
        or type(coordinates.get("line_number_one_based")) is not int
        or coordinates["line_number_one_based"] != number
        or not _valid_frame(coordinates, pdf=pdf,
                            max_pixels=min(limits.max_image_pixels, PPOCR_MAX_PIXELS))
        or not (_number(score) and 0 <= score <= 1 and set(value) == {"recognition_confidence"})
        or block.warnings != ((_LOW_CONFIDENCE,) if score < _MIN_CONFIDENCE else ())
    ):
        raise ValueError("PP-OCR worker returned malformed OCR evidence")
    _quad(coordinates.get("polygon"))
    return len(block.text)
