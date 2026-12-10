"""Score ordered loose-file replay through M5/M6's per-source services."""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from io import BytesIO
from typing import Literal

from run_m6_fallback_fixture import (
    DispatchInput,
    FixtureDispatch,
    _check_blocks,
    observe_fixture_parse,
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
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import CompletenessLedger, InputFamily, ParseBlock
from memory_service.core.parsing.service import ParserService
from memory_service.core.source_intake import IntakeDeniedError, IntakeIntegrityError
from memory_service.core.source_store import SourceIntegrityError, SourceTooLargeError

Disposition = Literal[
    "complete", "unsupported", "intake_rejected", "timeout", "capacity", "unexpected"
]
_ROUTER = ("unsupported-content-router", "0.1.0")
_DETERMINISTIC = ("stdlib-safe-structured-parser", "1.0.0")
_LEDGER_UNITS = {
    (InputFamily.CONVERSATION, "txt"): "source_bytes",
    (InputFamily.TABLE, "csv"): "table_rows",
}
_WORKER_FAILURE = ("parser_worker_error:ParserWorkerError", "adapter_error:ParserWorkerError")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


@dataclass(frozen=True)
class PartKey:
    upload_id: str
    part_id: str
    filename: str
    media_type: str
    byte_length: int
    sha256: str

    def metadata(self) -> dict[str, object]:
        return {
            "filename": self.filename,
            "fixture_upload_id": self.upload_id,
            "fixture_part_id": self.part_id,
        }


@dataclass(frozen=True)
class SubmittedPart:
    part_id: str
    filename: str
    media_type: str
    data: bytes

    def key(self, upload_id: str) -> PartKey:
        return PartKey(
            upload_id,
            self.part_id,
            self.filename,
            self.media_type,
            len(self.data),
            hashlib.sha256(self.data).hexdigest(),
        )


@dataclass(frozen=True)
class ContentUnit:
    kind: str
    text: str | None
    value: object
    locator: Locator


@dataclass(frozen=True)
class ExpectedPart:
    key: PartKey
    disposition: Disposition
    route: tuple[InputFamily, str] | None = None
    content: tuple[ContentUnit, ...] = ()


@dataclass(frozen=True)
class UploadFixture:
    upload_id: str
    expected: tuple[ExpectedPart, ...]


@dataclass(frozen=True)
class ObservedPart:
    key: PartKey
    position: int
    disposition: Disposition
    receipt: IntakeReceipt | None
    dispatch: FixtureDispatch | None
    readback_matches: bool
    attempt_number: int = 1
    intake_error: SourceTooLargeError | None = None


@dataclass(frozen=True)
class UploadScore:
    true_positive: int
    false_positive: int
    false_negative: int
    order_match: bool
    failures: tuple[str, ...]
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def inventory_f1(self) -> float:
        matched = 2 * self.true_positive
        return matched / (matched + self.false_positive + self.false_negative)

    @property
    def safe_correct(self) -> bool:
        return self.order_match and not (
            self.failures or self.false_positive or self.false_negative
        )


@dataclass(frozen=True)
class UploadRun:
    parts: tuple[ObservedPart, ...]
    score: UploadScore


def _validate_fixture(fixture: UploadFixture) -> None:
    expected = fixture.expected
    if not _ID.fullmatch(fixture.upload_id) or not 1 <= len(expected) <= 16:
        raise ValidationError("Upload fixtures require a bounded parent and reference inventory")
    if len({part.key.part_id for part in expected}) != len(expected):
        raise ValidationError("Upload reference must identify each occurrence separately")
    for part in expected:
        key = part.key
        if (
            key.upload_id != fixture.upload_id
            or not _ID.fullmatch(key.part_id)
            or not re.fullmatch(r"[a-f0-9]{64}", key.sha256)
            or type(key.byte_length) is not int
            or not 0 <= key.byte_length <= 64 * 1024
            or not key.filename
            or not key.media_type
            or part.disposition
            not in {"complete", "unsupported", "intake_rejected", "timeout", "capacity"}
            or (part.route is None) != (part.disposition in {"intake_rejected", "capacity"})
            or bool(part.content) != (part.disposition == "complete")
            or (part.disposition == "complete" and part.route not in _LEDGER_UNITS)
            or (part.route == (InputFamily.CONVERSATION, "txt") and len(part.content) != 1)
        ):
            raise ValidationError("Upload reference has invalid occurrence or disposition labels")


def _validate_submission(parts: tuple[SubmittedPart, ...]) -> None:
    if (
        len(parts) > 16
        or any(
            not _ID.fullmatch(part.part_id)
            or not part.filename
            or not part.media_type
            or not isinstance(part.data, bytes)
            or len(part.data) > 64 * 1024
            for part in parts
        )
        or len({part.part_id for part in parts}) != len(parts)
    ):
        raise ValidationError(
            "Upload requires bounded file bytes and distinct submitted occurrences"
        )


def _outcome(call: FixtureDispatch) -> Disposition:
    if isinstance(call.error, ParserCapacityError):
        return "capacity"
    if call.error is not None and call.error.deadline_phase == "exchange":
        return "timeout"
    if call.error is None and call.result is not None:
        status = call.result.processing_run.status
        if status == ProcessingState.COMPLETE:
            return "complete"
        if status == ProcessingState.UNSUPPORTED:
            return "unsupported"
    return "unexpected"


def _verify_readback(
    parser: ParserService, reader: CallerContext, receipt: IntakeReceipt, key: PartKey, data: bytes
) -> bool:
    try:
        readback = parser.source_intake.read_source(
            caller=reader, source_id=receipt.source_id, scope_id=receipt.scope_id
        )
        with readback.stream as stream:
            item = readback.item
            return (
                (item.source_id, item.scope_id) == (receipt.source_id, receipt.scope_id)
                and item.content_digest == ContentDigest(algorithm="sha256", value=key.sha256)
                and item.declared_media_type == key.media_type
                and item.source_metadata == key.metadata()
                and stream.read(key.byte_length + 1) == data
            )
    except IntakeDeniedError:
        raise
    except (LookupError, IntakeIntegrityError, SourceIntegrityError, OSError):
        return False


def _replay_part(
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
    key: PartKey,
    data: bytes,
    position: int,
    prior: IntakeReceipt | None = None,
    attempt_number: int = 1,
) -> ObservedPart:
    idempotency_key = stable_application_id("fixture-upload-part", key.upload_id, key.part_id)
    try:
        receipt = parser.source_intake.accept(
            caller=writer,
            scope_id=scope_id,
            idempotency_key=idempotency_key,
            stream=BytesIO(data),
            declared_media_type=key.media_type,
            provenance=Provenance(kind="synthetic_upload_fixture"),
            source_metadata=key.metadata(),
        )
    except SourceTooLargeError as error:
        if prior is not None:
            raise
        return ObservedPart(key, position, "intake_rejected", None, None, False, intake_error=error)
    if prior is not None and receipt != prior:
        raise ValidationError("Upload retry does not match its durable intake receipt")
    if receipt.scope_id != scope_id:
        raise ValidationError("Upload receipt has the wrong authorization scope")
    call = observe_fixture_parse(
        parser, reader=reader, receipt=receipt, attempt_number=attempt_number
    )
    preserved = _verify_readback(parser, reader, receipt, key, data)
    return ObservedPart(key, position, _outcome(call), receipt, call, preserved, attempt_number)


def _inventory_binding(row: ObservedPart) -> bool:
    if row.disposition == "intake_rejected":
        return (
            isinstance(row.intake_error, SourceTooLargeError)
            and row.receipt is None
            and row.dispatch is None
            and not row.readback_matches
        )
    return (
        row.intake_error is None
        and row.receipt is not None
        and row.dispatch is not None
        and row.readback_matches
    )


def _exact_content(blocks: tuple[ParseBlock, ...], expected: tuple[ContentUnit, ...]) -> bool:
    if len(blocks) != len(expected):
        return False
    try:
        return all(
            (block.kind, block.text) == (unit.kind, unit.text)
            and not block.warnings
            and canonical_json((block.value, block.locator.model_dump()))
            == canonical_json((unit.value, unit.locator.model_dump()))
            for block, unit in zip(blocks, expected, strict=True)
        )
    except (TypeError, ValueError, RecursionError):
        return False


def _part_matches(expected: ExpectedPart, row: ObservedPart) -> bool:
    if not _inventory_binding(row) or row.disposition != expected.disposition:
        return False
    if row.receipt is None:
        return True
    call = row.dispatch
    assert call is not None
    if row.disposition == "capacity":
        return (
            isinstance(call.error, ParserCapacityError)
            and not call.inputs
            and call.result is None
            and call.reply is None
        )
    if (
        call.inputs != (DispatchInput(row.key.sha256, row.key.media_type, row.key.metadata()),)
        or call.result is None
    ):
        return False
    result, receipt = call.result, row.receipt
    digest = ContentDigest(algorithm="sha256", value=row.key.sha256)
    run_id = (
        receipt.processing_run_id
        if row.attempt_number == 1
        else stable_application_id(
            "processing-run-attempt", receipt.processing_run_id, str(row.attempt_number)
        )
    )
    run = result.processing_run
    if (
        (result.source_id, result.scope_id, result.source_digest, run.source_id, run.run_id)
        != (receipt.source_id, receipt.scope_id, digest, receipt.source_id, run_id)
        or run.output_ids != tuple(block.block_id for block in result.blocks)
        or (result.detection.family, result.detection.subtype) != expected.route
    ):
        return False
    if row.disposition == "timeout":
        return (
            call.error is not None
            and call.error.deadline_phase == "exchange"
            and call.reply is None
            and run.status == ProcessingState.FAILED
            and run.warnings == _WORKER_FAILURE
            and not result.blocks
            and not result.completeness
        )
    reply = call.reply
    if reply is None or call.error is not None:
        return False
    identity = (reply.adapter_name, reply.adapter_version)
    if (
        reply.detection != result.detection
        or reply.output.status != run.status
        or not _check_blocks(reply, result, digest)
    ):
        return False
    if row.disposition == "unsupported":
        return (
            identity == _ROUTER
            and not reply.detection.supported
            and run.status == ProcessingState.UNSUPPORTED
            and not result.blocks
            and not result.completeness
            and not reply.output.completeness
            and run.warnings == reply.output.warnings == result.detection.warnings
        )
    assert expected.route is not None
    count = len(expected.content)
    ledger = CompletenessLedger(
        unit_name=_LEDGER_UNITS[expected.route],
        expected=count,
        attempted=count,
        completed=count,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    return (
        identity == _DETERMINISTIC
        and reply.detection.supported
        and (run.tool_name, run.tool_version) == identity
        and result.is_complete()
        and result.completeness == reply.output.completeness == (ledger,)
        and not run.warnings
        and not reply.output.warnings
        and _exact_content(reply.output.blocks, expected.content)
        and _exact_content(result.blocks, expected.content)
    )


def score_upload(fixture: UploadFixture, rows: tuple[ObservedPart, ...]) -> UploadScore:
    _validate_fixture(fixture)
    expected = {part.key: part for part in fixture.expected}
    source_ids = Counter(row.receipt.source_id for row in rows if row.receipt is not None)
    observed = Counter(
        row.key
        for row in rows
        if _inventory_binding(row)
        and (row.receipt is None or source_ids[row.receipt.source_id] == 1)
    )
    matched = sum((Counter(expected.keys()) & observed).values())
    order_match = all(type(row.position) is int for row in rows) and tuple(
        (row.position, row.key) for row in rows
    ) == tuple(enumerate(expected))
    failures = [
        f"{row.key.part_id}:invalid_binding_or_outcome"
        for row in rows
        if row.key not in expected or not _part_matches(expected[row.key], row)
    ]
    if any(count > 1 for count in source_ids.values()):
        failures.append("accepted_occurrences_share_source_identity")
    return UploadScore(
        matched, len(rows) - matched, len(expected) - matched, order_match, tuple(failures)
    )


def run_upload_fixture(
    fixture: UploadFixture,
    parts: tuple[SubmittedPart, ...],
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
) -> UploadRun:
    _validate_fixture(fixture)
    _validate_submission(parts)
    rows = tuple(
        _replay_part(
            parser,
            writer=writer,
            reader=reader,
            scope_id=scope_id,
            key=part.key(fixture.upload_id),
            data=part.data,
            position=position,
        )
        for position, part in enumerate(parts)
    )
    return UploadRun(rows, score_upload(fixture, rows))


def retry_upload_part(
    upload_id: str,
    part: SubmittedPart,
    previous: ObservedPart,
    parser: ParserService,
    *,
    writer: CallerContext,
    reader: CallerContext,
    scope_id: str,
) -> ObservedPart:
    _validate_submission((part,))
    key = part.key(upload_id)
    if previous.receipt is None or previous.key != key or previous.receipt.scope_id != scope_id:
        raise ValidationError("Upload retry must match its accepted occurrence, scope, and bytes")
    return _replay_part(
        parser,
        writer=writer,
        reader=reader,
        scope_id=scope_id,
        key=key,
        data=part.data,
        position=previous.position,
        prior=previous.receipt,
        attempt_number=previous.attempt_number + 1,
    )
