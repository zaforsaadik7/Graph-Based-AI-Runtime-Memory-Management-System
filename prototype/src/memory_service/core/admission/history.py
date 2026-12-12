"""Conservative canonicalization, lineage grouping, LINK_EVIDENCE, and Step 2b history rules."""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from memory_service.core.admission.contracts import (
    AuthorshipDecision,
    CandidateAdmission,
    CorroborationKind,
    HistoryProposal,
    LifecycleSubject,
    PriorRecordAuthorship,
)
from memory_service.core.admission.guards import AdmissionChecks
from memory_service.core.admission.snapshot import (
    HistoryEdge,
    SemanticSnapshot,
    StoredMention,
    record_version_digest,
)
from memory_service.core.contracts import (
    EvidenceRef,
    InterpretationKind,
    LifecycleState,
    MemoryRecord,
    PrincipalContext,
    SourceItem,
    TimePrecision,
    ValidationState,
    ValidTime,
)
from memory_service.core.entity_resolution.mentions import candidate_roles
from memory_service.core.entity_resolution.resolution import IdentityDecision, IdentityOutcome
from memory_service.core.extraction.service import CandidateOutcome
from memory_service.core.neo4j_storage import (
    HistoryLinkKind,
    canonical_json,
    stable_application_id,
)
from memory_service.core.record_schemas import (
    EntityMentionValue,
    EntityReferenceValue,
    EventPayload,
    FactClaimPayload,
    GoalOrPlanPayload,
    HolderReference,
    LiteralValue,
    PayloadModel,
    PreferencePayload,
    RecordReferenceValue,
    RecordType,
    SchemaError,
    UnknownArgumentValue,
    parse_memory_record,
)
from memory_service.core.relation_registry import (
    EventKindRegistrySnapshot,
    RelationDefinition,
    RelationRegistrySnapshot,
    ResolutionState,
)
from memory_service.core.source_intake import IntakeDeniedError

TemporalOrder = Literal[
    "strictly_after",
    "strictly_before",
    "open_ambiguous",
    "overlapping_or_unknown",
]


@dataclass(frozen=True)
class PriorAuthorshipCheck:
    """One verified prior-record authorship check pinned for pre-return recheck."""

    record: MemoryRecord
    evidence: EvidenceRef
    source_digest: str
    decision: AuthorshipDecision


@dataclass(frozen=True)
class CanonicalRecord:
    """Deterministic structural keys for equivalence, conflict domains, and intra-batch checks."""

    equivalence_key: str
    conflict_domain_key: str
    batch_equivalence_key: str = ""
    batch_domain_key: str = ""
    domain_has_propose_new: bool = False
    value_has_propose_new: bool = False
    record_type: RecordType | None = None
    effective_time: ValidTime | None = None
    event_identity_key: str | None = None
    batch_event_identity_key: str | None = None
    canonical_location: str | None = None
    core_key: str = ""
    qualifier_set: frozenset[str] = frozenset()
    attribute_set: frozenset[str] = frozenset()

    @property
    def has_propose_new(self) -> bool:
        return self.domain_has_propose_new or self.value_has_propose_new


def _utc_iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(UTC).isoformat()


def _canonical_time(value: ValidTime | None) -> list[object] | None:
    if value is None:
        return None
    return [value.precision.value, _utc_iso(value.start), _utc_iso(value.end)]


def _canonical_literal(value: LiteralValue) -> list[object]:
    raw = value.value
    if raw is None:
        tag = "null"
    elif isinstance(raw, bool):
        tag = "bool"
    elif isinstance(raw, int):
        tag = "int"
    elif isinstance(raw, float):
        tag = "float"
    elif isinstance(raw, str):
        tag = "str"
    elif isinstance(raw, list):
        tag = "list"
    elif isinstance(raw, dict):
        tag = "dict"
    else:
        tag = type(raw).__name__
    return ["literal", tag, raw, value.value_type, value.unit]


def _normalize_wording(text: str) -> str:
    return " ".join(text.strip().casefold().split())


def _canonical_value(
    value: object,
    *,
    role_index: int | None,
    candidate_id: str | None,
    role_decisions: dict[int, IdentityDecision] | None,
    batch_mode: bool = False,
) -> tuple[object, bool] | None:
    """Return (canonical_json_value, is_propose_new) or None if unresolved."""
    if value is None:
        return None, False
    if isinstance(value, LiteralValue):
        return _canonical_literal(value), False
    if isinstance(value, RecordReferenceValue):
        return ["record_ref", value.record_id], False
    if isinstance(value, UnknownArgumentValue):
        return None
    if isinstance(value, EntityReferenceValue):
        return ["entity", value.entity_id], False
    if isinstance(value, EntityMentionValue):
        if role_decisions is not None:
            if role_index is None or role_index not in role_decisions:
                return None
            decision = role_decisions[role_index]
            if decision.outcome is IdentityOutcome.MATCH_EXISTING and decision.entity_id:
                return ["entity", decision.entity_id], False
            if decision.outcome is IdentityOutcome.PROPOSE_NEW:
                if batch_mode:
                    return [
                        "batch_propose_new",
                        decision.entity_type or "",
                        _normalize_wording(decision.mention.wording),
                    ], True
                return ["propose_new", candidate_id or "", role_index], True
            return None
        if value.entity_id:
            return ["entity", value.entity_id], False
        return None
    if isinstance(value, HolderReference):
        if value.kind == "source":
            return ["source_holder"], False
        if value.kind == "entity_reference" and value.entity_id:
            return ["entity_holder", value.entity_id], False
        if value.kind == "entity_mention":
            if role_decisions is not None:
                if role_index is None or role_index not in role_decisions:
                    return None
                decision = role_decisions[role_index]
                if decision.outcome is IdentityOutcome.MATCH_EXISTING and decision.entity_id:
                    return ["entity_holder", decision.entity_id], False
                if decision.outcome is IdentityOutcome.PROPOSE_NEW:
                    if batch_mode:
                        return [
                            "batch_propose_new_holder",
                            decision.entity_type or "",
                            _normalize_wording(decision.mention.wording),
                        ], True
                    return ["propose_new_holder", candidate_id or "", role_index], True
                return None
            if value.entity_id:
                return ["entity_holder", value.entity_id], False
            return None
    return None


def _canonical_predicate_def(
    text: str,
    registry: RelationRegistrySnapshot,
    *,
    extraction_registry_version: str | None = None,
) -> RelationDefinition | None:
    res = registry.resolve_extraction_candidate(
        text,
        extraction_registry_version=extraction_registry_version or registry.registry_version,
    )
    if res.state is not ResolutionState.RESOLVED or not res.predicate_id:
        return None
    return next((r for r in registry.relations if r.predicate_id == res.predicate_id), None)


def _canonical_event_kind(
    text: str,
    registry: EventKindRegistrySnapshot,
    *,
    extraction_registry_version: str | None = None,
) -> str | None:
    res = registry.resolve_extraction_candidate(
        text,
        extraction_registry_version=extraction_registry_version or registry.registry_version,
    )
    if res.state is ResolutionState.RESOLVED and res.canonical_name:
        return res.canonical_name
    return None


