"""Score one original source block for pasted text and plain TXT fixtures."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import ByteSpan, _validate_fixture
from validate_m6_reference_dataset import ValidationError

TEXT_ENGINEERING_PROTOCOL = "m6-r3.2-plain-text-engineering.v1"
TEXT_EMPTY_DIAGNOSTIC = "m6-r3.2-plain-text-empty.v1"
TEXT_MEDIA_TYPE = "text/plain"
TEXT_PROFILES = {
    "pasted_text": ("conversation", "plain_text", None),
    "plain_document": ("document", "txt", "fixture.txt"),
}
TextTask = Literal["pasted_text", "plain_document"]
Status = Literal[
    "complete", "capped", "empty", "empty_text", "other_route", "invalid_reply", "failed", "timeout"
]
UnitStatus = Literal["exact", "changed", "missing"]


@dataclass(frozen=True)
class Passage:
    identifier: str
    span: ByteSpan


@dataclass(frozen=True)
class PreparedTextFixture:
    source: bytes
    source_sha256: str
    task: TextTask
    route_subtype: str
    filename: str | None
    expected: Literal["complete", "empty", "empty_text"]
    passages: tuple[Passage, ...]


@dataclass(frozen=True)
class TextObservation:
    status: Status
    text: str | None = None


@dataclass(frozen=True)
class PassageOffsetCheck:
    passage: Passage
    status: Literal["exact", "unmatched"]


@dataclass(frozen=True)
class TextFixtureScore:
    task: TextTask
    expected_status: Literal["complete", "empty", "empty_text"]
    observed_status: Status
    route_match: bool
    whole_source: UnitStatus | None
    locator_match: bool | None
    same_offset_checks: tuple[PassageOffsetCheck, ...] | None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def exact_unit_fraction(self) -> float | None:
        return None if self.whole_source is None else float(self.whole_source == "exact")


def _span(segment: dict[str, Any], source: bytes, unit_id: str) -> ByteSpan:
    locator = segment.get("locator", {})
    start, end = locator.get("start"), locator.get("end")
    if (
        locator.get("scheme") != "byte_offset"
        or locator.get("unit_id") not in {None, unit_id}
        or locator.keys() - {"scheme", "start", "end", "unit_id"}
        or type(start) is not int
        or type(end) is not int
        or not 0 <= start < end <= len(source)
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != "returned"
    ):
        raise ValidationError("Plain-text reference needs verified original byte positions")
    try:
        excerpt = source[start:end].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("Text reference splits a UTF-8 character") from error
    if segment.get("exact_text") != excerpt:
        raise ValidationError(
            "Plain-text reference disagrees with the bytes at its declared location"
        )
    return start, end


def prepare_text_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedTextFixture:
    if not isinstance(source_bytes, bytes):
        raise ValidationError("Plain-text fixtures require immutable source bytes")
    task = source.get("subtype")
    if not isinstance(task, str) or task not in TEXT_PROFILES:
        raise ValidationError("Plain-text fixtures must select exactly one source task")
    family, subtype, filename = TEXT_PROFILES[task]
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family=family,
        subtype=task,
        media_types=(TEXT_MEDIA_TYPE,),
        protocol=TEXT_ENGINEERING_PROTOCOL,
    )
    try:
        decoded = source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("Plain-text fixtures require BOM-free UTF-8") from error
    if decoded.startswith("\ufeff") or "\x00" in decoded:
        raise ValidationError("Plain-text fixtures require BOM-free UTF-8 without null bytes")
    evaluation = reference["evaluation"]
    units = reference["units"]
    identity = (source_bytes, source["sha256"].lower(), task, subtype, filename)
    support = evaluation["expected_support_status"]
    contract = evaluation.get("route_contract_id")
    if support == "unsupported":
        if units or contract != TEXT_EMPTY_DIAGNOSTIC:
            raise ValidationError("Empty-text diagnostics cannot carry scorable text")
        if not source_bytes:
            return PreparedTextFixture(*identity, "empty", ())
        if filename is None and not decoded.strip():
            return PreparedTextFixture(*identity, "empty_text", ())
        raise ValidationError("Empty-text diagnostic has incompatible source bytes or profile")
    if (
        support != "supported"
        or contract == TEXT_EMPTY_DIAGNOSTIC
        or len(units) != 1
        or not source_bytes
        or (filename is None and not decoded.strip())
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("Expected one eligible nonempty plain-text source")
    (unit,) = units
    if unit["unit_type"] != "source" or unit["ordinal"] != 0 or not unit.get("verifiable", True):
        raise ValidationError("Plain-text fixtures need one verified source unit")
    segments = unit["segments"]
    if (
        not segments
        or segments[0]["segment_type"] != "whole_text"
        or [segment["ordinal"] for segment in segments] != list(range(len(segments)))
        or len({segment["segment_id"] for segment in segments}) != len(segments)
        or any(segment["segment_type"] != "text_passage" for segment in segments[1:])
    ):
        raise ValidationError("Expected one whole-text segment followed by optional passages")
    if _span(segments[0], source_bytes, unit["unit_id"]) != (0, len(source_bytes)):
        raise ValidationError("The primary plain-text reference must cover the whole source")
    passages = tuple(
        Passage(segment["segment_id"], _span(segment, source_bytes, unit["unit_id"]))
        for segment in segments[1:]
    )
    if any(
        left.span[1] > right.span[0] for left, right in zip(passages, passages[1:], strict=False)
    ):
        raise ValidationError("Plain-text passages must be disjoint and in source order")
    return PreparedTextFixture(*identity, "complete", passages)


def score_prepared_text_fixture(
    fixture: PreparedTextFixture, observation: TextObservation
) -> TextFixtureScore:
    status = observation.status
    route_match = status == fixture.expected
    if status == "complete" and observation.text is None:
        raise ValidationError("Complete plain-text observation needs the source block")
    if status != "complete" and observation.text is not None:
        raise ValidationError("Non-complete plain-text observation cannot supply a complete block")
    if fixture.expected == "complete" and status == "capped":
        return TextFixtureScore(
            fixture.task, fixture.expected, status, False, "missing", None, None
        )
    if fixture.expected != "complete" or status != "complete":
        return TextFixtureScore(
            fixture.task, fixture.expected, status, route_match, None, None, None
        )
    assert observation.text is not None
    try:
        observed = observation.text.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValidationError("Worker text cannot be represented as original UTF-8") from error
    same_offset_checks = None
    if len(observed) == len(fixture.source):
        same_offset_checks = tuple(
            PassageOffsetCheck(
                passage,
                "exact"
                if observed[slice(*passage.span)] == fixture.source[slice(*passage.span)]
                else "unmatched",
            )
            for passage in fixture.passages
        )
    return TextFixtureScore(
        fixture.task,
        fixture.expected,
        status,
        route_match,
        "exact" if observed == fixture.source else "changed",
        True,
        same_offset_checks,
    )
