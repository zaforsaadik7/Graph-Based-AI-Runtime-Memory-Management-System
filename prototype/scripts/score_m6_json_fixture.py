"""Score hand-checked R3.2 JSON engineering fixtures without running a parser."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, get_args

from validate_m6_reference_dataset import (
    ValidationError,
    validate_annotation_record,
    validate_source_bytes,
)

REFERENCE_SCHEMA = (
    Path(__file__).resolve().parents[2]
    / "data/m6_parser_references/schemas/parser-reference.schema.json"
)
ENGINEERING_PROTOCOL = "m6-r3.2-json-engineering.v1"
ENGINEERING_AUTHOR = "hand-checked-fixture"
MALFORMED_ROUTE = "m6-r3.2-json-malformed-fixture.v1"
ObservationStatus = Literal["complete", "partial", "failed", "unsupported", "malformed", "timeout"]
FieldStatus = Literal["match", "type_mismatch", "value_mismatch", "missing", "extra"]
ByteSpan = tuple[int, int]


@dataclass(frozen=True)
class JsonDocumentObservation:
    value: Any
    exact_text: str | None
    byte_span: ByteSpan | None


@dataclass(frozen=True)
class JsonObservation:
    status: ObservationStatus
    document: JsonDocumentObservation | None = None


@dataclass(frozen=True)
class PreparedJsonFixture:
    source_sha256: str
    expected_status: ObservationStatus
    expected_document: JsonDocumentObservation | None


@dataclass(frozen=True)
class JsonFieldOutcome:
    pointer: str
    status: FieldStatus


@dataclass(frozen=True)
class JsonFixtureScore:
    expected_status: ObservationStatus
    observed_status: ObservationStatus
    route_match: bool
    field_outcomes: tuple[JsonFieldOutcome, ...] | None
    exact_text_match: bool | None
    document_locator_match: bool | None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def field_counts(self) -> dict[FieldStatus, int] | None:
        if self.field_outcomes is None:
            return None
        return dict(Counter(outcome.status for outcome in self.field_outcomes))


def _pointer_child(parent: str, key: str | int) -> str:
    return parent + "/" + str(key).replace("~", "~0").replace("/", "~1")


def _compare_fields(expected: Any, observed: Any, pointer: str = "") -> Iterator[JsonFieldOutcome]:
    if type(expected) is not type(observed):
        yield JsonFieldOutcome(pointer, "type_mismatch")
        return
    if isinstance(expected, (dict, list)) and (expected or observed):
        left = expected if isinstance(expected, dict) else dict(enumerate(expected))
        right = observed if isinstance(observed, dict) else dict(enumerate(observed))
        for key in sorted(left.keys() | right.keys()):
            child = _pointer_child(pointer, key)
            if key not in right:
                yield JsonFieldOutcome(child, "missing")
            elif key not in left:
                yield JsonFieldOutcome(child, "extra")
            else:
                yield from _compare_fields(left[key], right[key], child)
    else:
        yield JsonFieldOutcome(pointer, "match" if expected == observed else "value_mismatch")


def _check_json_value(value: Any) -> None:
    if value is None or type(value) in {bool, int, str}:
        return
    if type(value) is float and math.isfinite(value):
        return
    if type(value) is list:
        for item in value:
            _check_json_value(item)
        return
    if type(value) is dict and all(type(key) is str for key in value):
        for item in value.values():
            _check_json_value(item)
        return
    raise ValidationError("Expected a finite JSON value in the scorer input")


def _validate_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    input_family: str = "structured",
    subtype: str = "json",
    media_types: tuple[str, ...] = ("application/json",),
    protocol: str = ENGINEERING_PROTOCOL,
) -> None:
    source_id = source.get("source_id")
    if (
        source.get("split") != "calibration"
        or source.get("inclusion_status") != "included"
        or source.get("rights_status") != "approved"
        or source.get("provenance") != "synthetic"
        or source.get("input_family") != input_family
        or source.get("subtype") != subtype
        or source.get("media_type") not in media_types
        or not isinstance(source_id, str)
        or not source_id
    ):
        raise ValidationError(
            "Only included synthetic engineering fixtures of this profile are eligible"
        )
    validate_annotation_record(reference, REFERENCE_SCHEMA, {source_id: source}, "fixture")
    annotation = reference["annotation"]
    if (
        annotation["status"] != "frozen"
        or annotation["kind"] != "independent"
        or annotation["protocol_version"] != protocol
        or annotation["reviewer_id"] != ENGINEERING_AUTHOR
    ):
        raise ValidationError("Only frozen hand-checked engineering references are eligible")
    validate_source_bytes(source, source_bytes)


def _expected_document(source_bytes: bytes, units: list[dict[str, Any]]) -> JsonDocumentObservation:
    if len(units) != 1 or len(units[0]["segments"]) != 1:
        raise ValidationError("A supported fixture needs one JSON document reference segment")
    unit = units[0]
    segment = unit["segments"][0]
    locator = segment.get("locator", {})
    exact_text = segment.get("exact_text")
    end = len(source_bytes.rstrip(b"\r\n"))
    try:
        source_text = source_bytes[:end].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("Engineering fixture documents must use UTF-8") from error
    if (
        not unit.get("verifiable", True)
        or segment["segment_type"] != "json_value"
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != "returned"
        or "expected_value" not in segment
        or not isinstance(exact_text, str)
        or exact_text != source_text
        or source_bytes.startswith(b"\xef\xbb\xbf")
        or locator.get("scheme") != "byte_offset"
        or locator.get("unit_id") not in {None, unit["unit_id"]}
        or type(locator.get("start")) is not int
        or type(locator.get("end")) is not int
        or (locator["start"], locator["end"]) != (0, end)
    ):
        raise ValidationError(
            "Fixture needs verified text, typed value, and the JSON document span"
        )
    _check_json_value(segment["expected_value"])
    return JsonDocumentObservation(segment["expected_value"], exact_text, (0, end))


def _expected_status(evaluation: dict[str, Any]) -> ObservationStatus:
    support = evaluation["expected_support_status"]
    if support == "supported":
        return "complete"
    if support == "unsupported":
        return (
            "malformed" if evaluation.get("route_contract_id") == MALFORMED_ROUTE else "unsupported"
        )
    raise ValidationError("Fixture needs an explicit supported or unsupported route expectation")


def prepare_json_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedJsonFixture:
    """Check eligibility, source identity, and the reference before parser execution."""
    if not isinstance(source_bytes, bytes):
        raise ValidationError("JSON fixtures require immutable source bytes")
    _validate_fixture(source_bytes, source, reference)
    expected_status = _expected_status(reference["evaluation"])
    if expected_status == "complete":
        expected_document = _expected_document(source_bytes, reference["units"])
    elif reference["units"]:
        raise ValidationError("A rejection fixture must not declare JSON content to score")
    else:
        expected_document = None
    return PreparedJsonFixture(source["sha256"].lower(), expected_status, expected_document)


def score_prepared_json_fixture(
    fixture: PreparedJsonFixture, observation: JsonObservation
) -> JsonFixtureScore:
    """Score an observation against a prepared engineering reference."""
    if observation.status not in get_args(ObservationStatus):
        raise ValidationError("Unrecognized JSON fixture observation status")
    expected_status = fixture.expected_status
    document = observation.document
    expected = fixture.expected_document
    if expected is None:
        return JsonFixtureScore(
            expected_status,
            observation.status,
            observation.status == expected_status and document is None,
            None,
            None,
            None,
        )

    if document is None or observation.status not in {"complete", "partial"}:
        return JsonFixtureScore(expected_status, observation.status, False, None, None, None)
    _check_json_value(document.value)
    span = document.byte_span
    locator_match = (
        span is not None
        and all(type(offset) is int for offset in span)
        and span == expected.byte_span
    )
    return JsonFixtureScore(
        expected_status=expected_status,
        observed_status=observation.status,
        route_match=observation.status == expected_status,
        field_outcomes=tuple(_compare_fields(expected.value, document.value)),
        exact_text_match=document.exact_text == expected.exact_text,
        document_locator_match=locator_match,
    )


def score_json_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    observation: JsonObservation,
) -> JsonFixtureScore:
    """Use predeclared expectations for a single engineering fixture and its observation."""
    return score_prepared_json_fixture(
        prepare_json_fixture(source_bytes, source, reference), observation
    )
