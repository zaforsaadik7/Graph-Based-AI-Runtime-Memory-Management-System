"""Run YAML engineering fixtures through the isolated Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_yaml_fixture import (
    YamlDocument,
    YamlFixtureScore,
    YamlObservation,
    prepare_yaml_fixture,
    score_prepared_yaml_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState, _thaw_json
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import InputFamily, ParserLimits


@dataclass(frozen=True)
class YamlFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: YamlFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _observe_reply(reply: WorkerReply, source_sha256: str) -> YamlObservation:
    detection, output, name, version = reply
    if (
        (detection.family, detection.subtype) != (InputFamily.STRUCTURED, "yaml")
        or not detection.supported
        or (name, version) != (DeterministicAdapter.name, DeterministicAdapter.version)
        or output.status not in {ProcessingState.COMPLETE, ProcessingState.PARTIAL}
    ):
        raise ValidationError("Unexpected baseline YAML identity, route, or status")
    documents = []
    for block in output.blocks:
        coordinates = block.locator.coordinates
        index = coordinates.get("document_index")
        if (
            block.source_digest.algorithm != "sha256"
            or block.source_digest.value != source_sha256
            or block.kind != "yaml_document"
            or block.locator.kind != "yaml_document"
            or set(coordinates) != {"document_index"}
            or type(index) is not int
            or block.text != ""
            or "value" not in block.model_fields_set
        ):
            raise ValidationError("YAML reply has invalid source, document, or ordinal evidence")
        documents.append(YamlDocument(index, _thaw_json(block.value)))
    status = "complete" if output.status == ProcessingState.COMPLETE else "partial"
    return YamlObservation(status, tuple(documents), output.warnings, output.completeness)


def run_yaml_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    extension: Literal["yaml", "yml"] = "yaml",
    limits: ParserLimits | None = None,
) -> YamlFixtureRun:
    fixture = prepare_yaml_fixture(source_bytes, source, reference)
    if extension not in {"yaml", "yml"}:
        raise ValidationError("YAML fixtures use a neutral .yaml or .yml filename")
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename=f"fixture.{extension}",
        media_type=source["media_type"],
        limits=limits,
    )
    if failure is not None:
        observation = YamlObservation("timeout" if failure.category == "timeout" else "failed")
    else:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture.source_sha256)
            score = score_prepared_yaml_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
            observation = YamlObservation("failed")
        else:
            return YamlFixtureRun(fixture.source_sha256, limits, score, reply)
    return YamlFixtureRun(
        fixture.source_sha256,
        limits,
        score_prepared_yaml_fixture(fixture, observation),
        reply,
        failure,
    )
