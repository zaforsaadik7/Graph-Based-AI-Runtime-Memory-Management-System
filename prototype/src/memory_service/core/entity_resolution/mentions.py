"""Preserve role-specific mentions and their byte positions in trusted M7 output."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

from memory_service.core.contracts import Locator, ValidTime
from memory_service.core.entity_resolution.models import Mention
from memory_service.core.extraction.evidence import VerifiedText
from memory_service.core.extraction.service import CandidateOutcome, ExtractionReport
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.record_schemas import (
    EntityMentionValue,
    EventPayload,
    FactClaimPayload,
    GoalOrPlanPayload,
    HolderReference,
    PreferencePayload,
)


def candidate_roles(outcome: CandidateOutcome) -> Iterator[tuple[str, object, ValidTime | None]]:
    payload = outcome.payload
    time = outcome.valid_time
    if isinstance(payload, FactClaimPayload):
        for argument in payload.proposition.arguments:
            yield argument.role, argument.value, time
        for assessment in payload.factuality_assessments:
            yield "factuality_holder", assessment.holder_ref, time
        for qualifier in payload.proposition.qualifiers:
            yield f"qualifier:{qualifier.property}", qualifier.value, time
    elif isinstance(payload, EventPayload):
        for participant in payload.participants:
            yield participant.role, participant.value, payload.occurrence_time
        yield "location", payload.location, payload.occurrence_time
        for attribute in payload.attributes:
            yield f"attribute:{attribute.property}", attribute.value, payload.occurrence_time
    elif isinstance(payload, PreferencePayload):
        yield "holder", payload.holder_ref, time
        yield payload.target.role, payload.target.value, time
        yield "preferred_value", payload.preferred_value, time
    elif isinstance(payload, GoalOrPlanPayload):
        yield "owner", payload.owner_ref, time
        # A plan deadline is not evidence of when a name was used.
        yield "target", payload.target, time


def _word_part(character: str) -> bool:
    return (
        character.isalnum() or unicodedata.category(character).startswith("M") or character in "_-"
    )


def _location(wording: str, unit: VerifiedText | None) -> Locator | None:
    if unit is None or not wording or not wording.strip():
        return None
    text = unit.text
    matches = []
    for match in re.finditer(re.escape(wording), text):
        start, end = match.span()
        if (start and _word_part(text[start - 1])) or (end < len(text) and _word_part(text[end])):
            continue
        matches.append((start, end))
        if len(matches) > 1:
            return None
    if not matches:
        return None
    coordinates = unit.locator.coordinates
    base = coordinates.get("byte_start")
    end_byte = coordinates.get("byte_end")
    if type(base) is not int or base < 0 or type(end_byte) is not int:
        return None
    if end_byte - base != len(text.encode("utf-8")):
        return None
    start, end = matches[0]
    return Locator(
        kind=unit.locator.kind,
        coordinates={
            **coordinates,
            "byte_start": base + len(text[:start].encode("utf-8")),
            "byte_end": base + len(text[:end].encode("utf-8")),
        },
    )


def mentions_from_report(report: ExtractionReport) -> Iterator[Mention]:
    """Consume the internal M7 report, including a recovery work result's report."""
    evidence = report.evidence
    if not evidence.source_bytes_verified or evidence.status not in {"verified", "partial"}:
        return
    units = {
        block.unit_id: block.evidence for block in evidence.blocks if block.evidence is not None
    }
    for outcome in report.eligible:
        if outcome.interpretation_kind != "direct" or not outcome.candidate_id:
            continue
        anchors = {
            cite.unit_id
            for cite in outcome.citations
            if (unit := units.get(cite.unit_id)) is not None
            and cite.locator == unit.locator
            and cite.selector_version == unit.selector_version
            and cite.quote == unit.text
        }
        anchor = units[next(iter(anchors))] if len(anchors) == 1 else None
        for index, (role, value, time) in enumerate(candidate_roles(outcome)):
            if isinstance(value, EntityMentionValue) and value.entity_id is None:
                wording = value.text
            elif (
                isinstance(value, HolderReference)
                and value.kind == "entity_mention"
                and value.entity_id is None
            ):
                wording = value.text
            else:
                continue
            if wording is None:
                continue
            location = _location(wording, anchor)
            yield Mention(
                stable_application_id(
                    "m8-mention",
                    evidence.scope_id,
                    evidence.source_id,
                    evidence.source_digest.value,
                    evidence.parser_run.run_id,
                    report.request_id,
                    outcome.candidate_id,
                    str(index),
                    role,
                ),
                role,
                wording,
                evidence.source_id,
                evidence.source_digest.value,
                evidence.parser_run.run_id,
                report.request_id,
                outcome.candidate_id,
                location,
                time,
                anchor.locator if anchor else None,
                anchor.selector_version if anchor else None,
                anchor.text if location and anchor else "",
            )