def _canonicalize_payload(
    payload: PayloadModel,
    valid_time: ValidTime | None,
    *,
    relation_registry: RelationRegistrySnapshot,
    event_registry: EventKindRegistrySnapshot,
    candidate_id: str | None = None,
    role_decisions: dict[int, IdentityDecision] | None = None,
    extraction_relation_version: str | None = None,
    extraction_event_version: str | None = None,
) -> CanonicalRecord | None:
    def resolve_pair(idx: int, value: object) -> tuple[object, object, bool] | None:
        r_store = _canonical_value(
            value,
            role_index=idx,
            candidate_id=candidate_id,
            role_decisions=role_decisions,
            batch_mode=False,
        )
        r_batch = _canonical_value(
            value,
            role_index=idx,
            candidate_id=candidate_id,
            role_decisions=role_decisions,
            batch_mode=True,
        )
        if r_store is None or r_batch is None:
            return None
        return r_store[0], r_batch[0], r_store[1]

    if isinstance(payload, FactClaimPayload):
        rel_def = _canonical_predicate_def(
            payload.proposition.predicate_text,
            relation_registry,
            extraction_registry_version=extraction_relation_version,
        )
        if rel_def is None:
            return None
        predicate = rel_def.canonical_name
        idx = 0
        args_store: list[list[object]] = []
        args_batch: list[list[object]] = []
        arg_is_new: list[tuple[str, bool]] = []
        for arg in payload.proposition.arguments:
            resolved = resolve_pair(idx, arg.value)
            if resolved is None:
                return None
            v_store, v_batch, is_new = resolved
            args_store.append([arg.role, v_store])
            args_batch.append([arg.role, v_batch])
            arg_is_new.append((arg.role, is_new))
            idx += 1

        assessments_store: list[list[object]] = []
        assessments_batch: list[list[object]] = []
        value_new = False
        for assessment in payload.factuality_assessments:
            resolved = resolve_pair(idx, assessment.holder_ref)
            if resolved is None:
                return None
            h_store, h_batch, is_new = resolved
            if is_new:
                value_new = True
            assessments_store.append(
                [h_store, assessment.factuality_degree.value, assessment.polarity.value]
            )
            assessments_batch.append(
                [h_batch, assessment.factuality_degree.value, assessment.polarity.value]
            )
            idx += 1

        qualifiers_store: list[list[object]] = []
        qualifiers_batch: list[list[object]] = []
        for qual in payload.proposition.qualifiers:
            if qual.value is not None:
                resolved = resolve_pair(idx, qual.value)
                if resolved is None:
                    return None
                q_store, q_batch, is_new = resolved
                if is_new:
                    value_new = True
            else:
                q_store, q_batch = None, None
            qualifiers_store.append([qual.kind.value, qual.property, q_store, qual.original_text])
            qualifiers_batch.append([qual.kind.value, qual.property, q_batch, qual.original_text])
            idx += 1

        args_sorted = sorted(args_store, key=lambda item: (item[0], canonical_json(item[1])))
        args_batch_sorted = sorted(args_batch, key=lambda item: (item[0], canonical_json(item[1])))
        assessments_sorted = sorted(assessments_store, key=canonical_json)
        assessments_batch_sorted = sorted(assessments_batch, key=canonical_json)
        qualifiers_sorted = sorted(qualifiers_store, key=canonical_json)
        qualifiers_batch_sorted = sorted(qualifiers_batch, key=canonical_json)
        links_sorted = sorted(
            ([link.kind.value, link.target_claim_id] for link in payload.claim_links),
            key=canonical_json,
        )

        eq_obj = {
            "type": RecordType.FACT_CLAIM.value,
            "frame_kind": payload.proposition.kind.value,
            "predicate": predicate,
            "arguments": args_sorted,
            "assessments": assessments_sorted,
            "qualifiers": qualifiers_sorted,
            "world_mode": payload.world_mode.value,
            "discourse_act": payload.discourse_act.value if payload.discourse_act else None,
            "claim_links": links_sorted,
            "valid_time": _canonical_time(valid_time),
        }
        eq_batch_obj = {
            **eq_obj,
            "arguments": args_batch_sorted,
            "assessments": assessments_batch_sorted,
            "qualifiers": qualifiers_batch_sorted,
        }
        truth_scope_quals = [q for q in qualifiers_sorted if q[0] == "truth_scope"]
        extra_detail_quals = [q for q in qualifiers_sorted if q[0] != "truth_scope"]
        core_obj = {
            "type": RecordType.FACT_CLAIM.value,
            "frame_kind": payload.proposition.kind.value,
            "predicate": predicate,
            "arguments": args_sorted,
            "assessments": assessments_sorted,
            "truth_scope_qualifiers": truth_scope_quals,
            "world_mode": payload.world_mode.value,
            "discourse_act": payload.discourse_act.value if payload.discourse_act else None,
            "claim_links": links_sorted,
        }

        source_role = rel_def.source_role
        has_source_role = any(item[0] == source_role for item in args_store)
        subject_store = next(
            (item[1] for item in args_store if item[0] == source_role), args_sorted[0][1]
        )
        subject_batch = next(
            (item[1] for item in args_batch if item[0] == source_role), args_batch_sorted[0][1]
        )
        if rel_def.single_valued:
            domain_obj: dict[str, object] = {
                "type": RecordType.FACT_CLAIM.value,
                "predicate": predicate,
                "subject": subject_store,
                "world_mode": payload.world_mode.value,
            }
            domain_batch_obj: dict[str, object] = {
                "type": RecordType.FACT_CLAIM.value,
                "predicate": predicate,
                "subject": subject_batch,
                "world_mode": payload.world_mode.value,
            }
            if has_source_role:
                domain_new = any(is_new for role, is_new in arg_is_new if role == source_role)
                if any(is_new for role, is_new in arg_is_new if role != source_role):
                    value_new = True
            else:
                domain_new = any(is_new for _, is_new in arg_is_new[:1])
                if any(is_new for _, is_new in arg_is_new[1:]):
                    value_new = True
        else:
            domain_obj = {
                "type": RecordType.FACT_CLAIM.value,
                "predicate": predicate,
                "arguments": args_sorted,
                "world_mode": payload.world_mode.value,
            }
            domain_batch_obj = {
                "type": RecordType.FACT_CLAIM.value,
                "predicate": predicate,
                "arguments": args_batch_sorted,
                "world_mode": payload.world_mode.value,
            }
            domain_new = any(is_new for _, is_new in arg_is_new)

        return CanonicalRecord(
            equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_obj)),
            conflict_domain_key=stable_application_id("m9-domain", canonical_json(domain_obj)),
            batch_equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_batch_obj)),
            batch_domain_key=stable_application_id("m9-domain", canonical_json(domain_batch_obj)),
            domain_has_propose_new=domain_new,
            value_has_propose_new=value_new,
            record_type=RecordType.FACT_CLAIM,
            effective_time=valid_time,
            core_key=stable_application_id("m9-core", canonical_json(core_obj)),
            qualifier_set=frozenset(canonical_json(q) for q in extra_detail_quals),
        )

    if isinstance(payload, EventPayload):
        event_kind = _canonical_event_kind(
            payload.event_kind,
            event_registry,
            extraction_registry_version=extraction_event_version,
        )
        if event_kind is None:
            return None
        idx = 0
        parts_store: list[list[object]] = []
        parts_batch: list[list[object]] = []
        domain_new = False
        value_new = False
        for part in payload.participants:
            resolved = resolve_pair(idx, part.value)
            if resolved is None:
                return None
            p_store, p_batch, is_new = resolved
            if is_new:
                domain_new = True
            parts_store.append([part.role, p_store])
            parts_batch.append([part.role, p_batch])
            idx += 1

        loc_store: object = None
        loc_batch: object = None
        if payload.location is not None:
            resolved = resolve_pair(idx, payload.location)
            if resolved is None:
                return None
            loc_store, loc_batch, is_new = resolved
            if is_new:
                value_new = True
        idx += 1

        attrs_store: list[list[object]] = []
        attrs_batch: list[list[object]] = []
        for attr in payload.attributes:
            if attr.value is not None:
                resolved = resolve_pair(idx, attr.value)
                if resolved is None:
                    return None
                a_store, a_batch, is_new = resolved
                if is_new:
                    value_new = True
            else:
                a_store, a_batch = None, None
            attrs_store.append([attr.kind.value, attr.property, a_store, attr.original_text])
            attrs_batch.append([attr.kind.value, attr.property, a_batch, attr.original_text])
            idx += 1

        parts_sorted = sorted(parts_store, key=lambda item: (item[0], canonical_json(item[1])))
        parts_batch_sorted = sorted(
            parts_batch, key=lambda item: (item[0], canonical_json(item[1]))
        )
        attrs_sorted = sorted(attrs_store, key=canonical_json)
        attrs_batch_sorted = sorted(attrs_batch, key=canonical_json)

        eq_obj = {
            "type": RecordType.EVENT.value,
            "event_kind": event_kind,
            "participants": parts_sorted,
            "occurrence_time": _canonical_time(payload.occurrence_time),
            "location": loc_store,
            "attributes": attrs_sorted,
        }
        eq_batch_obj = {
            **eq_obj,
            "participants": parts_batch_sorted,
            "location": loc_batch,
            "attributes": attrs_batch_sorted,
        }
        domain_obj = {
            "type": RecordType.EVENT.value,
            "event_kind": event_kind,
            "occurrence_time": _canonical_time(payload.occurrence_time),
            "participants": parts_sorted,
        }
        domain_batch_obj = {
            "type": RecordType.EVENT.value,
            "event_kind": event_kind,
            "occurrence_time": _canonical_time(payload.occurrence_time),
            "participants": parts_batch_sorted,
        }
        ev_identity_obj = {
            "type": RecordType.EVENT.value,
            "event_kind": event_kind,
            "participants": parts_sorted,
        }
        ev_batch_identity_obj = {
            "type": RecordType.EVENT.value,
            "event_kind": event_kind,
            "participants": parts_batch_sorted,
        }
        truth_scope_attrs = [a for a in attrs_sorted if a[0] == "truth_scope"]
        extra_detail_attrs = [a for a in attrs_sorted if a[0] != "truth_scope"]
        ev_core_obj = {**domain_obj, "truth_scope_attributes": truth_scope_attrs}
        return CanonicalRecord(
            equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_obj)),
            conflict_domain_key=stable_application_id("m9-domain", canonical_json(domain_obj)),
            batch_equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_batch_obj)),
            batch_domain_key=stable_application_id("m9-domain", canonical_json(domain_batch_obj)),
            domain_has_propose_new=domain_new,
            value_has_propose_new=value_new,
            record_type=RecordType.EVENT,
            effective_time=payload.occurrence_time,
            event_identity_key=stable_application_id(
                "m9-ev-ident", canonical_json(ev_identity_obj)
            ),
            batch_event_identity_key=stable_application_id(
                "m9-ev-ident", canonical_json(ev_batch_identity_obj)
            ),
            canonical_location=canonical_json(loc_store) if payload.location is not None else None,
            core_key=stable_application_id("m9-core", canonical_json(ev_core_obj)),
            attribute_set=frozenset(canonical_json(a) for a in extra_detail_attrs),
        )

    if isinstance(payload, PreferencePayload):
        r_holder = resolve_pair(0, payload.holder_ref)
        r_target = resolve_pair(1, payload.target.value)
        r_pref = resolve_pair(2, payload.preferred_value)
        if r_holder is None or r_target is None or r_pref is None:
            return None
        h_store, h_batch, h_new = r_holder
        t_store, t_batch, t_new = r_target
        p_store, p_batch, p_new = r_pref
        eq_obj = {
            "type": RecordType.PREFERENCE.value,
            "holder": h_store,
            "target_role": payload.target.role,
            "target_value": t_store,
            "preferred_value": p_store,
            "context": payload.context,
            "persistence": payload.persistence.value,
            "valid_time": _canonical_time(valid_time),
        }
        eq_batch_obj = {
            **eq_obj,
            "holder": h_batch,
            "target_value": t_batch,
            "preferred_value": p_batch,
        }
        domain_obj = {
            "type": RecordType.PREFERENCE.value,
            "holder": h_store,
            "target_role": payload.target.role,
            "target_value": t_store,
            "context": payload.context,
        }
        domain_batch_obj = {
            "type": RecordType.PREFERENCE.value,
            "holder": h_batch,
            "target_role": payload.target.role,
            "target_value": t_batch,
            "context": payload.context,
        }
        core_obj = {
            **domain_obj,
            "preferred_value": p_store,
            "persistence": payload.persistence.value,
        }
        return CanonicalRecord(
            equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_obj)),
            conflict_domain_key=stable_application_id("m9-domain", canonical_json(domain_obj)),
            batch_equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_batch_obj)),
            batch_domain_key=stable_application_id("m9-domain", canonical_json(domain_batch_obj)),
            domain_has_propose_new=h_new or t_new,
            value_has_propose_new=p_new,
            record_type=RecordType.PREFERENCE,
            effective_time=valid_time,
            core_key=stable_application_id("m9-core", canonical_json(core_obj)),
        )

    if isinstance(payload, GoalOrPlanPayload):
        r_owner = resolve_pair(0, payload.owner_ref)
        if r_owner is None:
            return None
        o_store, o_batch, o_new = r_owner
        t_store: object = None
        t_batch: object = None
        t_new = False
        if payload.target is not None:
            r_target = resolve_pair(1, payload.target)
            if r_target is None:
                return None
            t_store, t_batch, t_new = r_target
        eq_obj = {
            "type": RecordType.GOAL_OR_PLAN.value,
            "owner": o_store,
            "action": payload.action,
            "target": t_store,
            "status": payload.status.value,
            "timeframe": _canonical_time(payload.timeframe),
            "blocker": payload.blocker,
            "valid_time": _canonical_time(valid_time),
        }
        eq_batch_obj = {**eq_obj, "owner": o_batch, "target": t_batch}
        domain_obj = {
            "type": RecordType.GOAL_OR_PLAN.value,
            "owner": o_store,
            "action": payload.action,
            "target": t_store,
        }
        domain_batch_obj = {
            "type": RecordType.GOAL_OR_PLAN.value,
            "owner": o_batch,
            "action": payload.action,
            "target": t_batch,
        }
        core_obj = {**domain_obj, "status": payload.status.value}
        return CanonicalRecord(
            equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_obj)),
            conflict_domain_key=stable_application_id("m9-domain", canonical_json(domain_obj)),
            batch_equivalence_key=stable_application_id("m9-equiv", canonical_json(eq_batch_obj)),
            batch_domain_key=stable_application_id("m9-domain", canonical_json(domain_batch_obj)),
            domain_has_propose_new=o_new or t_new,
            value_has_propose_new=False,
            record_type=RecordType.GOAL_OR_PLAN,
            effective_time=valid_time,
            core_key=stable_application_id("m9-core", canonical_json(core_obj)),
        )

    return None


