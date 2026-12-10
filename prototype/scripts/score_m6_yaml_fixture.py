"""Score frozen YAML engineering fixtures against document-indexed observations."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Literal

from score_m6_json_fixture import (
    JsonFieldOutcome,
    _check_json_value,
    _compare_fields,
    _pointer_child,
)
from score_m6_json_fixture import _validate_fixture as _validate_reference
from validate_m6_reference_dataset import ValidationError

from memory_service.core.parsing.models import CompletenessLedger

YAML_ENGINEERING_PROTOCOL = "m6-r3.2-yaml-engineering.v1"
YAML_MEDIA_TYPES = ("application/yaml", "text/yaml", "application/x-yaml")
YAML_REJECTION_DIAGNOSTIC = "m6-r3.2-yaml-rejection-diagnostic.v1"
YAML_CAP_WARNING = "adapter_output_byte_limit_reached"
Status = Literal["complete", "partial", "failed", "timeout"]


@dataclass(frozen=True)
class PreparedYamlFixture:
    source_sha256: str
    expected_documents: tuple[Any, ...] | None


@dataclass(frozen=True)
class YamlDocument:
    index: int
    value: Any


@dataclass(frozen=True)
class YamlObservation:
    status: Status
    documents: tuple[YamlDocument, ...] = ()
    warnings: tuple[str, ...] = ()
    completeness: tuple[CompletenessLedger, ...] = ()


@dataclass(frozen=True)
class YamlDocumentOutcome:
    index: int
    returned: bool
    fields: tuple[JsonFieldOutcome, ...]


@dataclass(frozen=True)
class YamlFixtureScore:
    expected_status: Literal["complete", "rejection_diagnostic"]
    observed_status: Status
    route_match: bool
    order_match: bool | None
    document_outcomes: tuple[YamlDocumentOutcome, ...]
    typed_score_unavailable_reason: str | None
    field_byte_locations: None = field(default=None, init=False)
    exact_document_text: None = field(default=None, init=False)
    evidence_grade: Literal["engineering_fixture"] = field(
        default="engineering_fixture", init=False
    )
    publishable: Literal[False] = field(default=False, init=False)

    @property
    def missing_document_indices(self) -> tuple[int, ...]:
        return tuple(doc.index for doc in self.document_outcomes if not doc.returned)

    @property
    def typed_path_counts(self) -> dict[str, int] | None:
        if self.typed_score_unavailable_reason is not None:
            return None
        categories = {"match": "exact", "type_mismatch": "changed", "value_mismatch": "changed"}
        return dict(
            Counter(
                categories.get(outcome.status, outcome.status)
                for doc in self.document_outcomes
                for outcome in doc.fields
            )
        )

    @property
    def typed_exact_fraction(self) -> float | None:
        counts = self.typed_path_counts
        return counts.get("exact", 0) / sum(counts.values()) if counts else None


def _document_value(unit: dict[str, Any]) -> Any:
    if (
        unit["unit_type"] != "record"
        or not unit.get("verifiable", True)
        or len(unit["segments"]) != 1
    ):
        raise ValidationError("YAML fixture needs one verified segment per document")
    segment = unit["segments"][0]
    locator = segment.get("locator", {})
    if (
        segment["ordinal"] != 0
        or segment["segment_type"] != "yaml_value"
        or segment["expected_route_status"] != "returned"
        or segment["verification_status"] != "verified"
        or "expected_value" not in segment
        or locator.get("scheme") != "source_order"
        or locator.keys() - {"scheme", "unit_id"}
        or locator.get("unit_id") not in {None, unit["unit_id"]}
    ):
        raise ValidationError("YAML fixture needs a typed value and document-order locator")
    value = segment["expected_value"]
    _check_json_value(value)
    return deepcopy(value)


def prepare_yaml_fixture(
    source_bytes: bytes, source: dict[str, Any], reference: dict[str, Any]
) -> PreparedYamlFixture:
    """Validate the frozen labels and file identity without parsing YAML in the evaluator."""
    if not isinstance(source_bytes, bytes):
        raise ValidationError("YAML fixtures require immutable source bytes")
    _validate_reference(
        source_bytes,
        source,
        reference,
        subtype="yaml",
        media_types=YAML_MEDIA_TYPES,
        protocol=YAML_ENGINEERING_PROTOCOL,
    )
    try:
        source_bytes.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValidationError("YAML engineering fixtures require BOM-free UTF-8") from error
    if not source_bytes or source_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValidationError("YAML engineering fixtures require nonempty BOM-free UTF-8 bytes")
    evaluation = reference["evaluation"]
    units = reference["units"]
    if evaluation["expected_support_status"] == "unsupported":
        if units or evaluation.get("route_contract_id") != YAML_REJECTION_DIAGNOSTIC:
            raise ValidationError("YAML rejection diagnostics cannot define typed score targets")
        return PreparedYamlFixture(source["sha256"].lower(), None)
    if (
        evaluation["expected_support_status"] != "supported"
        or evaluation.get("route_contract_id") == YAML_REJECTION_DIAGNOSTIC
        or [unit["ordinal"] for unit in units] != list(range(len(units)))
        or any(type(unit["ordinal"]) is not int for unit in units)
        or len({unit["unit_id"] for unit in units}) != len(units)
    ):
        raise ValidationError("YAML reference needs a supported route and unique ordered documents")
    documents = tuple(_document_value(unit) for unit in units)
    if len({unit["segments"][0]["segment_id"] for unit in units}) != len(units):
        raise ValidationError("Repeated YAML segment ID")
    return PreparedYamlFixture(source["sha256"].lower(), documents)


def _index_documents(
    observation: YamlObservation, expected: tuple[Any, ...] | None
) -> dict[int, Any]:
    indexed: dict[int, Any] = {}
    for doc in observation.documents:
        if (
            type(doc.index) is not int
            or doc.index < 0
            or doc.index in indexed
            or (expected is not None and doc.index >= len(expected))
        ):
            raise ValidationError("YAML worker returned a duplicate or invalid document index")
        _check_json_value(doc.value)
        indexed[doc.index] = doc.value
    size = len(indexed)
    if indexed.keys() != set(range(size)):
        raise ValidationError("YAML worker documents do not form an original ordinal prefix")
    if observation.status == "complete":
        ledger = CompletenessLedger(
            unit_name="yaml_documents",
            expected=size,
            attempted=size,
            completed=size,
            skipped=0,
            failed=0,
            verifiable=True,
        )
        if (
            observation.completeness != (ledger,)
            or observation.warnings
            or (expected is not None and size != len(expected))
        ):
            raise ValidationError("Complete YAML reply contradicts its document evidence")
    elif observation.status == "partial":
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=size + 1,
            completed=size,
            skipped=1,
            failed=0,
            reasons=(YAML_CAP_WARNING,),
            verifiable=False,
        )
        if (
            observation.completeness != (ledger,)
            or observation.warnings != (YAML_CAP_WARNING,)
            or (expected is not None and size >= len(expected))
            or tuple(indexed) != tuple(range(size))
        ):
            raise ValidationError("Partial YAML reply lacks consistent output-cap evidence")
    elif observation.status not in {"failed", "timeout"} or (
        indexed or observation.completeness or observation.warnings
    ):
        raise ValidationError("YAML worker failure contains inconsistent output evidence")
    return indexed


def _missing_document_paths(value: Any, pointer: str = "") -> Iterator[JsonFieldOutcome]:
    """Count the verified typed units in a document omitted from a valid reply."""
    if isinstance(value, (dict, list)) and value:
        children = sorted(value.items()) if isinstance(value, dict) else enumerate(value)
        for key, child in children:
            yield from _missing_document_paths(child, _pointer_child(pointer, key))
    else:
        yield JsonFieldOutcome(pointer, "missing")


def score_prepared_yaml_fixture(
    fixture: PreparedYamlFixture, observation: YamlObservation
) -> YamlFixtureScore:
    """Score returned document paths and show coverage across all expected documents."""
    expected = fixture.expected_documents
    indexed = _index_documents(observation, expected)
    if expected is None:
        return YamlFixtureScore(
            "rejection_diagnostic", observation.status, False, None, (), "rejection_diagnostic"
        )
    outcomes = []
    for index, value in enumerate(expected):
        if index in indexed:
            outcomes.append(
                YamlDocumentOutcome(index, True, tuple(_compare_fields(value, indexed[index])))
            )
        else:
            fields = (
                tuple(_missing_document_paths(value)) if observation.status == "partial" else ()
            )
            outcomes.append(YamlDocumentOutcome(index, False, fields))
    reason = None
    if observation.status in {"failed", "timeout"}:
        reason = observation.status
    elif not expected:
        reason = "zero_denominator"
    return YamlFixtureScore(
        "complete",
        observation.status,
        observation.status == "complete",
        tuple(indexed) == tuple(range(len(indexed))) if len(indexed) > 1 else None,
        tuple(outcomes),
        reason,
    )
