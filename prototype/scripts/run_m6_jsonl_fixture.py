"""Run JSON Lines engineering fixtures through the isolated baseline parser."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_jsonl_fixture import (
    JsonlFixtureScore,
    JsonlObservation,
    JsonlRecord,
    prepare_jsonl_fixture,
    score_prepared_jsonl_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState, _thaw_json
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import InputFamily, ParserLimits


@dataclass(frozen=True)
class JsonlFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: JsonlFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def observe_jsonl_reply(reply: WorkerReply, source_sha256: str) -> JsonlObservation:
    """Check the shared JSON Lines worker contract before task-specific scoring."""
    detection, output, name, version = reply
    if (
        (detection.family, detection.subtype) != (InputFamily.STRUCTURED, "jsonl")
        or not detection.supported
        or (name, version) != (DeterministicAdapter.name, DeterministicAdapter.version)
        or output.status not in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
    ):
        raise ValidationError("Unexpected JSON Lines worker identity, route, or status")
    records: list[JsonlRecord] = []
    for block in output.blocks:
        if (
            block.source_digest.algorithm != "sha256"
            or block.source_digest.value != source_sha256
            or block.kind != "json_record"
            or block.locator.kind != "jsonl_record"
            or block.text is None
            or "value" not in block.model_fields_set
        ):
            raise ValidationError(
                "JSON Lines reply omitted required source, record, or locator data"
            )
        coordinates = block.locator.coordinates
        index = coordinates.get("record_index")
        start, end = coordinates.get("byte_start"), coordinates.get("byte_end")
        if type(index) is not int or type(start) is not int or type(end) is not int:
            raise ValidationError("JSON Lines reply has invalid line or byte coordinates")
        records.append(JsonlRecord(index, _thaw_json(block.value), block.text, (start, end)))
    status = "complete" if output.status == ProcessingState.COMPLETE else "partial"
    return JsonlObservation(status, tuple(records), output.warnings, output.completeness)


def run_jsonl_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> JsonlFixtureRun:
    """Validate the fixture, isolate parsing, and score the returned records locally."""
    fixture = prepare_jsonl_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    media_type = source["media_type"]
    filename = "fixture.jsonl" if media_type == "application/jsonl" else "fixture.ndjson"
    reply, failure = run_baseline_fixture_worker(
        source_bytes, filename=filename, media_type=media_type, limits=limits
    )
    if failure is not None:
        observation = JsonlObservation("timeout" if failure.category == "timeout" else "failed")
    else:
        assert reply is not None
        try:
            observation = observe_jsonl_reply(reply, fixture.source_sha256)
            score = score_prepared_jsonl_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
            observation = JsonlObservation("failed")
        else:
            return JsonlFixtureRun(fixture.source_sha256, limits, score, reply)
    score = score_prepared_jsonl_fixture(fixture, observation)
    return JsonlFixtureRun(fixture.source_sha256, limits, score, reply, failure)
