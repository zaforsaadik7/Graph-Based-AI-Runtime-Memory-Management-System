"""Check local record dependencies after each candidate has been independently checked."""

from collections import defaultdict
from dataclasses import replace
from graphlib import CycleError, TopologicalSorter

from memory_service.core.admission.contracts import CandidateAdmission
from memory_service.core.entity_resolution.mentions import candidate_roles
from memory_service.core.extraction.candidates import candidate_references
from memory_service.core.extraction.service import BoundCandidateSupport, CandidateOutcome
from memory_service.core.record_schemas import RecordReferenceValue


def check_dependencies(
    outcomes: tuple[CandidateOutcome, ...],
    decisions: tuple[CandidateAdmission, ...],
    support: dict[int, BoundCandidateSupport],
    *,
    allow_durable_record_references: bool = False,
) -> tuple[CandidateAdmission, ...]:
    """Resolve only candidate IDs in this extraction work, never durable record IDs."""
    by_id: dict[str, list[int]] = defaultdict(list)
    for index, outcome in enumerate(outcomes):
        if outcome.candidate_id is not None:
            by_id[outcome.candidate_id].append(index)

    results = list(decisions)
    links: dict[int, tuple[int, ...]] = {}

    def hold(index: int, reason: str) -> None:
        item = results[index]
        if item.disposition == "eligible" or item.reason == "extraction_not_eligible":
            results[index] = replace(item, disposition="hold", reason=reason)

    for index, outcome in enumerate(outcomes):
        if outcome.payload is None or results[index].disposition == "source_only":
            continue
        if any(isinstance(value, RecordReferenceValue) for _, value, _ in candidate_roles(outcome)):
            if not allow_durable_record_references:
                hold(index, "external_record_reference_deferred")
                continue
        references = candidate_references(outcome.payload)
        if not references:
            continue
        targets: list[int] = []
        for reference in references:
            candidates = by_id.get(reference.target_id, [])
            if not candidates:
                hold(index, "dependency_target_missing")
                break
            if len(candidates) != 1:
                hold(index, "dependency_target_ambiguous")
                break
            (target,) = candidates
            if outcomes[target].record_type not in reference.types:
                hold(index, "dependency_target_type_mismatch")
                break
            targets.append(target)
        else:
            links[index] = tuple(dict.fromkeys(targets))

    order = TopologicalSorter(links)
    try:
        order.prepare()
    except CycleError:
        # The order still contains independent candidates and dependencies outside the cycle.
        pass
    evaluated: set[int] = set()
    while ready := order.get_ready():
        for index in ready:
            targets = links.get(index, ())
            if any(results[target].disposition != "eligible" for target in targets):
                hold(index, "dependency_target_held")
            if targets and results[index].disposition == "eligible":
                source = support.get(index)
                if (
                    source is None
                    or source.anchor_id is None
                    or any(
                        (proof := support.get(target)) is None
                        or not proof.transfer
                        or proof.anchor_id != source.anchor_id
                        for target in targets
                    )
                ):
                    hold(index, "dependency_support_unverified")
                else:
                    results[index] = replace(
                        results[index],
                        dependency_ids=tuple(results[target].candidate_id for target in targets),
                    )
            evaluated.add(index)
        order.done(*ready)
    for index in links.keys() - evaluated:
        hold(index, "dependency_cycle_or_blocked")
    return tuple(results)
