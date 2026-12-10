"""Evaluate the pinned PP-OCR image profile on authorized, frozen engineering fixtures."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from io import BytesIO
from struct import unpack_from
from typing import Literal

from run_m6_fallback_fixture import (
    DispatchInput,
    FixtureDispatch,
    _check_blocks,
    observe_fixture_parse,
)
from score_m6_image_ocr_fixture import (
    ImageOcrReference,
    ImageOcrScore,
    RecognizedLine,
    score_image_ocr,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    Locator,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.isolated import ParserCapacityError, worker_limits_for_runtime
from memory_service.core.parsing.models import InputFamily, ParseBlock, ParserLimits
from memory_service.core.parsing.output_budget import (
    OutputBudget,
    ParserOutputBudgetExceeded,
    _json_size,
)
from memory_service.core.parsing.ppocr_adapter import (
    _CUT,
    _RAN,
    _TEXT_CUT,
    PPOCR_MAX_BYTES,
    PPOCR_MAX_PIXELS,
    PPOCR_NAME,
    PPOCR_VERSION,
    _source_summary,
    verify_ppocr_response,
)
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.windows_launcher import PPOCR_RUNTIME_ID
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded
from memory_service.core.source_intake import (
    IntakeDeniedError,
    IntakeIntegrityError,
    SourceIntakeService,
    _request_fingerprint,
)
from memory_service.core.source_store import SourceIntegrityError

_FORMATS = {
    ".png": ("png", "image/png", b"\x89PNG\r\n\x1a\n"),
    ".jpg": ("jpeg", "image/jpeg", b"\xff\xd8\xff"),
    ".jpeg": ("jpeg", "image/jpeg", b"\xff\xd8\xff"),
}
_PROVENANCE = Provenance(kind="synthetic_printed_english_image_ocr_fixture")
_IDENTITY = PPOCR_NAME, PPOCR_VERSION
_INPUT_LIMIT = "source exceeds the configured M6 input-byte limit"
_WORKER_FAILURE = ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
_WIRE = "normalized_output_exceeded_limit"
_SOF = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
_DIAGNOSTICS = frozenset(
    {"ocr_image_decode_failed", "ocr_frame_out_of_scope", "ocr_image_orientation_unknown"}
)


@dataclass(frozen=True)
class ImageOcrFixture:
    filename: str
    data: bytes
    sha256: str
    reference: ImageOcrReference | None
    rejection: str | None = None
    declared_media_type: str | None = None

    @property
    def format(self) -> tuple[str, str, bytes]:
        suffix = "." + self.filename.rsplit(".", 1)[-1].lower()
        if suffix not in _FORMATS:
            raise ValidationError("The image OCR fixture must be PNG or JPEG")
        return _FORMATS[suffix]

    @property
    def media_type(self) -> str:
        return self.declared_media_type or self.format[1]

    def validate(self) -> None:
        if (
            not isinstance(self.filename, str)
            or not self.filename.isprintable()
            or len(self.filename) > 256
            or any(c in self.filename for c in "/\\:")
            or not isinstance(self.data, bytes)
            or len(self.data) > PPOCR_MAX_BYTES
            or sha256(self.data).hexdigest() != self.sha256
        ):
            raise ValidationError("OCR fixture bytes and filename must match a frozen image")
        subtype, media_type, signature = self.format
        if not self.data.startswith(signature) or self.media_type not in (
            "image/png",
            "image/jpeg",
        ):
            raise ValidationError("The PNG/JPEG fixture signature or declared type is invalid")
        if self.reference is None:
            allowed = (*_DIAGNOSTICS, "ocr_declared_media_type_mismatch")
            if self.rejection not in allowed or (
                (self.media_type != media_type)
                != (self.rejection == "ocr_declared_media_type_mismatch")
            ):
                raise ValidationError("An unscored image fixture requires its expected rejection")
            return
        if self.rejection is not None or self.media_type != media_type:
            raise ValidationError("A scored OCR fixture requires an admitted image")
        self.reference.validate()
        frame = (self.reference.width, self.reference.height, self.reference.orientation)
        if _stored_frame(self.data, subtype) != frame:
            raise ValidationError("Image reference frame disagrees with the original image headers")


def _exif_orientation(tiff: bytes) -> int:
    """Read only the IFD0 orientation tag from the bounded fixture metadata."""
    if len(tiff) < 8 or tiff[:4] not in (b"II*\x00", b"MM\x00*"):
        raise ValidationError("Invalid OCR fixture EXIF metadata")
    order = "<" if tiff[:2] == b"II" else ">"
    offset = unpack_from(order + "I", tiff, 4)[0]
    if not 8 <= offset <= len(tiff) - 2:
        raise ValidationError("Invalid OCR fixture EXIF directory")
    count = unpack_from(order + "H", tiff, offset)[0]
    start = offset + 2
    if start + count * 12 > len(tiff):
        raise ValidationError("Truncated OCR fixture EXIF directory")
    orientation = None
    for position in range(start, start + count * 12, 12):
        tag, field_type, elements = unpack_from(order + "HHI", tiff, position)
        if tag == 274:
            if orientation is not None or field_type != 3 or elements != 1:
                raise ValidationError("Ambiguous OCR fixture EXIF orientation")
            orientation = unpack_from(order + "H", tiff, position + 8)[0]
            if not 1 <= orientation <= 8:
                raise ValidationError("Out-of-scope OCR fixture EXIF orientation")
    return 1 if orientation is None else orientation


def _stored_frame(data: bytes, subtype: str) -> tuple[int, int, int]:
    """Read dimensions and orientation without decoding untrusted image pixels on the host."""
    orientation = None
    if subtype == "png":
        if len(data) < 33 or data[8:16] != b"\x00\x00\x00\rIHDR":
            raise ValidationError("Missing OCR fixture PNG frame")
        width, height = unpack_from(">II", data, 16)
        offset = 33
        while offset + 12 <= len(data):
            size, kind = unpack_from(">I4s", data, offset)
            start, end = offset + 8, offset + 8 + size
            if end + 4 > len(data):
                break
            if kind == b"eXIf":
                if orientation is not None:
                    raise ValidationError("Duplicate OCR fixture EXIF metadata")
                orientation = _exif_orientation(data[start:end])
            if kind == b"IEND" and size == 0 and end + 4 == len(data):
                return width, height, orientation or 1
            offset = end + 4
        raise ValidationError("PNG OCR fixture is missing its complete container")

    dimensions = None
    offset = 2
    while offset < len(data) and data[offset] == 0xFF:
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset + 3 > len(data):
            break
        marker, size = unpack_from(">BH", data, offset)
        start, end = offset + 3, offset + 1 + size
        if size < 2 or end > len(data):
            break
        if marker == 0xDA and dimensions is not None:
            return *dimensions, orientation or 1
        if marker in _SOF and end - start >= 6:
            height, width = unpack_from(">HH", data, start + 1)
            if dimensions is not None:
                raise ValidationError("Duplicate OCR fixture JPEG frame")
            dimensions = width, height
        if marker == 0xE1 and data[start : min(end, start + 6)] == b"Exif\x00\x00":
            if orientation is not None:
                raise ValidationError("Duplicate OCR fixture EXIF metadata")
            orientation = _exif_orientation(data[start + 6 : end])
        offset = end
    raise ValidationError("Missing OCR fixture JPEG frame or scan")


@dataclass(frozen=True)
class OcrObservation:
    outcome: str
    score: ImageOcrScore | None = None
    elapsed_ms: int | None = None
    reason: str | None = None
    emitted_lines: int = 0
    cap_validation: Literal["verified", "unverified"] | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)


@dataclass(frozen=True)
class ImageOcrRun:
    fixture: ImageOcrFixture
    receipt: IntakeReceipt
    call: FixtureDispatch
    preserved: bool
    observation: OcrObservation


def _preserved(fixture, receipt, intake, reader, *, provenance=_PROVENANCE) -> bool:
    try:
        read = intake.read_source(
            caller=reader, source_id=receipt.source_id, scope_id=receipt.scope_id
        )
        with read.stream as stream:
            return (
                (read.item.source_id, read.item.scope_id) == (receipt.source_id, receipt.scope_id)
                and read.item.source_metadata == {"filename": fixture.filename}
                and read.item.provenance == provenance
                and read.item.declared_media_type == fixture.media_type
                and read.item.content_digest
                == ContentDigest(algorithm="sha256", value=fixture.sha256)
                and stream.read(len(fixture.data) + 1) == fixture.data
            )
    except IntakeDeniedError:
        raise
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError):
        return False


def run_image_ocr_fixture(
    fixture: ImageOcrFixture,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    previous: ImageOcrRun | None = None,
) -> ImageOcrRun:
    fixture.validate()
    if previous and (
        previous.fixture != fixture
        or previous.receipt.scope_id != scope_id
        or not previous.preserved
    ):
        raise ValidationError("Image OCR retry requires the original authorized fixture")
    limits = worker_limits_for_runtime(PPOCR_RUNTIME_ID, parser.limits)
    if limits != parser.limits:
        parser = ParserService(parser.source_intake, parser.registry, limits=limits)
    receipt = parser.source_intake.accept(
        caller=writer,
        scope_id=scope_id,
        idempotency_key=stable_application_id(
            "printed-ocr-image-fixture", scope_id, fixture.filename
        ),
        stream=BytesIO(fixture.data),
        declared_media_type=fixture.media_type,
        provenance=_PROVENANCE,
        source_metadata={"filename": fixture.filename},
    )
    if previous and previous.receipt != receipt:
        raise ValidationError("Image OCR retry changed its durable intake receipt")

    def evaluate():
        # The service validates this private argument. The worker dispatch does not carry a label.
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
        raise ValidationError("Image OCR retry requires a fresh evaluation run")
    kept = _preserved(fixture, receipt, parser.source_intake, reader)
    return ImageOcrRun(
        fixture, receipt, call, kept, _score_evidence(fixture, receipt, call, limits, kept)
    )


def _is_bound(result, receipt, digest, limits) -> bool:
    run = result.processing_run
    prefix, _, suffix = run.run_id.rpartition("_")
    return (
        (result.source_id, result.scope_id, result.source_digest)
        == (receipt.source_id, receipt.scope_id, digest)
        and prefix == "parser-evaluation-run"
        and len(suffix) == 64
        and all(c in "0123456789abcdef" for c in suffix)
        and run.source_id == receipt.source_id
        and run.configuration_version == limits.config_version
        and run.output_ids == tuple(block.block_id for block in result.blocks)
    )


def _fits(detection, output, maximum: int) -> bool:
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "output": output,
                "adapter_name": _IDENTITY[0],
                "adapter_version": _IDENTITY[1],
            },
            maximum,
        )
    except _OutputLimitExceeded:
        return False
    return True


def _check_reply(call, digest, detection, limits) -> OutputBudget:
    reply, result = call.reply, call.result
    if (
        reply is None
        or result is None
        or reply.detection != detection
        or result.detection != detection
    ):
        raise ValidationError("OCR detection and worker evidence disagree")
    run, output = result.processing_run, reply.output
    if (
        (reply.adapter_name, reply.adapter_version) != _IDENTITY
        or (run.tool_name, run.tool_version) != _IDENTITY
        or output.status != run.status
        or output.completeness != result.completeness
        or run.warnings != (*detection.warnings, *output.warnings)
        or not _check_blocks(reply, result, digest)
        or not _fits(detection, output, limits.max_output_bytes)
    ):
        raise ValidationError("OCR worker evidence did not survive its public binding")
    budget = OutputBudget(limits.max_output_bytes)
    for raw, bound in zip(output.blocks, result.blocks, strict=True):
        if (
            canonical_json(raw.model_dump(mode="json", exclude={"run_id", "block_id"}))
            != canonical_json(bound.model_dump(mode="json", exclude={"run_id", "block_id"}))
            or raw.locator.original_label is not None
        ):
            raise ValidationError("OCR bound and raw evidence differ in type or fields")
        budget.reserve_block(raw.model_dump(mode="python"))
    return budget


def _status_fits(
    budget: OutputBudget,
    digest: ContentDigest,
    index: int,
    status: str,
    *,
    page: int | None = None,
    details: tuple[str, ...] = (),
) -> bool:
    candidate = ParseBlock(
        block_id=f"adapter-block-{index}",
        kind="ocr_source_status",
        text=None,
        value={"status": status, "details": list(details)},
        locator=(
            Locator(kind="ocr_source_image", coordinates={})
            if page is None
            else Locator(kind="pdf_page", coordinates={"page_number_one_based": page})
        ),
        source_digest=digest,
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
    )
    try:
        budget.reserve_block(candidate.model_dump(mode="python"))
    except ParserOutputBudgetExceeded:
        return False
    return True


def _cap_validation(
    output, budget, digest, limits, *, page: int | None = None
) -> Literal["verified", "unverified"]:
    used_text = sum(len(block.text or "") for block in output.blocks)
    if _TEXT_CUT in output.warnings:
        if _CUT in output.warnings:
            raise ValidationError("The OCR worker reported two incompatible cap reasons")
        return "verified" if used_text == limits.max_text_characters else "unverified"
    # A status can close the image after any line prefix. The empty status is a
    # lower bound for both a valid closing status and a more detailed line block.
    if not _status_fits(budget, digest, len(output.blocks), "", page=page):
        return "verified"
    # Bound the next legal line or status, including JSON escapes and all fixed fields.
    remaining = limits.max_text_characters - used_text
    upper = 6 * remaining + 4096
    envelope = min(64 * 1024, limits.max_output_bytes // 4)
    reserve = min(128, limits.max_output_bytes - envelope)
    # Read the reservation size, including conservatively escaped controls, rather
    # than the potentially smaller bytes sent to the parent.
    prefix = sum(
        _json_size(block.model_dump(mode="python"), limits.max_output_bytes) + reserve
        for block in output.blocks
    )
    if upper + prefix + envelope + reserve <= limits.max_output_bytes:
        raise ValidationError("The maximum possible next OCR block fits the output budget")
    return "unverified"


def _line(block, reference: ImageOcrReference) -> RecognizedLine:
    c = block.locator.coordinates
    if (c["image_width_pixels"], c["image_height_pixels"], c["image_exif_orientation"]) != (
        reference.width,
        reference.height,
        reference.orientation,
    ):
        raise ValidationError("OCR geometry disagrees with the frozen stored-image frame")
    return _recognized_line(block)


def _recognized_line(block) -> RecognizedLine:
    polygon = tuple(tuple(point) for point in block.locator.coordinates["polygon"])
    xs, ys = zip(*polygon, strict=True)
    return RecognizedLine(
        (min(xs), min(ys), max(xs), max(ys)),
        block.text,
        block.value["recognition_confidence"],
        polygon,
    )


def score_image_ocr_fixture(
    fixture: ImageOcrFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    *,
    intake: SourceIntakeService,
    reader: CallerContext,
) -> OcrObservation:
    fixture.validate()
    kept = _preserved(fixture, receipt, intake, reader)
    return _score_evidence(fixture, receipt, call, limits, kept)


def _score_evidence(
    fixture: ImageOcrFixture,
    receipt: IntakeReceipt,
    call: FixtureDispatch,
    limits: ParserLimits,
    preserved: bool,
) -> OcrObservation:
    invalid = OcrObservation("invalid_evidence")
    digest = ContentDigest(algorithm="sha256", value=fixture.sha256)
    metadata = {"filename": fixture.filename}
    fingerprint = _request_fingerprint(
        scope_id=receipt.scope_id,
        digest=fixture.sha256,
        declared_media_type=fixture.media_type,
        provenance=_PROVENANCE,
        source_metadata=metadata,
    )
    if (
        not preserved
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
            return OcrObservation("capacity")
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
            return OcrObservation("input_limit", elapsed_ms=elapsed)
        return invalid
    expected = DispatchInput(fixture.sha256, fixture.media_type, metadata, PPOCR_RUNTIME_ID)
    if call.inputs != (expected,) or call.worker_configurations != ((limits, False),):
        return invalid
    detection = detect_input(
        fixture.data, declared_media_type=fixture.media_type, source_metadata=metadata
    )
    if (detection.family, detection.subtype) != (InputFamily.IMAGE, fixture.format[0]):
        return invalid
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
            return OcrObservation("timeout", elapsed_ms=elapsed, reason=call.error.deadline_phase)
        if str(call.error) == f"isolated parser failed: {_WIRE}":
            try:
                _encode_json_bounded(
                    {"protocol": _PROTOCOL, "error": _WIRE}, limits.max_output_bytes
                )
            except _OutputLimitExceeded:
                return invalid
            smallest = _source_summary((), 1, (), interruption=_CUT)
            proven = fixture.reference is not None and not _fits(
                detection, smallest, limits.max_output_bytes
            )
            return OcrObservation(
                "wire_limit" if proven else "unverified_wire_limit", elapsed_ms=elapsed
            )
        return OcrObservation("worker_failed", elapsed_ms=elapsed)

    try:
        budget = _check_reply(call, digest, detection, limits)
        output = call.reply.output
        verify_ppocr_response(fixture.data, detection, output, *_IDENTITY, limits)
        if output.status == ProcessingState.UNSUPPORTED:
            return (
                OcrObservation("rejected", elapsed_ms=elapsed, reason=fixture.rejection)
                if output.warnings == (fixture.rejection,)
                else invalid
            )
        cap = next((reason for reason in (_CUT, _TEXT_CUT) if reason in output.warnings), None)
        reference = fixture.reference
        status = None if cap else output.blocks[-1].value["status"]
        if reference is None:
            if status == fixture.rejection and len(output.blocks) == 1:
                return OcrObservation("rejected", elapsed_ms=elapsed, reason=status)
            if (
                cap == _CUT
                and _TEXT_CUT not in output.warnings
                and not output.blocks
                and fixture.rejection in _DIAGNOSTICS
                and not _status_fits(budget, digest, 0, fixture.rejection)
            ):
                return OcrObservation(
                    "partial", elapsed_ms=elapsed, reason=cap, cap_validation="verified"
                )
            return invalid
        pixel_limit = reference.width * reference.height > min(
            PPOCR_MAX_PIXELS, limits.max_image_pixels
        )
        if pixel_limit:
            if status == "ocr_pixel_limit":
                return OcrObservation("pixel_limit", elapsed_ms=elapsed, reason=status)
            if (
                cap == _CUT
                and _TEXT_CUT not in output.warnings
                and not output.blocks
                and not _status_fits(budget, digest, 0, "ocr_pixel_limit")
            ):
                return OcrObservation(
                    "partial", elapsed_ms=elapsed, reason=cap, cap_validation="verified"
                )
            return invalid
        if status == "ocr_pixel_limit":
            return invalid
        if (
            not cap
            and status not in _RAN
            and status
            not in {"ocr_invalid_model_result", "ocr_valid_prefix_before_invalid_model_result"}
        ):
            return invalid
        validation = _cap_validation(output, budget, digest, limits) if cap else None
        lines = tuple(
            _line(block, reference) for block in output.blocks if block.kind == "ocr_text_line"
        )
        score = score_image_ocr(reference, lines, evaluated=status in _RAN)
    except (TypeError, ValueError, KeyError, IndexError, ValidationError, RecursionError):
        return invalid
    return OcrObservation(
        "evaluated" if status in _RAN else "partial",
        score,
        elapsed,
        cap or status,
        len(lines),
        validation,
    )