def canonicalize_candidate(
    outcome: CandidateOutcome,
    role_decisions: dict[int, IdentityDecision],
    *,
    relation_registry: RelationRegistrySnapshot,
    event_registry: EventKindRegistrySnapshot,
    extraction_relation_version: str | None = None,
    extraction_event_version: str | None = None,
) -> CanonicalRecord | None:
    if outcome.payload is None:
        return None
    return _canonicalize_payload(
        outcome.payload,
        outcome.valid_time,
        relation_registry=relation_registry,
        event_registry=event_registry,
        candidate_id=outcome.candidate_id,
        role_decisions=role_decisions,
        extraction_relation_version=extraction_relation_version,
        extraction_event_version=extraction_event_version,
    )


def _stored_mentions_consistent(
    record: MemoryRecord,
    payload: PayloadModel,
    mentions: tuple[StoredMention, ...],
) -> bool:
    """Verify stored :MENTIONS edges align with entity IDs in the parsed payload."""
    if not mentions:
        return True
    payload_entity_ids: set[str] = set()
    for _, value, _ in candidate_roles(
        CandidateOutcome(
            record.memory_id,
            "eligible",
            "stored",
            RecordType(record.record_type),
            payload,
        )
    ):
        if isinstance(value, EntityReferenceValue):
            payload_entity_ids.add(value.entity_id)
        elif isinstance(value, EntityMentionValue) and value.entity_id:
            payload_entity_ids.add(value.entity_id)
        elif (
            isinstance(value, HolderReference)
            and value.kind in {"entity_reference", "entity_mention"}
            and value.entity_id
        ):
            payload_entity_ids.add(value.entity_id)
    return all(item.entity_id in payload_entity_ids for item in mentions)


