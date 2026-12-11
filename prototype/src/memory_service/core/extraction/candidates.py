"""Bounded scripted-response decoding and reference validation for M7 candidates."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Annotated, Literal

from pydantic import Field, StrictInt, StrictStr, StringConstraints

from memory_service.core.contracts import ContractModel, JsonValue, Locator
from memory_service.core.extraction.adapter import ExtractionLimits
from memory_service.core.extraction.evidence import VerifiedText
from memory_service.core.record_schemas import (
    EventPayload,
    FactClaimPayload,
    GoalOrPlanPayload,
    PayloadModel,
    RecordType,
)

LocalID = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")]


class CandidateResponseError(ValueError):
    """A safe, content-free rejection code for a malformed response."""

    def __init__(self, code: str, *, repairable: bool = False) -> None:
        super().__init__(code)
        self.repairable = repairable


class CitationProposal(ContractModel):
    citation_id: LocalID
    unit_id: Annotated[str, StringConstraints(strict=True, min_length=1, max_length=128)]
    start: StrictInt = Field(ge=0)
    end: StrictInt = Field(gt=0)
    quote: StrictStr = Field(min_length=1)


class CandidateProposal(ContractModel):
    candidate_id: LocalID
    record_type: RecordType
    schema_version: StrictStr = Field(min_length=1, max_length=64)
    interpretation_kind: Literal["direct", "derived"] = "direct"
    payload: dict[str, JsonValue]
    valid_time: dict[str, JsonValue] | None = None
    evidence: tuple[CitationProposal, ...] = Field(min_length=1, max_length=32)


@dataclass(frozen=True)
class BoundCitation:
    citation_id: str
    unit_id: str
    selector_version: str
    locator: Locator
    quote: str = field(repr=False)


@dataclass(frozen=True)
class CandidateReference:
    target_id: str
    types: tuple[RecordType, ...]


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise CandidateResponseError("duplicate_json_key")
    return result


def _nonfinite(_: str) -> object:
    raise CandidateResponseError("nonfinite_json_number")


def _check_depth(text: str, maximum: int) -> None:
    depth = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > maximum:
                raise CandidateResponseError("json_depth_limit")
        elif char in "]}":
            depth -= 1


def _check_scalar_values(root: object) -> None:
    stack = [root]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            stack.extend(value.keys())
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
        elif isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeEncodeError as exc:
                raise CandidateResponseError("invalid_json_unicode") from exc
        elif isinstance(value, float) and not math.isfinite(value):
            raise CandidateResponseError("nonfinite_json_number")


def decode_candidates(body: bytes | None, limits: ExtractionLimits) -> list[object]:
    if body is None:
        raise CandidateResponseError("missing_response_body")
    if len(body) > limits.response_bytes:
        raise CandidateResponseError("response_byte_limit")
    try:
        text = body.decode("utf-8", errors="strict")
        _check_depth(text, limits.json_depth)
        root = json.loads(text, object_pairs_hook=_unique_object, parse_constant=_nonfinite)
    except CandidateResponseError:
        raise
    except json.JSONDecodeError as exc:
        repairable = exc.pos < len(text.rstrip()) and not exc.msg.startswith("Unterminated")
        raise CandidateResponseError("invalid_json_response", repairable=repairable) from exc
    except (ValueError, RecursionError) as exc:
        raise CandidateResponseError("invalid_json_response") from exc
    if not isinstance(root, dict) or set(root) != {"candidates"}:
        raise CandidateResponseError("invalid_response_envelope", repairable=True)
    candidates = root["candidates"]
    if not isinstance(candidates, list):
        raise CandidateResponseError("invalid_response_envelope", repairable=True)
    if len(candidates) > limits.candidate_count:
        raise CandidateResponseError("candidate_count_limit")
    _check_scalar_values(candidates)
    return candidates


def bind_citations(
    proposals: tuple[CitationProposal, ...],
    units: dict[str, VerifiedText],
) -> tuple[BoundCitation, ...] | None:
    result = []
    seen = set()
    for proposed in proposals:
        unit = units.get(proposed.unit_id)
        if unit is None or proposed.citation_id in seen:
            return None
        seen.add(proposed.citation_id)
        coordinates = unit.locator.coordinates
        start, end = coordinates.get("byte_start"), coordinates.get("byte_end")
        raw = unit.text.encode("utf-8")
        if (
            type(start) is not int
            or type(end) is not int
            or start < 0
            or end - start != len(raw)
            or not (0 <= proposed.start < proposed.end <= len(raw))
            or raw[proposed.start : proposed.end] != proposed.quote.encode("utf-8")
        ):
            return None
        result.append(
            BoundCitation(
                citation_id=proposed.citation_id,
                unit_id=proposed.unit_id,
                selector_version=unit.selector_version,
                quote=proposed.quote,
                locator=Locator(
                    kind=unit.locator.kind,
                    coordinates={
                        **coordinates,
                        "byte_start": start + proposed.start,
                        "byte_end": start + proposed.end,
                    },
                ),
            )
        )
    return tuple(result)


def complete_unit(
    citations: tuple[BoundCitation, ...], units: dict[str, VerifiedText]
) -> BoundCitation | None:
    """Require a full unit to keep qualifiers or negation outside a quote visible."""
    unit_id = citations[0].unit_id
    if any(citation.unit_id != unit_id for citation in citations):
        return None
    unit = units[unit_id]
    return next((citation for citation in citations if citation.locator == unit.locator), None)


def candidate_references(payload: PayloadModel) -> tuple[CandidateReference, ...]:
    if isinstance(payload, FactClaimPayload):
        return tuple(
            CandidateReference(link.target_claim_id, (RecordType.FACT_CLAIM,))
            for link in payload.claim_links
        )
    if isinstance(payload, EventPayload):
        return (
            *(CandidateReference(ref, (RecordType.FACT_CLAIM,)) for ref in payload.claim_refs),
            *(
                CandidateReference(link.target_event_id, (RecordType.EVENT,))
                for link in payload.event_relations
            ),
        )
    if isinstance(payload, GoalOrPlanPayload) and payload.completion_record_id is not None:
        return (
            CandidateReference(
                payload.completion_record_id, (RecordType.EVENT, RecordType.FACT_CLAIM)
            ),
        )
    return ()
