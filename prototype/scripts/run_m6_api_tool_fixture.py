"""Run saved JSON API and tool fixtures through the Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import (
    WorkerFailure,
    WorkerReply,
    run_baseline_fixture_worker,
)
from run_m6_json_fixture import (
    _observe_reply as _observe_json_reply,
)
from score_m6_api_tool_fixture import (
    API_TOOL_FILENAME,
    API_TOOL_MEDIA_TYPE,
    ApiToolObservation,
    ApiToolScore,
    PreparedApiToolFixture,
    Status,
    prepare_api_tool_fixture,
    score_prepared_api_tool_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded

_JSON_ROUTE = (InputFamily.STRUCTURED, "json")
_MALFORMED_ROUTE = (InputFamily.STRUCTURED, "json_malformed")
_UNSUPPORTED_REASON = "no_validated_adapter_for_detected_family"
_OUTPUT_CAP = "adapter_output_byte_limit_reached"
_WORKER_ID = "m6-isolated-worker"
_SELECTOR = "m6-locator.v1"
_COMPLETE_LEDGER = CompletenessLedger(
    unit_name="json_document",
    expected=1,
    attempted=1,
    completed=1,
    skipped=0,
    failed=0,
    verifiable=True,
)
_CAP_LEDGER = CompletenessLedger(
    unit_name="adapter_output_blocks",
    expected=None,
    attempted=1,
    completed=0,
    skipped=1,
    failed=0,
    reasons=(_OUTPUT_CAP,),
    verifiable=False,
)


@dataclass(frozen=True)
class ApiToolFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: ApiToolScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _document_locator(start: int, end: int) -> Locator:
    return Locator(
        kind="json_document",
        coordinates={"byte_start": start, "byte_end": end, "record_index": 0},
        original_label="UTF-8 source byte range",
    )


def _document_exceeds_reservation(fixture: PreparedApiToolFixture, limits: ParserLimits) -> bool:
    document = fixture.document
    if document is None or document.byte_span is None:
        return False
    original_block = ParseBlock(
        block_id="adapter-block-0",
        kind="json_value",
        value=document.value,
        text=document.exact_text,
        locator=_document_locator(*document.byte_span),
        source_digest=ContentDigest(algorithm="sha256", value=fixture.source_sha256),
        run_id=_WORKER_ID,
        selector_version=_SELECTOR,
    )
    try:
        OutputBudget(limits.max_output_bytes).reserve_block(original_block.model_dump())
    except ParserOutputBudgetExceeded:
        return True
    return False


def _verify_response_size(reply: WorkerReply, limits: ParserLimits) -> None:
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": reply.detection,
                "adapter_name": reply.adapter_name,
                "adapter_version": reply.adapter_version,
                "output": reply.output,
            },
            limits.max_output_bytes,
        )
    except _OutputLimitExceeded as error:
        raise ValidationError(
            "Saved JSON reply cannot fit the applied wire response limit"
        ) from error
    except (TypeError, ValueError, RecursionError) as error:
        raise ValidationError(
            "Saved JSON reply cannot be encoded as a valid worker response"
        ) from error


def _observe_reply(
    reply: WorkerReply, fixture: PreparedApiToolFixture, source_size: int, limits: ParserLimits
) -> ApiToolObservation:
    detection, output, name, version = reply
    if source_size > limits.max_input_bytes:
        raise ValidationError("Saved JSON worker reply contradicts the applied input byte limit")
    route = (detection.family, detection.subtype)
    if route == _MALFORMED_ROUTE:
        if (
            fixture.expected_status != "malformed"
            or _observe_json_reply(reply, fixture.source_sha256, source_size).status != "malformed"
            or output.warnings != (_UNSUPPORTED_REASON,)
        ):
            raise ValidationError(
                "Malformed saved JSON reply lacks the canonical rejection receipt"
            )
        _verify_response_size(reply, limits)
        return ApiToolObservation("malformed")
    if route != _JSON_ROUTE:
        return ApiToolObservation("other_route")
    if not detection.supported or (name, version) != (
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    ):
        raise ValidationError("Unexpected identity for the saved JSON worker")
    _verify_response_size(reply, limits)
    if output.warnings == (_OUTPUT_CAP,):
        if (
            output.status != ProcessingState.PARTIAL
            or output.blocks
            or output.completeness != (_CAP_LEDGER,)
            or not _document_exceeds_reservation(fixture, limits)
        ):
            raise ValidationError("Saved JSON output cap lacks a credible one-block receipt")
        return ApiToolObservation("output_cap")
    if (
        output.status != ProcessingState.COMPLETE
        or len(output.blocks) != 1
        or output.warnings
        or output.completeness != (_COMPLETE_LEDGER,)
    ):
        raise ValidationError(
            "Saved JSON reply needs a complete document or a verified cap receipt"
        )
    (block,) = output.blocks
    expected = fixture.document
    if (
        expected is None
        or expected.byte_span is None
        or block.block_id != "adapter-block-0"
        or block.run_id != _WORKER_ID
        or block.selector_version != _SELECTOR
        or block.warnings
        or block.source_digest.algorithm != "sha256"
        or block.locator != _document_locator(*expected.byte_span)
    ):
        raise ValidationError(
            "Saved JSON block contradicts the source document locator or metadata"
        )
    observation = _observe_json_reply(reply, fixture.source_sha256, source_size)
    return ApiToolObservation("complete", observation.document)


def _failure_status(failure: WorkerFailure) -> Status:
    if failure.category in {"timeout", "capacity", "invalid_reply"}:
        return failure.category
    if failure.detail == "isolated parser failed: normalized_output_exceeded_limit":
        return "wire_failure"
    return "failed"


def run_api_tool_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> ApiToolFixtureRun:
    fixture = prepare_api_tool_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename=API_TOOL_FILENAME,
        media_type=API_TOOL_MEDIA_TYPE,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture, len(source_bytes), limits)
            score = score_prepared_api_tool_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return ApiToolFixtureRun(fixture.source_sha256, limits, score, reply)
    score = score_prepared_api_tool_fixture(fixture, ApiToolObservation(_failure_status(failure)))
    return ApiToolFixtureRun(fixture.source_sha256, limits, score, reply, failure)