def canonicalize_stored_record(
    record: MemoryRecord,
    mentions: tuple[StoredMention, ...],
    *,
    relation_registry: RelationRegistrySnapshot,
    event_registry: EventKindRegistrySnapshot,
) -> tuple[CanonicalRecord | None, str | None]:
    """Return (canonical_record_or_none, failure_reason_or_none)."""
    try:
        payload = parse_memory_record(record)
    except SchemaError:
        return None, "stored_record_invalid"
    if not _stored_mentions_consistent(record, payload, mentions):
        return None, "stored_mentions_mismatch"
    canonical = _canonicalize_payload(
        payload,
        record.valid_time,
        relation_registry=relation_registry,
        event_registry=event_registry,
    )
    return canonical, None


class LineageGroups:
    """Union-find provenance-lineage grouping within one authorized scope.

    Groups sources strictly by explicit provenance links (source_id, parent_source_id,
    supersedes_source_id, and DERIVED record source_refs). Matching content bytes are
    checked separately via shares_content_digest() so identical bytes from distinct or
    unknown origins are never conflated with proven shared origin.
    """

    def __init__(
        self,
        sources: tuple[SourceItem, ...],
        records: tuple[MemoryRecord, ...],
    ) -> None:
        self._parent: dict[str, str] = {}
        self._sources_by_id = {source.source_id: source for source in sources}
        self._records_by_id = {record.memory_id: record for record in records}

        for source in sources:
            self._ensure(source.source_id)

        # Group by explicit parent_source_id and supersedes_source_id provenance chains.
        for source in sources:
            for upstream in (source.parent_source_id, source.supersedes_source_id):
                if upstream is not None and upstream in self._sources_by_id:
                    self._union(source.source_id, upstream)

        # Traverse DERIVED records' source_refs so summaries inherit upstream origin lineage.
        for record in records:
            if record.interpretation_kind is InterpretationKind.DERIVED:
                linked_sources = [
                    sid for sid in self._record_source_ids(record) if sid in self._parent
                ]
                if len(linked_sources) > 1:
                    first = linked_sources[0]
                    for other in linked_sources[1:]:
                        self._union(first, other)

    def _ensure(self, key: str) -> None:
        if key not in self._parent:
            self._parent[key] = key

    def find(self, key: str) -> str:
        self._ensure(key)
        root = key
        while self._parent[root] != root:
            root = self._parent[root]
        curr = key
        while self._parent[curr] != root:
            nxt = self._parent[curr]
            self._parent[curr] = root
            curr = nxt
        return root

    def _union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self._parent[rb] = ra
            else:
                self._parent[ra] = rb

    def _record_source_ids(self, record: MemoryRecord) -> list[str]:
        found: list[str] = []
        visited_records: set[str] = {record.memory_id}
        stack = [record]
        while stack:
            current = stack.pop()
            for ref in current.source_refs:
                found.append(ref.source_id)
                if ref.memory_id and ref.memory_id not in visited_records:
                    visited_records.add(ref.memory_id)
                    upstream_rec = self._records_by_id.get(ref.memory_id)
                    if upstream_rec is not None:
                        stack.append(upstream_rec)
        return found

    def roots_for_record(self, record: MemoryRecord) -> frozenset[str]:
        return frozenset(self.find(sid) for sid in self._record_source_ids(record))

    def shares_origin(self, candidate_source_id: str, existing_record: MemoryRecord) -> bool:
        candidate_root = self.find(candidate_source_id)
        return candidate_root in self.roots_for_record(existing_record)

    def shares_content_digest(
        self, candidate_source: SourceItem, existing_record: MemoryRecord
    ) -> bool:
        """Return True when candidate bytes match a supporting source or its provenance lineage."""
        if candidate_source.content_digest is None:
            return False
        record_roots = self.roots_for_record(existing_record)
        for source in self._sources_by_id.values():
            if (
                source.content_digest is not None
                and source.content_digest == candidate_source.content_digest
                and self.find(source.source_id) in record_roots
            ):
                return True
        return False

    def explicitly_supersedes(
        self, candidate_source: SourceItem, existing_record: MemoryRecord
    ) -> bool:
        """Return True if candidate_source.supersedes_source_id targets existing_record."""
        sup = candidate_source.supersedes_source_id
        if sup is None or sup not in self._sources_by_id:
            return False
        return self.find(sup) in self.roots_for_record(existing_record)


def compare_valid_time(prior_time: ValidTime | None, cand_time: ValidTime | None) -> TemporalOrder:
    """Conservatively compare two ValidTime values; only EXACT yields strict ordering."""
    if prior_time is None or cand_time is None:
        return "overlapping_or_unknown"
    if prior_time.precision is TimePrecision.OPEN or cand_time.precision is TimePrecision.OPEN:
        return "open_ambiguous"
    if (
        prior_time.precision is not TimePrecision.EXACT
        or cand_time.precision is not TimePrecision.EXACT
        or prior_time.start is None
        or cand_time.start is None
    ):
        return "overlapping_or_unknown"

    p_start = prior_time.start.astimezone(UTC)
    p_end = prior_time.end.astimezone(UTC) if prior_time.end is not None else None
    c_start = cand_time.start.astimezone(UTC)
    c_end = cand_time.end.astimezone(UTC) if cand_time.end is not None else None

    if p_end is not None:
        if c_start > p_end:
            return "strictly_after"
    else:
        if c_start > p_start and (c_end is None or c_end > p_start):
            return "strictly_after"

    if c_end is not None:
        if c_end < p_start:
            return "strictly_before"
    else:
        if c_start < p_start:
            return "strictly_before"

    return "overlapping_or_unknown"


