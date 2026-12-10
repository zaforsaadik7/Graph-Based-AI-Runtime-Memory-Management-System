"""Run pasted text and plain TXT engineering fixtures in the Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_text_fixture import (
    TEXT_MEDIA_TYPE,
    PreparedTextFixture,
    TextFixtureScore,
    TextObservation,
    prepare_text_fixture,
    score_prepared_text_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import CompletenessLedger, InputFamily, ParserLimits

_CAP = "adapter_output_byte_limit_reached"
_COMPLETE_LEDGER = CompletenessLedger(
    unit_name="source_bytes",
    expected=1,
    attempted=1,
    completed=1,
    skipped=0,
    failed=0,
    verifiable=True,
)
# The pinned worker counts attempted output blocks when the adapter aborts on size.
_CAP_LEDGER = CompletenessLedger(
    unit_name="adapter_output_blocks",
    expected=None,
    attempted=1,
    completed=0,
    skipped=1,
    failed=0,
    reasons=(_CAP,),
    verifiable=False,
)


@dataclass(frozen=True)
class TextFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: TextFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _observe_reply(reply: WorkerReply, fixture: PreparedTextFixture) -> TextObservation:
    detection, output, name, version = reply
    route = (detection.family, detection.subtype)
    if route in {(InputFamily.UNKNOWN, "empty"), (InputFamily.UNKNOWN, "empty_text")}:
        evidence = "empty_source" if detection.subtype == "empty" else "empty_content"
        if (
            detection.supported
            or (name, version) != ("unsupported-content-router", "0.1.0")
            or output.status != ProcessingState.UNSUPPORTED
            or output.blocks
            or output.completeness
            or evidence not in detection.evidence
            or output.warnings != detection.warnings
            or detection.subtype != fixture.expected
        ):
            raise ValidationError("Empty-text reply contradicts source or empty-route evidence")
        return TextObservation(detection.subtype)
    if fixture.expected != "complete" or route != (InputFamily.CONVERSATION, fixture.route_subtype):
        return TextObservation("other_route")
    if not detection.supported or (name, version) != (
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    ):
        raise ValidationError("Unexpected identity for the baseline plain-text adapter")
    if output.status == ProcessingState.PARTIAL:
        if output.blocks or output.warnings != (_CAP,) or output.completeness != (_CAP_LEDGER,):
            raise ValidationError("Plain-text cap must report that its only block did not fit")
        return TextObservation("capped")
    if (
        output.status != ProcessingState.COMPLETE
        or len(output.blocks) != 1
        or output.warnings
        or output.completeness != (_COMPLETE_LEDGER,)
    ):
        raise ValidationError("Plain-text completion needs one block and a complete source ledger")
    (block,) = output.blocks
    if block.kind != "text" or block.text is None or block.value is not None:
        raise ValidationError("Plain-text completion needs a text-only block")
    if (
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
    ):
        raise ValidationError("Plain-text block digest disagrees with the original source")
    coords = block.locator.coordinates
    start, end = coords.get("byte_start"), coords.get("byte_end")
    if (
        block.locator.kind != "whole_source"
        or coords.keys() != {"byte_start", "byte_end"}
        or type(start) is not int
        or type(end) is not int
        or (start, end) != (0, len(fixture.source))
    ):
        raise ValidationError("Plain-text block locator does not cover the whole original source")
    return TextObservation("complete", block.text)


def run_text_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> TextFixtureRun:
    fixture = prepare_text_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename=fixture.filename,
        media_type=TEXT_MEDIA_TYPE,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture)
            score = score_prepared_text_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return TextFixtureRun(fixture.source_sha256, limits, score, reply)
    if failure.category == "timeout":
        observation = TextObservation("timeout")
    elif failure.category == "invalid_reply":
        observation = TextObservation("invalid_reply")
    else:
        observation = TextObservation("failed")
    return TextFixtureRun(
        fixture.source_sha256,
        limits,
        score_prepared_text_fixture(fixture, observation),
        reply,
        failure,
    )
