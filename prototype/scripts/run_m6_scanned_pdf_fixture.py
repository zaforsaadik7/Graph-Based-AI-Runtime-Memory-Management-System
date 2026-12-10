"""Run pinned PP-OCR and score reviewed raster text on the original PDF page."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from math import ceil, isfinite
from typing import Literal

from run_m6_fallback_fixture import DispatchInput, FixtureDispatch, observe_fixture_parse
from run_m6_image_ocr_fixture import (
    _INPUT_LIMIT,
    _WIRE,
    _WORKER_FAILURE,
    _cap_validation,
    _check_reply,
    _fits,
    _is_bound,
    _preserved,
    _recognized_line,
    _status_fits,
)
from score_m6_image_ocr_fixture import (
    ImageOcrScore,
    ReferenceRegion,
    score_ocr_regions,
    validate_regions,
)
from score_m6_pdf_fixture import Edits, normalize_pdf_text
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.isolated import ParserCapacityError, worker_limits_for_runtime
from memory_service.core.parsing.models import InputFamily, ParseBlock, ParserLimits
from memory_service.core.parsing.ppocr_adapter import (
    _CUT,
    _FAILED,
    _MIXED,
    _RAN,
    _TEXT_CUT,
    _TEXT_LAYER,
    PPOCR_MAX_BYTES,
    PPOCR_MAX_PAGES,
    PPOCR_MAX_PIXELS,
    PPOCR_NAME,
    PPOCR_VERSION,
    _document_rejection,
    _source_summary,
    verify_ppocr_response,
)
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.windows_launcher import PPOCR_RUNTIME_ID
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import SourceIntakeService, _request_fingerprint

_MEDIA = "application/pdf"
_PROVENANCE = Provenance(kind="synthetic_scanned_pdf_ocr_fixture")
_WHOLE_PAGE = (0, 0, 1, 1)
_SKIP = {
    "native": ("pdf_native_text_skipped", ()),
    "mixed": (_MIXED, ()),
    "mixed_uncertain": (_TEXT_LAYER, (_MIXED,)),
    "text_uncertain": (_TEXT_LAYER, ()),
    "pdf_blank": ("pdf_blank_source_page", ()),
    "vector": ("pdf_nonraster_page_skipped", ()),
    "composition": ("pdf_raster_composition_out_of_scope", ()),
    "geometry_unverified": ("pdf_page_geometry_unverified", ()),
}
_REJECTIONS = {
    "pdf_password_required",
    "pdf_no_pages",
    "pdf_form_fields_out_of_scope",
    "pdf_preflight_failed",
}


@dataclass(frozen=True)
class PdfPageFrame:
    crop_box: tuple[float, float, float, float]
    rotation: int
    width: int
    height: int

    def validate(self) -> None:
        if (
            len(self.crop_box) != 4
            or any(
                type(value) not in (int, float) or not isfinite(value) for value in self.crop_box
            )
            or type(self.rotation) is not int
            or self.rotation not in (0, 90, 180, 270)
            or any(type(value) is not int or value < 1 for value in (self.width, self.height))
        ):
            raise ValidationError("Invalid scanned-PDF page frame")
        left, bottom, right, top = self.crop_box
        axes = (right - left, top - bottom)
        if any(not isfinite(side) or side <= 0 or not isfinite(side * 2) for side in axes):
            raise ValidationError("Scanned-PDF crop bounds require positive dimensions")
        if self.rotation in (90, 270):
            axes = axes[::-1]
        if any(
            not (ceil(side * 2 - 0.002) <= pixels <= ceil(side * 2 + 0.002))
            for side, pixels in zip(axes, (self.width, self.height), strict=True)
        ):
            raise ValidationError("Scanned-PDF render dimensions disagree with crop and rotation")


@dataclass(frozen=True)
class PdfOcrPage:
    number: int
    kind: str
    frame: PdfPageFrame | None = None
    regions: tuple[ReferenceRegion, ...] = ()
    complete: bool = True

    @property
    def verified_blank(self) -> bool:
        return (
            self.complete
            and len(self.regions) == 1
            and (self.regions[0].state, self.regions[0].rectangle) == ("blank", _WHOLE_PAGE)
        )

    def validate(self) -> None:
        if type(self.number) is not int or self.number < 1 or type(self.complete) is not bool:
            raise ValidationError("Invalid scanned-PDF page identity")
        if self.kind == "raster":
            if self.frame is None:
                raise ValidationError("An eligible scanned page must freeze its render frame")
            self.frame.validate()
            validate_regions(self.kind, self.regions, self.complete)
        elif self.kind not in _SKIP or self.frame is not None or self.regions or not self.complete:
            raise ValidationError("A skipped PDF page needs an explicit coverage classification")


@dataclass(frozen=True)
class ScannedPdfFixture:
    """Hash-bound engineering observations. Draft or incomplete page reviews use complete=False."""

    filename: str
    data: bytes
    sha256: str
    pages: tuple[PdfOcrPage, ...] | None
    rejection: str | None = None
    media_type: Literal["application/pdf"] = field(default=_MEDIA, init=False)

    def validate(self) -> None:
        if (
            not isinstance(self.filename, str)
            or not self.filename.lower().endswith(".pdf")
            or not self.filename.isprintable()
            or len(self.filename) > 256
            or any(value in self.filename for value in "/\\:")
            or not isinstance(self.data, bytes)
            or len(self.data) > PPOCR_MAX_BYTES
            or not self.data.startswith(b"%PDF-")
            or sha256(self.data).hexdigest() != self.sha256
        ):
            raise ValidationError("Scanned-PDF fixture requires frozen original PDF bytes and name")
        if self.rejection is not None and self.rejection not in _REJECTIONS:
            raise ValidationError("Unknown scanned-PDF document rejection")
        if self.pages is None:
            if self.rejection not in {"pdf_password_required", "pdf_preflight_failed"}:
                raise ValidationError("Scanned-PDF fixture requires its original page roster")
        elif not self.pages:
            if self.rejection != "pdf_no_pages":
                raise ValidationError("An empty PDF roster requires a no-pages rejection")
        else:
            if self.rejection == "pdf_no_pages":
                raise ValidationError("A nonempty PDF roster cannot claim no pages")
            for number, page in enumerate(self.pages, 1):
                if page.number != number:
                    raise ValidationError("Scanned-PDF reference must cover ordered original pages")
                page.validate()


@dataclass(frozen=True)
class PageOcrObservation:
    number: int
    kind: str
    outcome: str
    reason: str | None = None
    score: ImageOcrScore | None = None
    emitted_lines: int = 0


@dataclass(frozen=True)
class PdfOcrObservation:
    outcome: str
    pages: tuple[PageOcrObservation, ...] = ()
    original_page_count: int | None = None
    reason: str | None = None
    elapsed_ms: int | None = None
    cap_validation: Literal["verified", "unverified"] | None = None
    edits: Edits | None = None
    reference_characters: int = 0
    score_unavailable_reason: str | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def character_error_rate(self) -> float | None:
        return (
            self.edits.total / self.reference_characters
            if self.edits is not None and self.reference_characters
            else None
        )

    @property
    def eligible_pages(self) -> int:
        return sum(page.kind == "raster" for page in self.pages)

    @property
    def evaluated_pages(self) -> int:
        return sum(page.outcome == "evaluated" for page in self.pages)


@dataclass(frozen=True)
class ScannedPdfRun:
    fixture: ScannedPdfFixture
    receipt: IntakeReceipt
    call: FixtureDispatch
    preserved: bool
    observation: PdfOcrObservation


def _readback(fixture, receipt, intake, reader) -> bool:
    return _preserved(fixture, receipt, intake, reader, provenance=_PROVENANCE)


def run_scanned_pdf_fixture(
    fixture: ScannedPdfFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: ScannedPdfRun | None = None,
) -> ScannedPdfRun:
    fixture.validate()
    if previous and (
        previous.fixture != fixture
        or previous.receipt.scope_id != scope_id
        or not previous.preserved
    ):
        raise ValidationError("Scanned-PDF retry requires the original authorized fixture")
    limits = worker_limits_for_runtime(PPOCR_RUNTIME_ID, parser.limits)
    if limits != parser.limits:
        parser = ParserService(parser.source_intake, parser.registry, limits=limits)
    receipt = parser.source_intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=stable_application_id(
            "scanned-pdf-ocr-fixture", scope_id, fixture.filename
        ),
        stream=BytesIO(fixture.data),
        declared_media_type=_MEDIA,
        provenance=_PROVENANCE,
        source_metadata={"filename": fixture.filename},
    )
    if previous and previous.receipt != receipt:
        raise ValidationError("Scanned-PDF retry changed the durable intake receipt")

    def evaluate():
        return parser.evaluate_ppocr_source(
            caller=reader, receipt=receipt, scope_id=scope_id, evaluation_language="en"
        )

    call = observe_fixture_parse(
        parser, reader=reader, receipt=receipt, attempt_number=1, evaluate=evaluate
    )
    if (
        previous
        and previous.call.result is not None
        and call.result is not None
        and (previous.call.result.processing_run.run_id == call.result.processing_run.run_id)
    ):
        raise ValidationError("Scanned-PDF retry requires a fresh evaluation run")
    kept = _readback(fixture, receipt, parser.source_intake, reader)
    return ScannedPdfRun(
        fixture, receipt, call, kept, _score_evidence(fixture, receipt, call, limits, kept)
    )


def score_scanned_pdf_fixture(
    fixture: ScannedPdfFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    *,
    intake: SourceIntakeService,
    reader: CallerContext,
) -> PdfOcrObservation:
    fixture.validate()
    return _score_evidence(
        fixture, receipt, call, limits, _readback(fixture, receipt, intake, reader)
    )


def _outcome_without_pages(fixture, outcome, *, reason=None, elapsed=None) -> PdfOcrObservation:
    # A failed exchange does not reveal how far the worker got. Only known
    # preflight or admission rejections justify marking pages as not started.
    page_outcome = (
        "unobserved"
        if outcome
        in {
            "timeout",
            "wire_limit",
            "unverified_wire_limit",
            "worker_failed",
        }
        else "not_started"
    )
    roster = tuple(
        PageOcrObservation(page.number, page.kind, page_outcome) for page in fixture.pages or ()
    )
    count = len(roster) if fixture.pages is not None else None
    return PdfOcrObservation(
        outcome, roster, count, reason, elapsed, score_unavailable_reason=outcome
    )


def _document_status(fixture: ScannedPdfFixture, limits: ParserLimits) -> str | None:
    if fixture.rejection in {"pdf_password_required", "pdf_preflight_failed"}:
        return fixture.rejection
    if fixture.pages is not None and len(fixture.pages) > min(PPOCR_MAX_PAGES, limits.max_pages):
        return "pdf_page_limit"
    return fixture.rejection


def _expected_status(page: PdfOcrPage, limits: ParserLimits) -> tuple[str, tuple[str, ...]] | None:
    if page.kind != "raster":
        return _SKIP[page.kind]
    if page.frame.width * page.frame.height > min(PPOCR_MAX_PIXELS, limits.max_image_pixels):
        return "ocr_pixel_limit", ()
    return None


def _check_page_lines(page: PdfOcrPage, blocks: list[ParseBlock]):
    for block in blocks:
        coords = block.locator.coordinates
        frame = page.frame
        if (
            coords["page_number_one_based"] != page.number
            or tuple(coords["pdf_crop_box_user_units"]) != frame.crop_box
            or coords["pdf_clockwise_rotation_degrees"] != frame.rotation
            or (coords["render_width_pixels"], coords["render_height_pixels"])
            != (frame.width, frame.height)
            or type(coords["render_dpi"]) is not int
            or coords["render_dpi"] != 144
        ):
            raise ValidationError("PDF OCR line disagrees with its original page frame")
    return tuple(_recognized_line(block) for block in blocks)


def _closed_page(page, blocks, status, details, limits) -> PageOcrObservation:
    expected = _expected_status(page, limits)
    if expected is not None:
        if (status, details) != expected or blocks:
            raise ValidationError("PDF OCR reported an unexpected status for a skipped page")
        return PageOcrObservation(page.number, page.kind, "skipped", status)
    if status not in _RAN | _FAILED or details:
        raise ValidationError("PDF OCR reported an unexpected status for an eligible page")
    lines = _check_page_lines(page, blocks)
    evaluated = status in _RAN
    score = score_ocr_regions(
        page.kind, page.regions, lines, complete=page.complete, evaluated=evaluated
    )
    return PageOcrObservation(
        page.number, page.kind, "evaluated" if evaluated else "failed", status, score, len(lines)
    )


def _interrupted_page(page, blocks, output, cap, budget, digest, limits):
    if _CUT in output.warnings and _TEXT_CUT in output.warnings:
        raise ValidationError("PDF OCR returned incompatible truncation reasons")
    expected = _expected_status(page, limits)
    if expected is not None:
        status, details = expected
        if (
            blocks
            or cap != _CUT
            or _status_fits(
                budget, digest, len(output.blocks), status, page=page.number, details=details
            )
        ):
            raise ValidationError("PDF OCR cap contradicts the next required page status")
        return PageOcrObservation(page.number, page.kind, "interrupted", cap), "verified"
    lines = _check_page_lines(page, blocks)
    score = score_ocr_regions(
        page.kind, page.regions, lines, complete=page.complete, evaluated=False
    )
    validation = _cap_validation(output, budget, digest, limits, page=page.number)
    return PageOcrObservation(
        page.number, page.kind, "interrupted", cap, score, len(lines)
    ), validation


def _document_score(references, observations):
    eligible = tuple(
        (page, result)
        for page, result in zip(references, observations, strict=True)
        if page.kind == "raster"
    )
    if not eligible:
        return None, 0, "no_eligible_scan"
    denominator = sum(
        len(normalize_pdf_text(region.text))
        for page, _ in eligible
        for region in page.regions
        if region.state == "text"
    )
    if any(result.outcome != "evaluated" for _, result in eligible):
        return None, denominator, "incomplete_scan_coverage"
    if any(
        result.score.edits is None
        and not (page.verified_blank and result.score.unavailable_reason == "zero_denominator")
        for page, result in eligible
    ):
        return None, denominator, "unscorable_page"
    if not denominator:
        return None, 0, "zero_denominator"
    edits = tuple(result.score.edits for _, result in eligible if result.score.edits is not None)
    return (
        Edits(
            sum(item.substitutions for item in edits),
            sum(item.deletions for item in edits),
            sum(item.insertions for item in edits),
        ),
        denominator,
        None,
    )


def _score_pages(fixture, output, budget, digest, limits, elapsed):
    pages = fixture.pages
    if not pages or output.completeness[0].expected != len(pages):
        raise ValidationError("PDF OCR page ledger disagrees with the frozen page roster")
    observations = []
    lines = []
    for block in output.blocks:
        if block.kind == "ocr_text_line":
            lines.append(block)
        else:
            observations.append(
                _closed_page(
                    pages[len(observations)],
                    lines,
                    block.value["status"],
                    tuple(block.value["details"]),
                    limits,
                )
            )
            lines = []
    cap = next((warning for warning in (_CUT, _TEXT_CUT) if warning in output.warnings), None)
    validation = None
    if cap:
        interrupted, validation = _interrupted_page(
            pages[len(observations)], lines, output, cap, budget, digest, limits
        )
        observations.append(interrupted)
    observations.extend(
        PageOcrObservation(page.number, page.kind, "unvisited")
        for page in pages[len(observations) :]
    )
    edits, chars, unavailable = _document_score(pages, observations)
    outcome = "partial" if cap or unavailable == "incomplete_scan_coverage" else "evaluated"
    if outcome == "evaluated" and unavailable == "no_eligible_scan":
        outcome = "coverage_only"
    return PdfOcrObservation(
        outcome,
        tuple(observations),
        len(pages),
        cap,
        elapsed,
        validation,
        edits,
        chars,
        unavailable,
    )


def _score_evidence(fixture, receipt, call, limits, kept) -> PdfOcrObservation:
    invalid = PdfOcrObservation("invalid_evidence")
    digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    metadata = {"filename": fixture.filename}
    fingerprint = _request_fingerprint(
        scope_id=receipt.scope_id,
        digest=fixture.sha256,
        declared_media_type=_MEDIA,
        provenance=_PROVENANCE,
        source_metadata=metadata,
    )
    if (
        not kept
        or receipt.request_fingerprint != fingerprint
        or receipt.source_id != stable_application_id("source", receipt.intake_id)
        or receipt.processing_run_id != stable_application_id("processing-run", receipt.intake_id)
        or limits != worker_limits_for_runtime(PPOCR_RUNTIME_ID, limits)
    ):
        return invalid
    result = call.result
    if result is None:
        if isinstance(call.error, ParserCapacityError) and not (
            call.inputs or call.reply or call.worker_configurations
        ):
            return _outcome_without_pages(fixture, "capacity")
        return invalid
    if not _is_bound(result, receipt, digest, limits):
        return invalid
    elapsed, run = result.elapsed_ms, result.processing_run
    if len(fixture.data) > limits.max_input_bytes:
        if (
            not (
                call.inputs
                or call.reply
                or call.error
                or call.worker_configurations
                or result.blocks
                or result.completeness
            )
            and run.status == ProcessingState.FAILED
            and not result.detection.supported
            and (result.detection.family, result.detection.subtype)
            == (InputFamily.UNKNOWN, "input_over_limit")
            and result.detection.warnings == run.warnings == (_INPUT_LIMIT,)
        ):
            return _outcome_without_pages(fixture, "input_limit", elapsed=elapsed)
        return invalid
    dispatch = DispatchInput(fixture.sha256, _MEDIA, metadata, PPOCR_RUNTIME_ID)
    if call.inputs != (dispatch,) or call.worker_configurations != ((limits, False),):
        return invalid
    detection = detect_input(fixture.data, declared_media_type=_MEDIA, source_metadata=metadata)
    if (detection.family, detection.subtype) != (InputFamily.PDF, "pdf") or not detection.supported:
        return invalid
    rejection = _document_status(fixture, limits)
    if call.error is not None:
        if (
            call.reply
            or result.blocks
            or result.completeness
            or run.status != ProcessingState.FAILED
            or (result.detection.family, result.detection.subtype)
            != (InputFamily.UNKNOWN, "worker_failed")
            or run.warnings != _WORKER_FAILURE
        ):
            return invalid
        if call.error.deadline_phase is not None:
            return _outcome_without_pages(
                fixture, "timeout", reason=call.error.deadline_phase, elapsed=elapsed
            )
        if str(call.error) == f"isolated parser failed: {_WIRE}":
            try:
                _encode_json_bounded(
                    {"protocol": _PROTOCOL, "error": _WIRE}, limits.max_output_bytes
                )
            except _OutputLimitExceeded:
                return invalid
            if rejection:
                if _fits(detection, _document_rejection(rejection), limits.max_output_bytes):
                    return invalid
                return _outcome_without_pages(fixture, "wire_limit", elapsed=elapsed)
            minimum = _source_summary((), len(fixture.pages), (), interruption=_CUT)
            outcome = (
                "unverified_wire_limit"
                if _fits(detection, minimum, limits.max_output_bytes)
                else "wire_limit"
            )
            return _outcome_without_pages(fixture, outcome, elapsed=elapsed)
        return _outcome_without_pages(fixture, "worker_failed", elapsed=elapsed)
    try:
        budget = _check_reply(call, digest, detection, limits)
        output = call.reply.output
        verify_ppocr_response(fixture.data, detection, output, PPOCR_NAME, PPOCR_VERSION, limits)
        if rejection:
            if output.status == ProcessingState.UNSUPPORTED and output.warnings == (rejection,):
                return _outcome_without_pages(
                    fixture, "document_rejected", reason=rejection, elapsed=elapsed
                )
            return invalid
        if output.status != ProcessingState.PARTIAL:
            return invalid
        return _score_pages(fixture, output, budget, digest, limits, elapsed)
    except (TypeError, ValueError, KeyError, IndexError, ValidationError, RecursionError):
        return invalid