def _has_history_cycle(domain_ids: set[str], edges: tuple[HistoryEdge, ...]) -> bool:
    """Iterative 3-color DFS over the full connected component touching domain_ids."""
    adj: dict[str, list[str]] = defaultdict(list)
    undirected: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.prior_memory_id == edge.newer_memory_id:
            if edge.prior_memory_id in domain_ids:
                return True
            continue
        adj[edge.prior_memory_id].append(edge.newer_memory_id)
        undirected[edge.prior_memory_id].append(edge.newer_memory_id)
        undirected[edge.newer_memory_id].append(edge.prior_memory_id)

    # Collect all nodes in components touching domain_ids (catches multi-hop non-domain cycles).
    nodes: set[str] = set(domain_ids)
    queue = deque(domain_ids)
    while queue:
        curr = queue.popleft()
        for nbr in undirected.get(curr, ()):
            if nbr not in nodes:
                nodes.add(nbr)
                queue.append(nbr)

    color: dict[str, int] = {}  # 0/unseen, 1=visiting, 2=done
    for start in nodes:
        if color.get(start, 0) != 0:
            continue
        stack: list[tuple[str, int]] = [(start, 0)]
        color[start] = 1
        while stack:
            node, idx = stack[-1]
            neighbors = adj.get(node, ())
            if idx < len(neighbors):
                stack[-1] = (node, idx + 1)
                nxt = neighbors[idx]
                state = color.get(nxt, 0)
                if state == 1:
                    return True
                if state == 0:
                    color[nxt] = 1
                    stack.append((nxt, 0))
            else:
                color[node] = 2
                stack.pop()
    return False


def _compute_active_tips(
    active_domain_records: list[MemoryRecord],
    edges: tuple[HistoryEdge, ...],
) -> tuple[list[MemoryRecord], bool]:
    """Return (active_tips, has_superseded_active) following M4 prior -> newer edges."""
    active_by_id = {r.memory_id: r for r in active_domain_records}
    active_ids = set(active_by_id)

    # Any record with an outgoing UPDATES edge to ANY record (including ARCHIVED) is superseded.
    superseded: set[str] = {
        edge.prior_memory_id for edge in edges if edge.kind is HistoryLinkKind.UPDATES
    }
    # Propagate supersession backward along EXTENDS (M1 --EXTENDS--> M2 --UPDATES--> M3).
    extends_parents: dict[str, list[str]] = defaultdict(list)
    for edge in edges:
        if edge.kind is HistoryLinkKind.EXTENDS:
            extends_parents[edge.newer_memory_id].append(edge.prior_memory_id)
    queue = deque(superseded)
    while queue:
        curr = queue.popleft()
        for parent in extends_parents.get(curr, ()):
            if parent not in superseded:
                superseded.add(parent)
                queue.append(parent)

    has_superseded_active = bool(active_ids & superseded)
    remaining_ids = active_ids - superseded

    # Among remaining active non-superseded records, maximal EXTENDS heads are active tips.
    has_active_extension: set[str] = {
        edge.prior_memory_id
        for edge in edges
        if edge.kind is HistoryLinkKind.EXTENDS
        and edge.prior_memory_id in remaining_ids
        and edge.newer_memory_id in remaining_ids
    }
    tip_ids = sorted(remaining_ids - has_active_extension)
    return [active_by_id[mid] for mid in tip_ids], has_superseded_active


def _is_personal_record(payload: PayloadModel) -> bool:
    if isinstance(payload, (PreferencePayload, GoalOrPlanPayload)):
        return True
    if isinstance(payload, FactClaimPayload):
        return any(a.holder_ref.kind != "source" for a in payload.factuality_assessments)
    return False


def _verify_prior_personal_authorship(
    *,
    checks: AdmissionChecks,
    candidate: CandidateAdmission,
    tip: MemoryRecord,
    sources_by_id: dict[str, SourceItem],
    prior_authorship: PriorRecordAuthorship | None,
    observed_prior_auth: list[PriorAuthorshipCheck],
) -> bool:
    """Verify ALL supporting EvidenceRefs of a personal record match candidate's user principal."""
    if (
        prior_authorship is None
        or candidate.authorship is None
        or candidate.authorship.role != "user"
        or not isinstance(candidate.authorship.author, PrincipalContext)
        or not tip.source_refs
    ):
        return False

    expected_author = candidate.authorship.author
    pending: list[PriorAuthorshipCheck] = []
    for ref in tip.source_refs:
        source = sources_by_id.get(ref.source_id)
        if ref.locator is None or source is None or source.content_digest is None:
            return False
        source_digest = source.content_digest.value
        try:
            decision = prior_authorship.verify_record_authorship(
                checks.read_context(),
                checks.target,
                tip,
                ref,
                source_digest,
                timeout=checks.remaining(),
            )
        except IntakeDeniedError:
            raise
        except (LookupError, OSError):
            return False
        if decision is None:
            return False
        if (
            decision.key.scope_id != checks.target.scope_id
            or decision.key.source_id != ref.source_id
            or decision.key.source_digest != source_digest
            or decision.key.locator != ref.locator
            or not decision.key.selector_version.strip()
            or not decision.version.strip()
            or decision.role != "user"
            or not isinstance(decision.author, PrincipalContext)
            or decision.author != expected_author
        ):
            return False
        pending.append(PriorAuthorshipCheck(tip, ref, source_digest, decision))

    observed_prior_auth.extend(pending)
    return True


def _time_strictly_refines(prior_time: ValidTime | None, cand_time: ValidTime | None) -> bool:
    """Return True when candidate resolves an UNKNOWN valid_time to a known (non-OPEN) time."""
    if cand_time is None or cand_time.precision in {TimePrecision.UNKNOWN, TimePrecision.OPEN}:
        return False
    return prior_time is None or prior_time.precision is TimePrecision.UNKNOWN


