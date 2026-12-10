"""Score source-authored turns in hand-checked static JSON Lines logs."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import _validate_fixture
from score_m6_jsonl_fixture import JsonlObservation, JsonlRecord, SourceLine, source_lines
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.models import CompletenessLedger

CONVERSATION_PROTOCOL = "m6-r3.2-conversation-turns-engineering.v1"
CONVERSATION_MEDIA_TYPE = "application/jsonl"
_CAP = "adapter_output_byte_limit_reached"
_METADATA = ("source_id", "speaker", "recorded_at")
_FIELDS = {"text", *_METADATA}
TurnStatus = Literal["exact", "changed", "missing", "extra"]
FieldStatus = Literal["exact", "changed", "missing", "unexpected"]
RunStatus = Literal["complete", "capped", "other_route", "invalid_reply", "timeout", "failed"]
FailureStatus = Literal["invalid_reply", "timeout", "failed"]


@dataclass(frozen=True)
class ExpectedTurn:
    line: SourceLine
    text: str
    source_id: str | None = None
    speaker: str | None = None
    recorded_at: str | None = None


@dataclass(frozen=True)
class PreparedConversationFixture:
    source_sha256: str
    turns: tuple[ExpectedTurn, ...]
    match_by_id: bool


@dataclass(frozen=True)
class TurnOutcome:
    source_id: str | None
    expected_line: int | None
    observed_line: int | None
    status: TurnStatus
    speaker: FieldStatus | None = None
    recorded_at: FieldStatus | None = None
    location_match: bool | None = None
    raw_line_match: bool | None = None
    unexpected_id: bool = False


@dataclass(frozen=True)
class ConversationFixtureScore:
    observed_status: RunStatus
    route_match: bool = False
    identity_coverage_match: bool | None = None
    emission_order_match: bool | None = None
    turns: tuple[TurnOutcome, ...] | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def turn_counts(self) -> dict[TurnStatus, int] | None:
        if self.turns is None:
            return None
        return dict(Counter(turn.status for turn in self.turns))

    @property
    def exact_turn_fraction(self) -> float | None:
        if not self.turns:
            return None
        return sum(turn.status == "exact" for turn in self.turns) / len(self.turns)


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValidationError("Duplicate JSON key in conversation source")
    return obj


def _read_source_turn(line: SourceLine) -> dict[str, str]:
    try:
        value = json.loads(line.text, object_pairs_hook=_unique_keys)
    except (ValueError, RecursionError) as error:
        raise ValidationError(
            "Each conversation line must contain one valid JSON object"
        ) from error
    if (
        not isinstance(value, dict)
        or value.keys() - _FIELDS
        or "text" not in value
        or not all(isinstance(item, str) for item in value.values())
        or ("source_id" in value and not value["source_id"].strip())
    ):
        raise ValidationError("Conversation line needs text and only supported string metadata")
    try:
        for item in value.values():
            item.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ValidationError("Conversation fields must decode to valid UTF-8 text") from error
    return value


def _reference_turn(index: int, line: SourceLine, unit: dict[str, Any]) -> ExpectedTurn:
    value = _read_source_turn(line)
    locator = unit.get("locator", {})
    start, end = locator.get("start"), locator.get("end")
    if (
        unit["unit_type"] != "turn"
        or unit["ordinal"] != index
        or not unit.get("verifiable", True)
        or locator.get("scheme") != "byte_offset"
        or locator.get("unit_id") not in {None, unit["unit_id"]}
        or type(start) is not int
        or type(end) is not int
        or (start, end) != line.byte_span
        or len(unit["segments"]) != 1
    ):
        raise ValidationError("Expected one verified turn at the original record byte span")
    (segment,) = unit["segments"]
    segment_locator = segment.get("locator", {})
    metadata = {key: value[key] for key in _METADATA if key in value}
    if (
        segment["ordinal"] != 0
        or segment["segment_type"] != "turn_text"
        or segment["verification_status"] != "verified"
        or segment["expected_route_status"] != "returned"
        or segment.get("exact_text") != value["text"]
        or segment.get("structure", {}) != metadata
        or (
            segment_locator
            and (
                segment_locator.get("scheme") != "code_line"
                or segment_locator.get("unit_id") not in {None, unit["unit_id"]}
                or segment_locator.get("line_start") != index + 1
                or segment_locator.get("line_end") != index + 1
            )
        )
    ):
        raise ValidationError("Turn reference text, location, or metadata disagrees with source")
    return ExpectedTurn(line, value["text"], **metadata)


def prepare_conversation_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedConversationFixture:
    if not isinstance(source_bytes, bytes):
        raise ValidationError("Conversation fixtures require immutable source bytes")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        input_family="conversation",
        subtype="conversation_turns",
        media_types=(CONVERSATION_MEDIA_TYPE,),
        protocol=CONVERSATION_PROTOCOL,
    )
    lines = source_lines(source_bytes)
    units = reference["units"]
    if (
        reference["evaluation"]["expected_support_status"] != "supported"
        or reference.get("ambiguities")
        or not lines
        or len(lines) != len(units)
        or len({unit["unit_id"] for unit in units}) != len(units)
    ):
        raise ValidationError("A supported conversation needs one unambiguous reference per line")
    turns = tuple(_reference_turn(index, line, units[index]) for index, line in enumerate(lines))
    if len({unit["segments"][0]["segment_id"] for unit in units}) != len(units):
        raise ValidationError("Conversation references need distinct segment IDs")
    ids = {turn.source_id for turn in turns if turn.source_id is not None}
    if ids and len(ids) != len(turns):
        raise ValidationError("Conversation fixtures need unique IDs on every line or no IDs")
    return PreparedConversationFixture(source["sha256"].lower(), turns, bool(ids))


def _check_ledger(
    fixture: PreparedConversationFixture,
    observation: JsonlObservation,
    records: tuple[JsonlRecord, ...],
) -> Literal["complete", "capped"]:
    count = len(records)
    if observation.status == "complete":
        expected = len(fixture.turns)
        ledger = CompletenessLedger(
            unit_name="jsonl_records",
            expected=expected,
            attempted=expected,
            completed=expected,
            skipped=0,
            failed=0,
            verifiable=True,
        )
        if count == expected and observation.completeness == (ledger,) and not observation.warnings:
            return "complete"
    elif observation.status == "partial" and count < len(fixture.turns):
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(_CAP,),
            verifiable=False,
        )
        if observation.completeness == (ledger,) and observation.warnings == (_CAP,):
            for index, record in enumerate(records):
                turn = fixture.turns[index]
                if (
                    record.index != index
                    or record.byte_span != turn.line.byte_span
                    or record.exact_text != turn.line.text
                    or _metadata_status(turn.source_id, record.value, "source_id")
                    not in {None, "exact"}
                ):
                    raise ValidationError(
                        "Capped conversation must retain the original turn prefix"
                    )
            return "capped"
    raise ValidationError("Conversation reply has inconsistent completion or cap evidence")


def _index_observation(
    fixture: PreparedConversationFixture, records: tuple[JsonlRecord, ...]
) -> dict[str | int, JsonlRecord]:
    indexed: dict[str | int, JsonlRecord] = {}
    seen_lines: set[int] = set()
    for record in records:
        index = record.index
        if type(index) is not int or not 0 <= index < len(fixture.turns) or index in seen_lines:
            raise ValidationError("Conversation reply has a duplicate or invalid line")
        seen_lines.add(index)
        line = fixture.turns[index].line
        left, right = line.byte_span
        start, end = record.byte_span
        if (
            type(start) is not int
            or type(end) is not int
            or not left <= start < end <= right
            or not isinstance(record.value, dict)
        ):
            raise ValidationError("Conversation reply has an invalid record or source range")
        if record.byte_span != line.byte_span:
            try:
                line.text.encode("utf-8")[start - left : end - left].decode("utf-8")
            except UnicodeDecodeError as error:
                raise ValidationError(
                    "Conversation reply range splits a UTF-8 character"
                ) from error
        if fixture.match_by_id:
            source_id = record.value.get("source_id")
            if not isinstance(source_id, str) or not source_id.strip() or source_id in indexed:
                raise ValidationError(
                    "Conversation reply needs a unique nonempty ID on every record"
                )
            indexed[source_id] = record
        else:
            indexed[index] = record
    return indexed


def _metadata_status(
    expected: str | None, observed: dict[str, Any], key: str
) -> FieldStatus | None:
    if expected is None:
        return "unexpected" if key in observed else None
    if key not in observed:
        return "missing"
    return "exact" if observed[key] == expected else "changed"


def _match_turn(turn: ExpectedTurn, index: int, record: JsonlRecord | None) -> TurnOutcome:
    if record is None:
        return TurnOutcome(
            turn.source_id,
            index + 1,
            None,
            "missing",
            _metadata_status(turn.speaker, {}, "speaker"),
            _metadata_status(turn.recorded_at, {}, "recorded_at"),
        )
    return TurnOutcome(
        turn.source_id,
        index + 1,
        record.index + 1,
        "exact" if record.value.get("text") == turn.text else "changed",
        _metadata_status(turn.speaker, record.value, "speaker"),
        _metadata_status(turn.recorded_at, record.value, "recorded_at"),
        index == record.index and turn.line.byte_span == record.byte_span,
        turn.line.text == record.exact_text,
        unexpected_id=turn.source_id is None and "source_id" in record.value,
    )


def score_conversation_reply(
    fixture: PreparedConversationFixture, observation: JsonlObservation
) -> ConversationFixtureScore:
    if observation.records is None:
        raise ValidationError(
            "Scoring a conversation reply requires returned records or an evidenced cap"
        )
    indexed = _index_observation(fixture, observation.records)
    status = _check_ledger(fixture, observation, observation.records)
    keys = (
        tuple(turn.source_id for turn in fixture.turns)
        if fixture.match_by_id
        else tuple(range(len(fixture.turns)))
    )
    expected_order = {key: index for index, key in enumerate(keys)}
    emitted_order = [expected_order[key] for key in indexed if key in expected_order]
    outcomes = [
        _match_turn(turn, index, indexed.get(key))
        for index, (key, turn) in enumerate(zip(keys, fixture.turns, strict=True))
    ]
    outcomes.extend(
        TurnOutcome(key if isinstance(key, str) else None, None, record.index + 1, "extra")
        for key, record in indexed.items()
        if key not in expected_order
    )
    return ConversationFixtureScore(
        observed_status=status,
        route_match=status == "complete",
        identity_coverage_match=(
            indexed.keys() == expected_order.keys()
            and not any(turn.unexpected_id for turn in outcomes)
        ),
        emission_order_match=emitted_order == sorted(emitted_order)
        if len(emitted_order) > 1
        else None,
        turns=tuple(outcomes),
    )
