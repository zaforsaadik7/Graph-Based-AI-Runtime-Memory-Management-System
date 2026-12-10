"""Score saved API and tool envelopes with independently checked JSON references."""

from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import (
    JsonDocumentObservation,
    _expected_document,
    _pointer_child,
    _validate_fixture,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.detection import detect_input
from memory_service.core.parsing.models import InputFamily

API_TOOL_PROTOCOL = "m6-r3.2-api-tool-envelope-engineering.v1"
API_TOOL_MALFORMED = "m6-r3.2-api-tool-malformed.v1"
API_TOOL_SUBTYPE = "static_api_tool"
API_TOOL_FILENAME = "fixture.json"
API_TOOL_MEDIA_TYPE = "application/json"
_MAX_BYTES = 64 * 1024
_MAX_DEPTH = 32
Status = Literal[
    "complete",
    "output_cap",
    "malformed",
    "other_route",
    "invalid_reply",
    "wire_failure",
    "failed",
    "capacity",
    "timeout",
]
FieldStatus = Literal["exact", "changed", "missing", "extra"]
CapturedOutcome = Literal[
    "http_complete",
    "http_partial_page",
    "http_error",
    "tool_success",
    "tool_error",
    "inconsistent",
    "unrecognized",
]
_IDENTITY_PATHS = (
    "/request/id",
    "/tool/invocation_id",
    "/source/source_id",
    "/source/request_id",
)


@dataclass(frozen=True)
class FieldValue:
    value: Any
    containers: tuple[type, ...]


@dataclass(frozen=True)
class FieldOutcome:
    pointer: str
    status: FieldStatus


@dataclass(frozen=True)
class PreparedApiToolFixture:
    source_sha256: str
    expected_status: Literal["complete", "malformed"]
    document: JsonDocumentObservation | None = None
    fields: dict[str, FieldValue] = field(default_factory=dict)
    captured_outcome: CapturedOutcome | None = None


@dataclass(frozen=True)
class ApiToolObservation:
    status: Status
    document: JsonDocumentObservation | None = None


@dataclass(frozen=True)
class ApiToolScore:
    expected_status: Literal["complete", "malformed"]
    observed_status: Status
    reference_fields: int
    expected_captured_outcome: CapturedOutcome | None
    observed_captured_outcome: CapturedOutcome | None = None
    field_outcomes: tuple[FieldOutcome, ...] | None = None
    identity_outcomes: tuple[FieldOutcome, ...] | None = None
    document_locator_match: bool | None = None
    exact_text_match: bool | None = None
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def field_counts(self) -> dict[FieldStatus, int] | None:
        if self.field_outcomes is None:
            return None
        return dict(Counter(outcome.status for outcome in self.field_outcomes))

    @property
    def exact_unit_fraction(self) -> float | None:
        if not self.field_outcomes:
            return None
        return sum(outcome.status == "exact" for outcome in self.field_outcomes) / len(
            self.field_outcomes
        )


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError("Saved JSON fixtures require unique decoded keys at every depth")
        result[key] = value
    return result


def _reject_constant(_constant: str) -> Any:
    raise ValidationError("Saved JSON fixtures require finite JSON numbers")


def _field_inventory(value: Any) -> dict[str, FieldValue]:
    fields = {}

    def visit(node: Any, pointer: str, containers: tuple[type, ...]) -> None:
        kind = type(node)
        if len(containers) > _MAX_DEPTH:
            raise ValidationError("Saved JSON field depth exceeds the engineering limit")
        if kind in {dict, list} and node:
            children = node.items() if kind is dict else enumerate(node)
            for key, child in children:
                if kind is dict and type(key) is not str:
                    raise ValidationError("Saved JSON object keys must be strings")
                visit(child, _pointer_child(pointer, key), (*containers, kind))
            return
        if node is not None and kind not in {str, int, float, bool, dict, list}:
            raise ValidationError("Saved JSON fields must contain supported JSON types")
        if kind is float and not math.isfinite(node):
            raise ValidationError("Saved JSON fields must contain finite numbers")
        try:
            pointer.encode("utf-8")
            if kind is str:
                node.encode("utf-8")
        except UnicodeEncodeError as error:
            raise ValidationError("Saved JSON fields must contain valid UTF-8 text") from error
        fields[pointer] = FieldValue(node, containers)

    visit(value, "", ())
    return fields


def _compare_fields(
    expected: dict[str, FieldValue], observed: dict[str, FieldValue]
) -> tuple[FieldOutcome, ...]:
    outcomes = []
    for pointer in sorted(expected.keys() | observed.keys()):
        status: FieldStatus
        if pointer not in observed:
            status = "missing"
        elif pointer not in expected:
            status = "extra"
        else:
            left, right = expected[pointer], observed[pointer]
            matches = (
                left.containers == right.containers
                and type(left.value) is type(right.value)
                and left.value == right.value
            )
            status = "exact" if matches else "changed"
        outcomes.append(FieldOutcome(pointer, status))
    return tuple(outcomes)


def _captured_outcome(value: Any) -> CapturedOutcome:
    if not isinstance(value, dict):
        return "unrecognized"
    if isinstance(value.get("request"), dict) and "tool" not in value:
        response = value.get("response")
        if not isinstance(response, dict):
            return "unrecognized"
        code, status = response.get("http_status"), response.get("status")
        if type(code) is not int or not 200 <= code <= 599:
            return "unrecognized"
        if 200 <= code < 300 and status in ("complete", "partial"):
            return "http_partial_page" if status == "partial" else "http_complete"
        if 400 <= code <= 599 and status == "error":
            return "http_error"
        return "inconsistent" if status in ("complete", "partial", "error") else "unrecognized"
    if isinstance(value.get("tool"), dict) and "request" not in value:
        if value.get("status") == "success":
            return "tool_success"
        if value.get("status") == "error":
            return "tool_error"
    return "unrecognized"


def _nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _validate_authored_envelope(value: dict[str, Any], captured: CapturedOutcome) -> None:
    if captured in {"unrecognized", "inconsistent"} or not _nonempty_text(value.get("captured_at")):
        raise ValidationError("Saved envelope needs an eligible captured status and timestamp")
    if captured.startswith("http_"):
        request, response = value["request"], value["response"]
        if (
            not _nonempty_text(request.get("id"))
            or not _nonempty_text(request.get("url"))
            or "cursor" not in request
            or (request["cursor"] is not None and not _nonempty_text(request["cursor"]))
            or not isinstance(body := response.get("body"), dict)
        ):
            raise ValidationError("Saved HTTP envelope needs a request identity, cursor, and body")
        if captured == "http_error":
            error = body.get("error")
        else:
            if not isinstance(body.get("items"), list) or "next_cursor" not in body:
                raise ValidationError(
                    "Saved HTTP page needs an item list and an explicit next cursor"
                )
            next_cursor = body["next_cursor"]
            if (captured == "http_complete" and next_cursor is not None) or (
                captured == "http_partial_page" and not _nonempty_text(next_cursor)
            ):
                raise ValidationError("Saved HTTP page status disagrees with its next cursor")
            return
    else:
        tool, trace = value["tool"], value.get("source")
        if (
            not _nonempty_text(tool.get("name"))
            or not _nonempty_text(tool.get("invocation_id"))
            or not isinstance(trace, dict)
            or not all(_nonempty_text(trace.get(key)) for key in ("source_id", "request_id"))
        ):
            raise ValidationError(
                "Saved tool envelope needs tool, invocation, source, and request identities"
            )
        if captured == "tool_success":
            result = value.get("result")
            if (
                not isinstance(result, dict)
                or result.get("scope") != "requested_page_only"
                or "requested_cursor" not in result
                or (
                    result["requested_cursor"] is not None
                    and not _nonempty_text(result["requested_cursor"])
                )
                or not isinstance(result.get("items"), list)
            ):
                raise ValidationError(
                    "Saved tool result needs the requested page scope, cursor, and items"
                )
            return
        error = value.get("error")
    if not isinstance(error, dict) or not all(
        _nonempty_text(error.get(key)) for key in ("code", "message")
    ):
        raise ValidationError("Saved failure envelope needs the captured error code and message")


def prepare_api_tool_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedApiToolFixture:
    if (
        not isinstance(source_bytes, bytes)
        or not 0 < len(source_bytes) <= _MAX_BYTES
        or source_bytes.startswith(b"\xef\xbb\xbf")
    ):
        raise ValidationError("Saved API/tool fixtures need bounded BOM-free UTF-8 bytes")
    _validate_fixture(
        source_bytes,
        source,
        reference,
        subtype=API_TOOL_SUBTYPE,
        protocol=API_TOOL_PROTOCOL,
    )
    evaluation = reference["evaluation"]
    support, contract = evaluation["expected_support_status"], evaluation.get("route_contract_id")
    malformed = (
        support == "unsupported" and contract == API_TOOL_MALFORMED and not reference["units"]
    )
    sha256 = source["sha256"].lower()
    try:
        original = json.loads(
            source_bytes.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
        )
    except json.JSONDecodeError as error:
        if malformed:
            detected = detect_input(
                source_bytes,
                declared_media_type=API_TOOL_MEDIA_TYPE,
                source_metadata={"filename": API_TOOL_FILENAME},
            )
            if (detected.family, detected.subtype) == (InputFamily.STRUCTURED, "json_malformed"):
                return PreparedApiToolFixture(sha256, "malformed")
            raise ValidationError(
                "Malformed fixture bytes do not take the malformed JSON route"
            ) from error
        raise ValidationError("Supported fixture contains malformed saved JSON") from error
    except (UnicodeError, ValueError, RecursionError) as error:
        raise ValidationError("Saved JSON fixture exceeds the input or value contract") from error

    units = reference["units"]
    if (
        support != "supported"
        or contract is not None
        or not isinstance(original, dict)
        or len(units) != 1
        or units[0]["unit_type"] != "source"
        or units[0]["ordinal"] != 0
        or "locator" in units[0]
        or any(
            item["resolution"] != "adjudicated_from_source"
            for item in reference.get("ambiguities", ())
        )
    ):
        raise ValidationError("Saved JSON fixture needs one eligible source-bound envelope")
    original_fields = _field_inventory(original)
    try:
        document = _expected_document(source_bytes, units)
    except RecursionError as error:
        raise ValidationError(
            "Saved JSON reference exceeds the engineering value limits"
        ) from error
    fields = _field_inventory(document.value)
    if any(item.status != "exact" for item in _compare_fields(original_fields, fields)):
        raise ValidationError("Frozen typed reference disagrees with the original saved JSON")
    captured = _captured_outcome(original)
    _validate_authored_envelope(original, captured)
    return PreparedApiToolFixture(sha256, "complete", document, fields, captured)


def score_prepared_api_tool_fixture(
    fixture: PreparedApiToolFixture, observation: ApiToolObservation
) -> ApiToolScore:
    details = (
        fixture.expected_status,
        observation.status,
        len(fixture.fields),
        fixture.captured_outcome,
    )
    if observation.status == "complete" and observation.document is None:
        raise ValidationError("A complete saved JSON observation needs a document block")
    if observation.status != "complete" and observation.document is not None:
        raise ValidationError("Only a complete saved JSON observation can carry a document block")
    if fixture.document is None or observation.status not in {"complete", "output_cap"}:
        return ApiToolScore(*details)
    document = observation.document
    fields = _field_inventory(document.value) if document is not None else {}
    outcomes = _compare_fields(fixture.fields, fields)
    return ApiToolScore(
        *details,
        observed_captured_outcome=_captured_outcome(document.value)
        if document is not None
        else None,
        field_outcomes=outcomes,
        identity_outcomes=tuple(item for item in outcomes if item.pointer in _IDENTITY_PATHS),
        document_locator_match=document.byte_span == fixture.document.byte_span
        if document
        else None,
        exact_text_match=document.exact_text == fixture.document.exact_text if document else None,
    )