def _is_compatible_extension(
    *,
    prior_payload: PayloadModel,
    prior_canon: CanonicalRecord,
    cand_payload: PayloadModel,
    cand_canon: CanonicalRecord,
) -> bool:
    """Return True iff candidate strictly adds compatible detail to prior without contradicting."""
    if prior_canon.record_type != cand_canon.record_type:
        return False
    if prior_canon.core_key != cand_canon.core_key:
        return False

    if isinstance(prior_payload, FactClaimPayload) and isinstance(cand_payload, FactClaimPayload):
        if not prior_canon.qualifier_set.issubset(cand_canon.qualifier_set):
            return False
        adds_qual = len(cand_canon.qualifier_set) > len(prior_canon.qualifier_set)
        same_time = _canonical_time(prior_canon.effective_time) == _canonical_time(
            cand_canon.effective_time
        )
        refines_time = _time_strictly_refines(prior_canon.effective_time, cand_canon.effective_time)
        return (adds_qual and (same_time or refines_time)) or (refines_time and not adds_qual)

    if isinstance(prior_payload, EventPayload) and isinstance(cand_payload, EventPayload):
        if not prior_canon.attribute_set.issubset(cand_canon.attribute_set):
            return False
        adds_attr = len(cand_canon.attribute_set) > len(prior_canon.attribute_set)
        prior_loc = prior_canon.canonical_location
        cand_loc = cand_canon.canonical_location
        if prior_loc is not None and cand_loc is None:
            return False
        if prior_loc is not None and cand_loc is not None and prior_loc != cand_loc:
            return False
        adds_loc = prior_loc is None and cand_loc is not None
        return adds_attr or adds_loc

    if isinstance(prior_payload, GoalOrPlanPayload) and isinstance(cand_payload, GoalOrPlanPayload):
        if prior_payload.timeframe is not None and (
            cand_payload.timeframe is None
            or _canonical_time(prior_payload.timeframe) != _canonical_time(cand_payload.timeframe)
        ):
            return False
        if prior_payload.blocker is not None and cand_payload.blocker != prior_payload.blocker:
            return False
        adds_tf = prior_payload.timeframe is None and cand_payload.timeframe is not None
        adds_blk = prior_payload.blocker is None and cand_payload.blocker is not None
        same_time = _canonical_time(prior_canon.effective_time) == _canonical_time(
            cand_canon.effective_time
        )
        refines_time = _time_strictly_refines(prior_canon.effective_time, cand_canon.effective_time)
        return (adds_tf or adds_blk or refines_time) and (same_time or refines_time)

    if isinstance(prior_payload, PreferencePayload) and isinstance(cand_payload, PreferencePayload):
        return _time_strictly_refines(prior_canon.effective_time, cand_canon.effective_time)

    return False


def _hold_match(candidate: CandidateAdmission, reason: str) -> CandidateAdmission:
    return replace(
        candidate,
        disposition="hold",
        reason=reason,
        dependency_ids=(),
        durable_reference_ids=(),
        history=None,
    )


def _check_supporting_sources(
    checks: AdmissionChecks,
    record: MemoryRecord,
    sources_by_id: dict[str, SourceItem],
    *,
    allow_archived_source: bool = False,
) -> str | None:
    """Return hold reason if any supporting source is missing or restricted, else None."""
    for ref in record.source_refs:
        if ref.source_id not in sources_by_id:
            return "equivalent_record_source_missing"
        src_life = checks.inspect_lifecycle(LifecycleSubject("source", ref.source_id))
        if src_life.coverage != "complete":
            return "lifecycle_coverage_incomplete"
        allowed_states = (
            {LifecycleState.ACTIVE, LifecycleState.ARCHIVED}
            if allow_archived_source
            else {LifecycleState.ACTIVE}
        )
        if (
            src_life.suppressed is not False
            or src_life.readable is not True
            or src_life.retainable is not True
            or src_life.state not in allowed_states
        ):
            return "equivalent_record_source_restricted"
    return None


def _inspect_domain_record(
    checks: AdmissionChecks,
    stored: MemoryRecord,
    sources_by_id: dict[str, SourceItem],
) -> tuple[LifecycleState | None, str | None]:
    """Validate stored record validation_state, lifecycle, and supporting sources."""
    if stored.validation_state is not ValidationState.VALIDATED:
        return None, "equivalent_record_not_validated"
    life = checks.inspect_lifecycle(LifecycleSubject("record", stored.memory_id))
    if life.coverage != "complete":
        return None, "lifecycle_coverage_incomplete"
    if life.state is not stored.lifecycle_state:
        return None, "equivalent_record_lifecycle_mismatch"
    if (
        life.suppressed is not False
        or life.readable is not True
        or life.retainable is not True
        or life.state in {LifecycleState.DELETE_PENDING, LifecycleState.DELETED}
    ):
        return None, "equivalent_record_lifecycle_restricted"
    src_err = _check_supporting_sources(
        checks,
        stored,
        sources_by_id,
        allow_archived_source=(life.state is LifecycleState.ARCHIVED),
    )
    if src_err is not None:
        return None, src_err
    return life.state, None


