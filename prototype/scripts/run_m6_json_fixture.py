"""Run one approved engineering fixture through the isolated baseline JSON parser."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, NamedTuple

from score_m6_json_fixture import (
    JsonDocumentObservation,
    JsonFixtureScore,
    JsonObservation,
    prepare_json_fixture,
    score_prepared_json_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState, _thaw_json
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.isolated import (
    ParserCapacityError,
    ParserWorkerError,
    WorkerDeadlinePhase,
    parse_source_isolated,
)
from memory_service.core.parsing.models import AdapterOutput, Detection, InputFamily, ParserLimits
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID


class WorkerReply(NamedTuple):
    detection: Detection
    output: AdapterOutput
    adapter_name: str
    adapter_version: str


@dataclass(frozen=True)
class WorkerFailure:
    category: Literal["capacity", "timeout", "worker_error", "invalid_reply"]
    detail: str
    deadline_phase: WorkerDeadlinePhase | None = None


@dataclass(frozen=True)
class JsonFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: JsonFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def run_baseline_fixture_worker(
    source_bytes: bytes,
    *,
    filename: str | None,
    media_type: str,
    limits: ParserLimits,
) -> tuple[WorkerReply | None, WorkerFailure | None]:
    """Run an engineering fixture with the approved baseline worker."""
    return run_fixture_worker(
        source_bytes,
        filename=filename,
        media_type=media_type,
        limits=limits,
        runtime_id=BASELINE_RUNTIME_ID,
    )


def run_fixture_worker(
    source_bytes: bytes,
    *,
    filename: str | None,
    media_type: str,
    limits: ParserLimits,
    runtime_id: str,
) -> tuple[WorkerReply | None, WorkerFailure | None]:
    """Run a fixture with the profile selected by its trusted engineering harness."""
    try:
        reply = WorkerReply(
            *parse_source_isolated(
                source_bytes,
                declared_media_type=media_type,
                source_metadata={"filename": filename} if filename is not None else {},
                limits=limits,
                runtime_id=runtime_id,
            )
        )
    except ParserCapacityError as error:
        return None, WorkerFailure("capacity", str(error))
    except ParserWorkerError as error:
        if error.deadline_phase is None:
            return None, WorkerFailure("worker_error", str(error))
        return None, WorkerFailure("timeout", str(error), error.deadline_phase)
    return reply, None


def _observe_reply(reply: WorkerReply, source_sha256: str, source_size: int) -> JsonObservation:
    detection, output, name, version = reply
    route = (detection.family, detection.subtype)
    if name == "unsupported-content-router":
        if (
            version != "0.1.0"
            or output.status != ProcessingState.UNSUPPORTED
            or output.blocks
            or output.completeness
        ):
            raise ValidationError("Unsupported reply has inconsistent identity or content")
        if route == (InputFamily.STRUCTURED, "json_malformed"):
            if (
                not detection.supported
                or "json_like_prefix" not in detection.evidence
                or "no_validated_adapter_for_detected_family" not in output.warnings
            ):
                raise ValidationError("Malformed JSON rejection lacks baseline detector evidence")
            return JsonObservation("malformed")
        if detection.family != InputFamily.UNKNOWN or detection.supported:
            raise ValidationError("Unsupported router disagrees with the detected baseline route")
        return JsonObservation("unsupported")
    if (
        route != (InputFamily.STRUCTURED, "json")
        or not detection.supported
        or (name, version) != (DeterministicAdapter.name, DeterministicAdapter.version)
    ):
        raise ValidationError("Unexpected baseline JSON worker identity or route")
    if output.status not in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}:
        raise ValidationError("Unexpected status for a document adapter reply")
    if len(output.blocks) > 1:
        raise ValidationError("A single-document JSON reply contains multiple blocks")

    complete = (
        output.status == ProcessingState.COMPLETE
        and bool(output.completeness)
        and all(ledger.is_complete() for ledger in output.completeness)
    )
    if not output.blocks:
        if complete:
            raise ValidationError("A complete JSON reply omitted its document block")
        return JsonObservation("partial")

    (block,) = output.blocks
    if block.source_digest.value != source_sha256:
        raise ValidationError("JSON block digest does not match the fixture bytes")
    if block.kind != "json_value" or block.text is None or "value" not in block.model_fields_set:
        raise ValidationError("JSON reply omitted the typed document value or text")
    coordinates = block.locator.coordinates
    start, end = coordinates.get("byte_start"), coordinates.get("byte_end")
    if (
        block.locator.kind != "json_document"
        or type(coordinates.get("record_index")) is not int
        or coordinates["record_index"] != 0
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= source_size
    ):
        raise ValidationError("JSON reply has an invalid document locator")
    if complete and (
        len(output.completeness) != 1
        or output.completeness[0].unit_name != "json_document"
        or output.completeness[0].completed != 1
    ):
        raise ValidationError("JSON reply has inconsistent complete document counts")
    document = JsonDocumentObservation(_thaw_json(block.value), block.text, (start, end))
    return JsonObservation("complete" if complete else "partial", document)


def run_json_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> JsonFixtureRun:
    """Join one worker outcome to a preflighted reference in the evaluator process."""
    fixture = prepare_json_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes, filename="fixture.json", media_type="application/json", limits=limits
    )
    if failure is not None:
        observation = JsonObservation("timeout" if failure.category == "timeout" else "failed")
    else:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture.source_sha256, len(source_bytes))
            score = score_prepared_json_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
            observation = JsonObservation("failed")
        else:
            return JsonFixtureRun(fixture.source_sha256, limits, score, reply)

    score = score_prepared_json_fixture(fixture, observation)
    return JsonFixtureRun(fixture.source_sha256, limits, score, reply, failure)
