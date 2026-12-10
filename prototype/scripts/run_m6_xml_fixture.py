"""Run XML engineering fixtures in the isolated Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_xml_fixture import (
    PreparedXmlFixture,
    XmlFixtureScore,
    XmlObservation,
    prepare_xml_fixture,
    score_prepared_xml_fixture,
    xml_inventory,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState, _thaw_json
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import CompletenessLedger, InputFamily, ParserLimits

XML_CAP_WARNING = "adapter_output_byte_limit_reached"


@dataclass(frozen=True)
class XmlFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: XmlFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _observe_reply(reply: WorkerReply, fixture: PreparedXmlFixture) -> XmlObservation:
    detection, output, name, version = reply
    if (
        (detection.family, detection.subtype) != (InputFamily.STRUCTURED, "xml")
        or not detection.supported
        or (name, version) != (DeterministicAdapter.name, DeterministicAdapter.version)
        or output.status not in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
    ):
        raise ValidationError("Unexpected baseline XML identity, route, or status")
    if output.status == ProcessingState.PARTIAL:
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=1,
            completed=0,
            skipped=1,
            failed=0,
            reasons=(XML_CAP_WARNING,),
            verifiable=False,
        )
        if (
            output.blocks
            or output.warnings != (XML_CAP_WARNING,)
            or output.completeness != (ledger,)
        ):
            raise ValidationError("Partial XML reply lacks consistent output-cap evidence")
        return XmlObservation("partial")
    ledger = CompletenessLedger(
        unit_name="xml_document",
        expected=1,
        attempted=1,
        completed=1,
        skipped=0,
        failed=0,
        verifiable=True,
    )
    if len(output.blocks) != 1 or output.warnings or output.completeness != (ledger,):
        raise ValidationError("Complete XML reply contradicts its document evidence")
    (block,) = output.blocks
    coordinates = block.locator.coordinates
    start, end = coordinates.get("byte_start"), coordinates.get("byte_end")
    if (
        block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
        or block.kind != "xml_document"
        or block.locator.kind != "whole_source"
        or set(coordinates) != {"byte_start", "byte_end"}
        or type(start) is not int
        or type(end) is not int
        or (start, end) != fixture.byte_span
        or block.text is None
        or "value" not in block.model_fields_set
    ):
        raise ValidationError("XML reply has invalid source, document or whole-source evidence")
    return XmlObservation(
        "complete", xml_inventory(_thaw_json(block.value)), block.text, (start, end)
    )


def run_xml_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> XmlFixtureRun:
    fixture = prepare_xml_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes, filename="fixture.xml", media_type=source["media_type"], limits=limits
    )
    if failure is not None:
        observation = XmlObservation("timeout" if failure.category == "timeout" else "failed")
    else:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture)
            score = score_prepared_xml_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
            observation = XmlObservation("failed")
        else:
            return XmlFixtureRun(fixture.source_sha256, limits, score, reply)
    score = score_prepared_xml_fixture(fixture, observation)
    return XmlFixtureRun(fixture.source_sha256, limits, score, reply, failure)