def evaluate_history_candidate(
    *,
    checks: AdmissionChecks,
    candidate: CandidateAdmission,
    outcome: CandidateOutcome,
    role_decisions: dict[int, IdentityDecision],
    candidate_source: SourceItem,
    snapshot: SemanticSnapshot,
    lineage: LineageGroups,
    relation_registry: RelationRegistrySnapshot,
    event_registry: EventKindRegistrySnapshot,
    matched_versions: dict[str, str],
    consulted_record_ids: set[str],
    prior_authorship: PriorRecordAuthorship | None = None,
    observed_prior_auth: list[PriorAuthorshipCheck] | None = None,
    extraction_relation_version: str | None = None,
    extraction_event_version: str | None = None,
) -> tuple[CandidateAdmission, CanonicalRecord | None]:
    """Evaluate one eligible candidate against the authorized semantic snapshot (Batch 2a + 2b)."""
    prior_auth_log = observed_prior_auth if observed_prior_auth is not None else []
    canonical = canonicalize_candidate(
        outcome,
        role_decisions,
        relation_registry=relation_registry,
        event_registry=event_registry,
        extraction_relation_version=extraction_relation_version,
        extraction_event_version=extraction_event_version,
    )
    if canonical is None or outcome.payload is None:
        return _hold_match(candidate, "canonicalization_unresolved"), None

    # When the conflict domain itself introduces a PROPOSE_NEW entity, no stored record can match.
    if canonical.domain_has_propose_new:
        return (
            replace(
                candidate,
                history=HistoryProposal(action="new_record", reason="new_entity_candidate"),
            ),
            canonical,
        )

    mentions_by_record: dict[str, list[StoredMention]] = defaultdict(list)
    for mention in snapshot.mentions:
        mentions_by_record[mention.memory_id].append(mention)
    sources_by_id = {source.source_id: source for source in snapshot.sources}

    active_equiv: list[MemoryRecord] = []
    archived_equiv: list[MemoryRecord] = []
    active_domain: list[MemoryRecord] = []
    archived_domain: list[MemoryRecord] = []
    parsed_by_id: dict[str, tuple[PayloadModel, CanonicalRecord]] = {}
    same_event_identity_active: list[MemoryRecord] = []

    for stored in snapshot.records:
        if stored.interpretation_kind is InterpretationKind.DERIVED:
            continue
        stored_canonical, stored_error = canonicalize_stored_record(
            stored,
            tuple(mentions_by_record.get(stored.memory_id, ())),
            relation_registry=relation_registry,
            event_registry=event_registry,
        )
        if stored_error is not None:
            return _hold_match(candidate, stored_error), canonical
        if stored_canonical is None:
            continue

        is_equiv = (
            not canonical.value_has_propose_new
            and stored_canonical.equivalence_key == canonical.equivalence_key
        )
        is_domain = stored_canonical.conflict_domain_key == canonical.conflict_domain_key
        is_unknown_event_ambig = (
            canonical.record_type is RecordType.EVENT
            and canonical.effective_time is not None
            and canonical.effective_time.precision is TimePrecision.UNKNOWN
            and canonical.event_identity_key is not None
            and stored_canonical.event_identity_key == canonical.event_identity_key
        )
        if not (is_equiv or is_domain or is_unknown_event_ambig):
            continue

        state, err = _inspect_domain_record(checks, stored, sources_by_id)
        if err is not None:
            return _hold_match(candidate, err), canonical
        assert state is not None
        parsed_by_id[stored.memory_id] = (parse_memory_record(stored), stored_canonical)
        matched_versions[stored.memory_id] = record_version_digest(stored)
        consulted_record_ids.add(stored.memory_id)

        if is_unknown_event_ambig and state is LifecycleState.ACTIVE:
            same_event_identity_active.append(stored)
        if is_equiv:
            if state is LifecycleState.ARCHIVED:
                archived_equiv.append(stored)
            else:
                active_equiv.append(stored)
        if is_domain:
            if state is LifecycleState.ARCHIVED:
                archived_domain.append(stored)
            else:
                active_domain.append(stored)

    # 1. Exact equivalence (Batch 2a LINK_EVIDENCE).
    if len(active_equiv) > 1:
        return _hold_match(candidate, "ambiguous_equivalent_records"), canonical
    if len(active_equiv) == 1:
        matched = active_equiv[0]
        cand_src_digest = sources_by_id.get(candidate_source.source_id, candidate_source)
        if lineage.shares_origin(candidate_source.source_id, matched):
            corroboration: CorroborationKind = "same_origin_duplicate"
        elif candidate.authorship is not None and candidate.authorship.role == "summary":
            corroboration = "summary_unverified_origin"
        elif lineage.shares_content_digest(cand_src_digest, matched):
            corroboration = "identical_bytes_unverified_origin"
        else:
            corroboration = "independent_origin"
        return (
            replace(
                candidate,
                history=HistoryProposal(
                    action="link_evidence",
                    reason="equivalent_active_record_matched",
                    target_memory_id=matched.memory_id,
                    corroboration_kind=corroboration,
                ),
            ),
            canonical,
        )

    # 2. Ambiguous UNKNOWN-time event against an existing active event of same (kind, participants).
    if same_event_identity_active:
        return _hold_match(candidate, "ambiguous_event_time"), canonical

    # 3. Domain history cycle check (iterative 3-color DFS over UPDATES and EXTENDS).
    domain_ids = {r.memory_id for r in (*active_domain, *archived_domain)}
    if domain_ids and _has_history_cycle(domain_ids, snapshot.history_edges):
        return _hold_match(candidate, "history_chain_cycle"), canonical

    # 4. No active records in domain.
    if not active_domain:
        if archived_equiv:
            return (
                replace(
                    candidate,
                    history=HistoryProposal(
                        action="new_record", reason="equivalent_only_archived_record"
                    ),
                ),
                canonical,
            )
        return (
            replace(
                candidate,
                history=HistoryProposal(
                    action="new_record",
                    reason=(
                        "new_entity_candidate"
                        if canonical.value_has_propose_new
                        else "no_equivalent_active_record"
                    ),
                ),
            ),
            canonical,
        )

    # 5. Compute active chain tips.
    active_tips, has_superseded_active = _compute_active_tips(active_domain, snapshot.history_edges)
    if not active_tips:
        if has_superseded_active:
            return _hold_match(candidate, "no_active_history_tip"), canonical
        return (
            replace(
                candidate,
                history=HistoryProposal(action="new_record", reason="no_equivalent_active_record"),
            ),
            canonical,
        )

    # 6. Multiple active tips (branched domain): never silently choose one for UPDATES.
    if len(active_tips) > 1:
        tip_ids = tuple(t.memory_id for t in active_tips)
        if any(lineage.explicitly_supersedes(candidate_source, t) for t in active_tips):
            matching_sup = [
                t for t in active_tips if lineage.explicitly_supersedes(candidate_source, t)
            ]
            if len(matching_sup) != 1:
                return _hold_match(candidate, "ambiguous_history_chain_tip"), canonical
            # Unambiguous explicit supersession of one specific branch tip falls through below.
            tip = matching_sup[0]
        else:
            return (
                replace(
                    candidate,
                    history=HistoryProposal(
                        action="disputed_record",
                        reason="branched_history_chain",
                        conflict_memory_ids=tip_ids,
                    ),
                ),
                canonical,
            )
    else:
        tip = active_tips[0]

    tip_payload, tip_canon = parsed_by_id[tip.memory_id]

    # 7. Compatible EXTENDS (requires no PROPOSE_NEW value and role/authorship approval).
    if not canonical.value_has_propose_new and _is_compatible_extension(
        prior_payload=tip_payload,
        prior_canon=tip_canon,
        cand_payload=outcome.payload,
        cand_canon=canonical,
    ):
        cand_role = candidate.authorship.role if candidate.authorship is not None else None
        if _is_personal_record(tip_payload) or _is_personal_record(outcome.payload):
            owner_ok = _verify_prior_personal_authorship(
                checks=checks,
                candidate=candidate,
                tip=tip,
                sources_by_id=sources_by_id,
                prior_authorship=prior_authorship,
                observed_prior_auth=prior_auth_log,
            )
            if not owner_ok:
                return (
                    replace(
                        candidate,
                        history=HistoryProposal(
                            action="disputed_record",
                            reason="prior_personal_authorship_unverified",
                            conflict_memory_ids=(tip.memory_id,),
                        ),
                    ),
                    canonical,
                )
        elif cand_role in {"quoted", "assistant", "summary", None}:
            return (
                replace(
                    candidate,
                    history=HistoryProposal(
                        action="disputed_record",
                        reason="role_cannot_extend_prior",
                        conflict_memory_ids=(tip.memory_id,),
                    ),
                ),
                canonical,
            )
        return (
            replace(
                candidate,
                history=HistoryProposal(
                    action="extend_prior",
                    reason="compatible_detail_extension",
                    target_memory_id=tip.memory_id,
                ),
            ),
            canonical,
        )

    # 8. Explicit supersession or temporal ordering -> UPDATES / historical / disputed / hold.
    explicit_sup = lineage.explicitly_supersedes(candidate_source, tip)
    temporal = compare_valid_time(tip_canon.effective_time, canonical.effective_time)

    if temporal == "open_ambiguous" and not explicit_sup:
        return _hold_match(candidate, "open_time_precision_ambiguous"), canonical

    if temporal == "strictly_before" and not explicit_sup:
        # Check older non-tip records in the same domain for conflicting past overlap.
        past_conflicts: list[str] = []
        for other in active_domain:
            if other.memory_id == tip.memory_id:
                continue
            _, other_canon = parsed_by_id[other.memory_id]
            other_order = compare_valid_time(other_canon.effective_time, canonical.effective_time)
            if other_order == "open_ambiguous":
                return _hold_match(candidate, "open_time_precision_ambiguous"), canonical
            if other_order == "overlapping_or_unknown":
                past_conflicts.append(other.memory_id)
        if past_conflicts:
            return (
                replace(
                    candidate,
                    history=HistoryProposal(
                        action="disputed_record",
                        reason="historical_overlap_conflict",
                        conflict_memory_ids=tuple(sorted(past_conflicts)),
                    ),
                ),
                canonical,
            )
        return (
            replace(
                candidate,
                history=HistoryProposal(
                    action="historical_record",
                    reason="strictly_earlier_historical_claim",
                ),
            ),
            canonical,
        )

    if temporal == "strictly_after" or explicit_sup:
        # Role-aware authorship enforcement.
        cand_role = candidate.authorship.role if candidate.authorship is not None else None
        if _is_personal_record(tip_payload) or _is_personal_record(outcome.payload):
            owner_ok = _verify_prior_personal_authorship(
                checks=checks,
                candidate=candidate,
                tip=tip,
                sources_by_id=sources_by_id,
                prior_authorship=prior_authorship,
                observed_prior_auth=prior_auth_log,
            )
            if not owner_ok:
                return (
                    replace(
                        candidate,
                        history=HistoryProposal(
                            action="disputed_record",
                            reason="prior_personal_authorship_unverified",
                            conflict_memory_ids=(tip.memory_id,),
                        ),
                    ),
                    canonical,
                )
        else:
            # Objective FactClaim: quoted/assistant roles never supersede stored records.
            if cand_role in {"quoted", "assistant", "summary", None}:
                return (
                    replace(
                        candidate,
                        history=HistoryProposal(
                            action="disputed_record",
                            reason="role_cannot_supersede_prior",
                            conflict_memory_ids=(tip.memory_id,),
                        ),
                    ),
                    canonical,
                )

        return (
            replace(
                candidate,
                history=HistoryProposal(
                    action="update_prior",
                    reason=(
                        "explicit_source_supersession"
                        if explicit_sup
                        else "ordered_state_transition"
                    ),
                    target_memory_id=tip.memory_id,
                ),
            ),
            canonical,
        )

    # Overlapping or unknown time without explicit supersession -> preserve both as disputed.
    return (
        replace(
            candidate,
            history=HistoryProposal(
                action="disputed_record",
                reason="overlapping_or_unknown_time_conflict",
                conflict_memory_ids=(tip.memory_id,),
            ),
        ),
        canonical,
    )


