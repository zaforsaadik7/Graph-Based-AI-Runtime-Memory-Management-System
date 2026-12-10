"""Score hand-checked JSON Lines engineering fixtures by physical source line."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import (
    ByteSpan,
    JsonFieldOutcome,
    _check_json_value,
    _compare_fields,
    _validate_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.models import CompletenessLedger

JSONL_ENGINEERING_PROTOCOL = "m6-r3.2-jsonl-engineering.v1"
JSONL_MEDIA_TYPES = ("application/jsonl", "application/x-ndjson", "application/ndjson")
RecordKind = Literal["jsonl_value", "jsonl_ambiguous", "jsonl_malformed"]
RecordStatus = Literal["exact", "changed", "missing", "extra"]
Status = Literal["complete", "partial", "failed", "timeout"]
_OTHER_LINE_BREAKS = frozenset("\v\f\x1c\x1d\x1e\x85\u2028\u2029")


@dataclass(frozen=True)
class SourceLine:
    text: str
    byte_span: ByteSpan


@dataclass(frozen=True)
class ExpectedRecord:
    index: int
    kind: RecordKind
    value: Any


@dataclass(frozen=True)
class PreparedJsonlFixture:
    source_sha256: str
    lines: tuple[SourceLine, ...]
    records: tuple[ExpectedRecord, ...]
    expected_status: Literal["complete", "partial"]


@dataclass(frozen=True)
class JsonlRecord:
    index: int
    value: Any
    exact_text: str
    byte_span: ByteSpan


@dataclass(frozen=True)
class JsonlObservation:
    status: Status
    records: tuple[JsonlRecord, ...] | None = None
    warnings: tuple[str, ...] = ()
    completeness: tuple[CompletenessLedger, ...] = ()


@dataclass(frozen=True)
class JsonlRecordOutcome:
    index: int
    status: RecordStatus | None
    returned: bool
    field_outcomes: tuple[JsonFieldOutcome, ...] | None = None
    exact_text_match: bool | None = None
    locator_match: bool | None = None


@dataclass(frozen=True)
class JsonlFixtureScore:
    expected_status: Literal["complete", "partial"]
    observed_status: Status
    route_match: bool
    order_match: bool | None
    records: tuple[JsonlRecordOutcome, ...]
    expected_malformed_lines: tuple[int, ...]
    ambiguous_typed_lines: tuple[int, ...]
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def record_counts(self) -> dict[RecordStatus, int]:
        return dict(Counter(record.status for record in self.records if record.status is not None))

    @property
    def scorable_reference_count(self) -> int:
        return sum(record.status in {"exact", "changed", "missing"} for record in self.records)

    @property
    def typed_denominator(self) -> int:
        return sum(record.status is not None for record in self.records)

    @property
    def typed_score_unavailable_reason(
        self,
    ) -> Literal["failed", "timeout", "no_scorable_records"] | None:
        if self.observed_status in {"failed", "timeout"}:
            return self.observed_status
        return "no_scorable_records" if self.typed_denominator == 0 else None

    @property
    def exact_record_fraction(self) -> float | None:
        if self.typed_score_unavailable_reason is not None:
            return None
        return self.record_counts.get("exact", 0) / self.typed_denominator


def source_lines(source_bytes: bytes) -> tuple[SourceLine, ...]:
    """Map accepted JSON Lines framing to original byte spans."""
    try:
        text = source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("JSON Lines fixtures require BOM-free UTF-8") from error
    if text.startswith("\ufeff"):
        raise ValidationError("JSON Lines fixtures require BOM-free UTF-8")
    if not _OTHER_LINE_BREAKS.isdisjoint(text) or "\r" in text.replace("\r\n", ""):
        raise ValidationError("JSON Lines fixtures allow only LF and CRLF separators")
    lines = []
    start = 0
    for raw in source_bytes.split(b"\n"):
        body = raw.removesuffix(b"\r")
        lines.append(SourceLine(body.decode("utf-8"), (start, start + len(body))))
        start += len(raw) + 1
    if not lines[-1].text:
        lines.pop()
    return tuple(lines)


def _expected_record(unit: dict[str, Any], lines: tuple[SourceLine, ...]) -> ExpectedRecord:
    index = unit["ordinal"]
    if (
        type(index) is not int
        or not 0 <= index < len(lines)
        or unit["unit_type"] != "record"
        or not unit.get("verifiable", True)
        or len(unit["segments"]) != 1
    ):
        raise ValidationError("JSON Lines reference needs one verified segment per record line")
    segment = unit["segments"][0]
    locator = segment.get("locator", {})
    line = lines[index]
    if (
        segment["ordinal"] != 0
        or segment["verification_status"] != "verified"
        or segment.get("exact_text") != line.text
        or not line.text.strip()
        or locator.get("scheme") != "byte_offset"
        or locator.get("unit_id") not in {None, unit["unit_id"]}
        or type(locator.get("start")) is not int
        or type(locator.get("end")) is not int
        or (locator["start"], locator["end"]) != line.byte_span
    ):
        raise ValidationError("JSON Lines reference text or byte range does not match its line")

    kind = segment["segment_type"]
    route = segment["expected_route_status"]
    if kind == "jsonl_value" and route == "returned" and "expected_value" in segment:
        _check_json_value(segment["expected_value"])
        return ExpectedRecord(index, kind, segment["expected_value"])
    if "expected_value" not in segment:
        if kind == "jsonl_ambiguous" and route == "returned":
            return ExpectedRecord(index, kind, None)
        if kind == "jsonl_malformed" and route == "omitted_by_contract":
            return ExpectedRecord(index, kind, None)
    raise ValidationError("JSON Lines record kind, expected value, and route disagree")


def prepare_jsonl_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedJsonlFixture:
    """Validate the engineering reference and byte map before running a worker."""
    if not isinstance(source_bytes, bytes):
        raise ValidationError("JSON Lines fixtures require immutable source bytes")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        subtype="jsonl",
        media_types=JSONL_MEDIA_TYPES,
        protocol=JSONL_ENGINEERING_PROTOCOL,
    )
    lines = source_lines(source_bytes)
    records = tuple(_expected_record(unit, lines) for unit in reference["units"])
    nonblank = tuple(index for index, line in enumerate(lines) if line.text.strip())
    if not nonblank or tuple(record.index for record in records) != nonblank:
        raise ValidationError(
            "Reference must cover every nonblank line exactly once in source order"
        )
    for key in ("unit_id", "segment_id"):
        items = reference["units"]
        if key == "segment_id":
            items = [unit["segments"][0] for unit in items]
        if len({item[key] for item in items}) != len(items):
            raise ValidationError(f"Repeated {key} in JSON Lines reference")
    malformed = any(record.kind == "jsonl_malformed" for record in records)
    expected_support = "partial_by_design" if malformed else "supported"
    if reference["evaluation"]["expected_support_status"] != expected_support:
        raise ValidationError("JSON Lines reference support status disagrees with its records")
    return PreparedJsonlFixture(
        source["sha256"].lower(), lines, records, "partial" if malformed else "complete"
    )


def _index_records(
    fixture: PreparedJsonlFixture, records: tuple[JsonlRecord, ...]
) -> dict[int, JsonlRecord]:
    indexed: dict[int, JsonlRecord] = {}
    for record in records:
        index = record.index
        if type(index) is not int or not 0 <= index < len(fixture.lines) or index in indexed:
            raise ValidationError("JSON Lines reply has a duplicate or invalid physical line index")
        start, end = record.byte_span
        left, right = fixture.lines[index].byte_span
        if type(start) is not int or type(end) is not int or not left <= start < end <= right:
            raise ValidationError("JSON Lines reply byte range falls outside the claimed line")
        _check_json_value(record.value)
        indexed[index] = record
    return indexed


def _score_record(
    expected: ExpectedRecord, line: SourceLine, observed: JsonlRecord | None
) -> JsonlRecordOutcome:
    typed = expected.kind == "jsonl_value"
    if observed is None:
        return JsonlRecordOutcome(expected.index, "missing" if typed else None, False)
    fields = tuple(_compare_fields(expected.value, observed.value)) if typed else None
    status = None
    if fields is not None:
        status = "exact" if all(outcome.status == "match" for outcome in fields) else "changed"
    return JsonlRecordOutcome(
        expected.index,
        status,
        True,
        fields,
        observed.exact_text == line.text,
        observed.byte_span == line.byte_span,
    )


def score_prepared_jsonl_fixture(
    fixture: PreparedJsonlFixture, observation: JsonlObservation
) -> JsonlFixtureScore:
    """Separate typed record scores from source locations, order, and route evidence."""
    if observation.status not in {"complete", "partial", "timeout", "failed"}:
        raise ValidationError("Unknown JSON Lines observation status")
    has_reply = observation.status in {"complete", "partial"}
    if has_reply != (observation.records is not None):
        raise ValidationError("JSON Lines observation has inconsistent status and records")

    observed = _index_records(fixture, observation.records or ())
    if observation.status == "complete" and (
        len(observation.completeness) != 1
        or not observation.completeness[0].is_complete()
        or observation.completeness[0].unit_name != "jsonl_records"
        or observation.completeness[0].completed != len(observed)
        or observation.completeness[0].expected != len(fixture.records)
    ):
        raise ValidationError("Complete JSON Lines reply has inconsistent completeness evidence")
    expected = tuple(record for record in fixture.records if record.kind != "jsonl_malformed")
    malformed = tuple(
        record.index for record in fixture.records if record.kind == "jsonl_malformed"
    )
    extra = observed.keys() - {record.index for record in expected}
    outcomes = [
        _score_record(record, fixture.lines[record.index], observed.get(record.index))
        for record in expected
    ]
    outcomes.extend(JsonlRecordOutcome(index, "extra", True) for index in sorted(extra))
    order = tuple(observed)
    errors = tuple(f"json_record_{index + 1}:JSONDecodeError" for index in malformed)
    expected_ledger = CompletenessLedger(
        unit_name="jsonl_records",
        expected=len(fixture.records),
        attempted=len(fixture.records),
        completed=len(expected),
        skipped=0,
        failed=len(malformed),
        reasons=errors,
        verifiable=True,
    )
    return JsonlFixtureScore(
        fixture.expected_status,
        observation.status,
        route_match=(
            fixture.expected_status == observation.status
            and not extra
            and len(expected) == len(observed)
            and observation.warnings == errors
            and observation.completeness == (expected_ledger,)
        ),
        order_match=order == tuple(sorted(order)) if len(order) > 1 else None,
        records=tuple(outcomes),
        expected_malformed_lines=tuple(index + 1 for index in malformed),
        ambiguous_typed_lines=tuple(
            record.index + 1 for record in expected if record.kind == "jsonl_ambiguous"
        ),
    )