def match_equivalent_record(
    *,
    checks: AdmissionChecks,
    candidate: CandidateAdmission,
    outcome: CandidateOutcome,
    role_decisions: dict[int, IdentityDecision],
    candidate_source: SourceItem,
    snapshot: SemanticSnapshot,
    lineage: LineageGroups,
    relation_registry: RelationRegistrySnapshot,
    event_registry: EventKindRegistrySnapshot,
    matched_versions: dict[str, str],
    conflict_domains: set[str],
) -> CandidateAdmission:
    """Compatibility wrapper over evaluate_history_candidate for direct Batch 2a callers."""
    consulted: set[str] = set()
    updated, canonical = evaluate_history_candidate(
        checks=checks,
        candidate=candidate,
        outcome=outcome,
        role_decisions=role_decisions,
        candidate_source=candidate_source,
        snapshot=snapshot,
        lineage=lineage,
        relation_registry=relation_registry,
        event_registry=event_registry,
        matched_versions=matched_versions,
        consulted_record_ids=consulted,
    )
    if canonical is not None:
        conflict_domains.add(canonical.conflict_domain_key)
    return updated


def _total_chronological_order(
    items: list[tuple[tuple[str, str], CanonicalRecord]],
) -> list[tuple[str, str]] | None:
    """Return keys sorted earliest-to-latest iff every pair has a strict EXACT time order."""
    if len(items) < 2:
        return [key for key, _ in items]
    for _, canon in items:
        if (
            canon.effective_time is None
            or canon.effective_time.precision is not TimePrecision.EXACT
            or canon.effective_time.start is None
        ):
            return None
    ordered = sorted(
        items,
        key=lambda pair: (
            pair[1].effective_time.start.astimezone(UTC),  # type: ignore[union-attr]
            pair[0],
        ),
    )
    for idx in range(len(ordered) - 1):
        order = compare_valid_time(
            ordered[idx][1].effective_time, ordered[idx + 1][1].effective_time
        )
        if order != "strictly_after":
            return None
    return [key for key, _ in ordered]


def resolve_intra_batch_siblings(
    decisions: tuple[CandidateAdmission, ...],
    canonicals: dict[tuple[str, str], CanonicalRecord],
) -> tuple[CandidateAdmission, ...]:
    """Detect exact duplicates and domain conflicts among eligible siblings in one evaluation."""
    items = list(decisions)
    key_to_idx: dict[tuple[str, str], int] = {}
    for idx, dec in enumerate(items):
        if dec.disposition == "eligible" and dec.candidate_id is not None:
            key = (dec.extraction_id, dec.candidate_id)
            if key in canonicals:
                key_to_idx[key] = idx

    # Pass 1: Exact intra-batch duplicates (keep first eligible, hold subsequent duplicates).
    seen_equiv: set[str] = set()
    for key, idx in list(key_to_idx.items()):
        canon = canonicals[key]
        if canon.batch_equivalence_key in seen_equiv:
            items[idx] = _hold_match(items[idx], "intra_batch_duplicate")
            del key_to_idx[key]
        else:
            seen_equiv.add(canon.batch_equivalence_key)

    # Pass 2: Intra-batch UNKNOWN-time EventPayload alongside another event of same (kind, parts).
    by_ev_ident: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key in key_to_idx:
        ev_key = canonicals[key].batch_event_identity_key
        if ev_key is not None:
            by_ev_ident[ev_key].append(key)
    for ev_keys in by_ev_ident.values():
        if len(ev_keys) <= 1:
            continue
        for k in list(ev_keys):
            eff = canonicals[k].effective_time
            if eff is not None and eff.precision is TimePrecision.UNKNOWN:
                items[key_to_idx[k]] = _hold_match(items[key_to_idx[k]], "ambiguous_event_time")
                del key_to_idx[k]

    # Pass 3: Same conflict domain among remaining eligible siblings.
    by_domain: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key in key_to_idx:
        by_domain[canonicals[key].batch_domain_key].append(key)

    for domain_keys in by_domain.values():
        if len(domain_keys) <= 1:
            continue
        # Preserve siblings that already matched an existing durable record (link_evidence).
        non_linked = [
            key
            for key in domain_keys
            if not (
                items[key_to_idx[key]].history is not None
                and items[key_to_idx[key]].history.action == "link_evidence"
            )
        ]
        if not non_linked:
            continue
        if len(non_linked) < len(domain_keys):
            # A link_evidence sibling is present -> hold all diverging siblings in the domain.
            for k in non_linked:
                items[key_to_idx[k]] = _hold_match(items[key_to_idx[k]], "intra_batch_conflict")
            continue

        # Check if all non-linked siblings have a strict chronological total order.
        chrono_order = _total_chronological_order([(k, canonicals[k]) for k in non_linked])
        if chrono_order is not None:
            # Keep chronologically earliest eligible; defer later siblings for sequential commit.
            for later_key in chrono_order[1:]:
                items[key_to_idx[later_key]] = _hold_match(
                    items[key_to_idx[later_key]], "intra_batch_ordered_update_deferred"
                )
        else:
            for k in non_linked:
                items[key_to_idx[k]] = _hold_match(items[key_to_idx[k]], "intra_batch_conflict")

    return tuple(items)
