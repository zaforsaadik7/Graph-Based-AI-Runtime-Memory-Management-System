"""Verify M9 Step 2 Batch 2b: UPDATES/EXTENDS, historical/disputed, authorship, and siblings."""

from __future__ import annotations

import os
from dataclasses import replace
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.admission.contracts import (
    HISTORY_ADMISSION_POLICY_VERSION,
    AuthorshipDecision,
    AuthorshipKey,
    CandidateAdmission,
    LifecycleDecision,
)
from memory_service.core.admission.history import (
    LineageGroups,
    canonicalize_candidate,
    compare_valid_time,
    evaluate_history_candidate,
    resolve_intra_batch_siblings,
)
from memory_service.core.admission.service import AdmissionService
from memory_service.core.admission.snapshot import (
    HistoryEdge,
    Neo4jSemanticSnapshotCatalog,
    SemanticSnapshot,
    record_version_digest,
)
from memory_service.core.contracts import (
    EvidenceRef,
    IntakeState,
    InterpretationKind,
    LifecycleState,
    Locator,
    MemoryRecord,
    Operation,
    PrincipalContext,
    Provenance,
    SourceItem,
    TimePrecision,
    ValidationState,
    ValidTime,
)
from memory_service.core.entity_resolution.identity_evidence import (
    CandidateEvidence,
    IdentityAnchor,
    MentionReview,
)
from memory_service.core.entity_resolution.models import Identifier, Mention, ScopedGraph
from memory_service.core.entity_resolution.resolution import IdentityDecision, IdentityOutcome
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.extraction.service import CandidateOutcome, ExtractionService
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import (
    HistoryLinkKind,
    MemoryGraphNode,
    MemoryHistoryLink,
    memory_graph_properties,
    memory_history_link_properties,
    memory_record_properties,
    source_item_properties,
)
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.record_schemas import (
    CURRENT_RECORD_SCHEMA_VERSION,
    EntityMentionValue,
    EventParticipant,
    EventPayload,
    FactClaimPayload,
    HolderReference,
    LiteralValue,
    NamedArgument,
    PreferencePayload,
    PreferencePersistence,
    RecordType,
)
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
    EndpointFamily,
    RelationDefinition,
    RelationRegistrySnapshot,
    TemporalBehavior,
)
from memory_service.core.source_intake import SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m7_evidence_verification import _SCOPE, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import _FACT, _fact_payload, _propose
from .test_m8_candidate_search import _TARGET, _entry
from .test_m8_identity_resolution import _catalog, _FixtureAuthority, _resolver, _Reviewed
from .test_m9_history_canonical_and_linking import (
    _ATLAS_ID,
    _PYTHON_ID,
    _matched_scenario,
)
from .test_m9_history_snapshot import _stored_source, _StubSnapshotCatalog
from .test_m9_preliminary_admission import _AUTHOR, _NOW, _Adapter, _Scenario
from .test_neo4j_source_intake import _caller

_T1 = datetime(2024, 1, 1, tzinfo=UTC)
_T2 = datetime(2024, 6, 1, tzinfo=UTC)
_T3 = datetime(2025, 1, 1, tzinfo=UTC)
_T4 = datetime(2025, 6, 1, tzinfo=UTC)
_T5 = datetime(2026, 1, 1, tzinfo=UTC)

_LOC = Locator(kind="utf8_byte_range", coordinates={"byte_start": 0, "byte_end": 10})

# Single-valued test relation on a bumped registry version ("1.1.0").
_SINGLE_VALUED_REGISTRY = RelationRegistrySnapshot(
    registry_version="1.1.0",
    relations=(
        *DEFAULT_RELATION_REGISTRY.relations,
        RelationDefinition(
            predicate_id="rel:primary_lang",
            canonical_name="PRIMARY_LANG",
            definition="Single-valued primary language of a project.",
            source_role="subject",
            target_role="object",
            allowed_source_families=(EndpointFamily.ENTITY,),
            allowed_target_families=(EndpointFamily.ENTITY,),
            aliases=("primary language",),
            single_valued=True,
            allowed_qualifier_kinds=("valid_time", "context"),
            temporal_behavior=TemporalBehavior.VALID_TIME,
            positive_examples=("Project Atlas uses Python.",),
            counterexamples=("Project Atlas is compared with Python.",),
            decision_reference="test-only single-valued relation",
        ),
    ),
)

_RUST_ID = Identifier("fieldnote:staff-id", "Rust")
_FLASK_ID = Identifier("fieldnote:staff-id", "Flask")
_PG_ID = Identifier("fieldnote:staff-id", "PostgreSQL")


class _ActiveChecks:
    """Minimal read-only AdmissionChecks double for direct history.py unit tests."""

    def __init__(self, target: ScopedGraph = _TARGET, *, archived_ids: set[str] = frozenset()):
        self.target = target
        self._archived_ids = set(archived_ids)

    def read_context(self):
        return _caller(frozenset({_SCOPE}), Operation.RECORD_READ)

    def remaining(self) -> float:
        return 10.0

    def inspect_lifecycle(self, subject):
        state = (
            LifecycleState.ARCHIVED
            if subject.kind == "record" and subject.item_id in self._archived_ids
            else LifecycleState.ACTIVE
        )
        return LifecycleDecision(
            self.target, subject, "life:v1", "complete", state, True, True, False
        )


def _dec(
    idx: int,
    ent_id: str | None,
    *,
    wording: str = "x",
    outcome: IdentityOutcome = IdentityOutcome.MATCH_EXISTING,
    entity_type: str = "test",
) -> IdentityDecision:
    m = Mention(f"m-{idx}", "r", wording, "src-cand", "9" * 64, "run", "ext-1", "c-1", None, None)
    return IdentityDecision(outcome, "verified", "op", f"dec-{idx}", m, "v1", entity_type, ent_id)


def _cand_admission(
    cand_id: str = "c-1",
    *,
    extraction_id: str = "ext-1",
    role: str = "user",
    author: PrincipalContext | None = _AUTHOR,
    source_id: str = "src-cand",
) -> CandidateAdmission:
    key = AuthorshipKey(_SCOPE, source_id, "9" * 64, _LOC, "m7-utf8-evidence.v1")
    return CandidateAdmission(
        extraction_id=extraction_id,
        candidate_id=cand_id,
        disposition="eligible",
        reason="evidence_and_authorship_verified",
        authorship=AuthorshipDecision(key, role, "role:v1", author, "registered:chat", "turn:1"),
        identities=("dec-0", "dec-1"),
        graph_generation=7,
    )


def _stored_fact(
    memory_id: str,
    *,
    predicate: str = "PRIMARY_LANG",
    subject_id: str = "ent-atlas",
    object_id: str = "ent-python",
    source_ids: tuple[str, ...] = ("src-1",),
    valid_time: ValidTime | None = None,
    lifecycle_state: LifecycleState = LifecycleState.ACTIVE,
    polarity: str = "positive",
    world_mode: str = "actual_world",
    qualifiers: list[dict] | None = None,
    locator: Locator | None = _LOC,
) -> MemoryRecord:
    prop: dict = {
        "kind": "binary_relation",
        "predicate_text": predicate,
        "arguments": [
            {
                "role": "subject",
                "value": {
                    "kind": "entity_reference",
                    "entity_id": subject_id,
                    "display_text": "Project Atlas",
                },
            },
            {
                "role": "object",
                "value": {
                    "kind": "entity_reference",
                    "entity_id": object_id,
                    "display_text": "Python",
                },
            },
        ],
    }
    if qualifiers:
        prop["qualifiers"] = qualifiers
    payload = {
        "proposition": prop,
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "source", "source_id": source_ids[0]},
                "factuality_degree": "certain",
                "polarity": polarity,
            }
        ],
        "world_mode": world_mode,
        "discourse_act": "assertion",
    }
    return MemoryRecord(
        memory_id=memory_id,
        record_type=RecordType.FACT_CLAIM.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=payload,
        source_refs=tuple(EvidenceRef(source_id=sid, locator=locator) for sid in source_ids),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=valid_time or ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=lifecycle_state,
        scope_id=_SCOPE,
    )


def _cand_fact_outcome(
    cand_id: str = "c-1",
    *,
    predicate: str = "PRIMARY_LANG",
    object_text: str = "Rust",
    valid_time: ValidTime | None = None,
    polarity: str = "positive",
    world_mode: str = "actual_world",
    qualifiers: list[dict] | None = None,
    source_id: str = "src-cand",
) -> CandidateOutcome:
    prop: dict = {
        "kind": "binary_relation",
        "predicate_text": predicate,
        "arguments": [
            {"role": "subject", "value": {"kind": "entity_mention", "text": "Project Atlas"}},
            {"role": "object", "value": {"kind": "entity_mention", "text": object_text}},
        ],
    }
    if qualifiers:
        prop["qualifiers"] = qualifiers
    raw = {
        "proposition": prop,
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "source", "source_id": source_id},
                "factuality_degree": "certain",
                "polarity": polarity,
            }
        ],
        "world_mode": world_mode,
        "discourse_act": "assertion",
    }
    payload = FactClaimPayload.model_validate(raw)
    return CandidateOutcome(
        cand_id,
        "eligible",
        "ok",
        RecordType.FACT_CLAIM,
        payload,
        valid_time=valid_time or ValidTime(precision=TimePrecision.UNKNOWN),
    )


def _eval_direct(
    *,
    outcome: CandidateOutcome,
    role_decisions: dict[int, IdentityDecision],
    snapshot: SemanticSnapshot,
    candidate: CandidateAdmission | None = None,
    candidate_source: SourceItem | None = None,
    registry: RelationRegistrySnapshot = _SINGLE_VALUED_REGISTRY,
    prior_authorship=None,
    observed_prior_auth=None,
    archived_ids: set[str] = frozenset(),
):
    cand_src = candidate_source or _stored_source("src-cand", digest="9" * 64)
    all_sources = (
        snapshot.sources
        if any(s.source_id == cand_src.source_id for s in snapshot.sources)
        else (*snapshot.sources, cand_src)
    )
    matched_versions: dict[str, str] = {}
    consulted: set[str] = set()
    res, canon = evaluate_history_candidate(
        checks=_ActiveChecks(archived_ids=archived_ids),
        candidate=candidate or _cand_admission(),
        outcome=outcome,
        role_decisions=role_decisions,
        candidate_source=cand_src,
        snapshot=snapshot,
        lineage=LineageGroups(all_sources, snapshot.records),
        relation_registry=registry,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
        matched_versions=matched_versions,
        consulted_record_ids=consulted,
        prior_authorship=prior_authorship,
        observed_prior_auth=observed_prior_auth,
    )
    return res, canon, matched_versions, consulted


# ---------------------------------------------------------------------------
# 1. Closed-interval boundaries, equal endpoints, OPEN, APPROXIMATE, EXACT
# ---------------------------------------------------------------------------


def test_step2b_temporal_ordering_strict_boundaries_and_open_precision():
    # Closed positive-width intervals: strictly separated -> strictly_after / strictly_before.
    assert (
        compare_valid_time(
            ValidTime(start=_T1, end=_T2, precision=TimePrecision.EXACT),
            ValidTime(start=_T3, end=_T4, precision=TimePrecision.EXACT),
        )
        == "strictly_after"
    )
    assert (
        compare_valid_time(
            ValidTime(start=_T3, end=_T4, precision=TimePrecision.EXACT),
            ValidTime(start=_T1, end=_T2, precision=TimePrecision.EXACT),
        )
        == "strictly_before"
    )
    # Equal endpoints on closed intervals overlap at the shared boundary instant -> overlapping.
    assert (
        compare_valid_time(
            ValidTime(start=_T1, end=_T2, precision=TimePrecision.EXACT),
            ValidTime(start=_T2, end=_T3, precision=TimePrecision.EXACT),
        )
        == "overlapping_or_unknown"
    )
    assert (
        compare_valid_time(
            ValidTime(start=_T2, end=_T3, precision=TimePrecision.EXACT),
            ValidTime(start=_T1, end=_T2, precision=TimePrecision.EXACT),
        )
        == "overlapping_or_unknown"
    )
    # Zero-width point [T1, T1] vs [T1, None] overlaps at T1.
    assert (
        compare_valid_time(
            ValidTime(start=_T1, end=_T1, precision=TimePrecision.EXACT),
            ValidTime(start=_T1, precision=TimePrecision.EXACT),
        )
        == "overlapping_or_unknown"
    )
    # APPROXIMATE and UNKNOWN never establish strict order.
    assert (
        compare_valid_time(
            ValidTime(start=_T1, precision=TimePrecision.APPROXIMATE),
            ValidTime(start=_T3, precision=TimePrecision.APPROXIMATE),
        )
        == "overlapping_or_unknown"
    )
    # OPEN precision is explicitly ambiguous.
    assert (
        compare_valid_time(
            ValidTime(start=_T1, precision=TimePrecision.OPEN),
            ValidTime(start=_T3, precision=TimePrecision.EXACT),
        )
        == "open_ambiguous"
    )
    assert (
        compare_valid_time(
            ValidTime(start=_T1, precision=TimePrecision.EXACT),
            ValidTime(start=_T3, precision=TimePrecision.OPEN),
        )
        == "open_ambiguous"
    )


def test_step2b_equal_endpoints_and_open_time_in_history_evaluation():
    m_prior = _stored_fact(
        "m-prior",
        valid_time=ValidTime(start=_T1, end=_T2, precision=TimePrecision.EXACT),
    )
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_prior,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    roles = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")}

    # Equal endpoint [T1, T2] vs [T2, T3] -> disputed_record (never update_prior).
    eq_after, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            valid_time=ValidTime(start=_T2, end=_T3, precision=TimePrecision.EXACT)
        ),
        role_decisions=roles,
        snapshot=snap,
    )
    assert eq_after.disposition == "eligible" and eq_after.history is not None
    assert eq_after.history.action == "disputed_record"
    assert eq_after.history.conflict_memory_ids == ("m-prior",)

    # Reverse equal endpoint [T2, T3] stored vs [T1, T2] arriving -> disputed_record.
    m_later = _stored_fact(
        "m-later",
        valid_time=ValidTime(start=_T2, end=_T3, precision=TimePrecision.EXACT),
    )
    snap_later = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_later,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    eq_before, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            valid_time=ValidTime(start=_T1, end=_T2, precision=TimePrecision.EXACT)
        ),
        role_decisions=roles,
        snapshot=snap_later,
    )
    assert eq_before.disposition == "eligible" and eq_before.history is not None
    assert eq_before.history.action == "disputed_record"

    # TimePrecision.OPEN on candidate -> hold open_time_precision_ambiguous.
    open_cand, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.OPEN)),
        role_decisions=roles,
        snapshot=snap,
    )
    assert open_cand.disposition == "hold" and open_cand.reason == "open_time_precision_ambiguous"

    # TimePrecision.OPEN on prior tip -> hold open_time_precision_ambiguous.
    m_open = _stored_fact("m-open", valid_time=ValidTime(start=_T1, precision=TimePrecision.OPEN))
    snap_open = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_open,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    open_prior, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions=roles,
        snapshot=snap_open,
    )
    assert open_prior.disposition == "hold" and open_prior.reason == "open_time_precision_ambiguous"


# ---------------------------------------------------------------------------
# 2. Chain tips, EXTENDS lineage, ARCHIVED successor (no active tip), branches, cycles
# ---------------------------------------------------------------------------


def test_step2b_linear_updates_chain_targets_active_tip_only():
    m1 = _stored_fact(
        "m1",
        object_id="ent-py2",
        source_ids=("src-1",),
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    m2 = _stored_fact(
        "m2",
        object_id="ent-python",
        source_ids=("src-2",),
        valid_time=ValidTime(start=_T2, precision=TimePrecision.EXACT),
    )
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "m1", "m2"),),
        sources=(
            _stored_source("src-1", digest="1" * 64),
            _stored_source("src-2", digest="2" * 64),
        ),
    )
    res, _, versions, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=snap,
    )
    assert res.disposition == "eligible" and res.history is not None
    assert res.history.action == "update_prior"
    assert res.history.target_memory_id == "m2"
    assert "m2" in versions


def test_step2b_extends_chain_is_single_tip_and_transitive_updates_supersedes_base():
    # M1 --EXTENDS--> M2 (both ACTIVE): M2 is the single active tip (NOT a branch).
    m1 = _stored_fact(
        "m1",
        object_id="ent-python",
        source_ids=("src-1",),
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    m2 = _stored_fact(
        "m2",
        object_id="ent-python",
        source_ids=("src-2",),
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        qualifiers=[
            {
                "kind": "extra_detail",
                "property": "context",
                "value": {"kind": "literal", "value": "backend"},
                "original_text": "backend",
            }
        ],
    )
    snap_ext = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2),
        history_edges=(HistoryEdge(HistoryLinkKind.EXTENDS, "m1", "m2"),),
        sources=(
            _stored_source("src-1", digest="1" * 64),
            _stored_source("src-2", digest="2" * 64),
        ),
    )
    res_ext, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=snap_ext,
    )
    assert res_ext.disposition == "eligible" and res_ext.history is not None
    assert res_ext.history.action == "update_prior" and res_ext.history.target_memory_id == "m2"

    # M1 --EXTENDS--> M2 --UPDATES--> M3: M1 is transitively superseded; M3 is the sole tip.
    m3 = _stored_fact(
        "m3",
        object_id="ent-go",
        source_ids=("src-3",),
        valid_time=ValidTime(start=_T2, precision=TimePrecision.EXACT),
    )
    snap_trans = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2, m3),
        history_edges=(
            HistoryEdge(HistoryLinkKind.EXTENDS, "m1", "m2"),
            HistoryEdge(HistoryLinkKind.UPDATES, "m2", "m3"),
        ),
        sources=(
            _stored_source("src-1", digest="1" * 64),
            _stored_source("src-2", digest="2" * 64),
            _stored_source("src-3", digest="3" * 64),
        ),
    )
    res_trans, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=snap_trans,
    )
    assert res_trans.disposition == "eligible" and res_trans.history is not None
    assert res_trans.history.action == "update_prior" and res_trans.history.target_memory_id == "m3"


def test_step2b_archived_successor_leaves_no_active_tip_and_holds():
    # M1 (ACTIVE) --UPDATES--> M2 (ARCHIVED): M1 must NOT be resurrected as current tip.
    m1 = _stored_fact(
        "m1",
        object_id="ent-python",
        source_ids=("src-1",),
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        lifecycle_state=LifecycleState.ACTIVE,
    )
    m2 = _stored_fact(
        "m2",
        object_id="ent-go",
        source_ids=("src-2",),
        valid_time=ValidTime(start=_T2, precision=TimePrecision.EXACT),
        lifecycle_state=LifecycleState.ARCHIVED,
    )
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "m1", "m2"),),
        sources=(
            _stored_source("src-1", digest="1" * 64),
            _stored_source("src-2", digest="2" * 64),
        ),
    )
    res, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=snap,
        archived_ids={"m2"},
    )
    assert res.disposition == "hold" and res.reason == "no_active_history_tip"


def test_step2b_branched_tips_disputed_and_history_cycle_holds(pipeline):
    m1 = _stored_fact("m1", object_id="ent-py2", source_ids=("src-1",))
    m2 = _stored_fact("m2", object_id="ent-python", source_ids=("src-2",))
    m3 = _stored_fact("m3", object_id="ent-go", source_ids=("src-3",))
    sources = (
        _stored_source("src-1", digest="1" * 64),
        _stored_source("src-2", digest="2" * 64),
        _stored_source("src-3", digest="3" * 64),
    )
    # Branch: M1 -> M2 and M1 -> M3 -> disputed_record citing both active tips.
    branched = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2, m3),
        history_edges=(
            HistoryEdge(HistoryLinkKind.UPDATES, "m1", "m2"),
            HistoryEdge(HistoryLinkKind.UPDATES, "m1", "m3"),
        ),
        sources=sources,
    )
    res_br, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=branched,
    )
    assert res_br.disposition == "eligible" and res_br.history is not None
    assert res_br.history.action == "disputed_record"
    assert res_br.history.conflict_memory_ids == ("m2", "m3")

    # Cycle: M2 --UPDATES--> M3 --UPDATES--> M2 -> hold history_chain_cycle.
    cyclic = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m2, m3),
        history_edges=(
            HistoryEdge(HistoryLinkKind.UPDATES, "m2", "m3"),
            HistoryEdge(HistoryLinkKind.UPDATES, "m3", "m2"),
        ),
        sources=sources[1:],
    )
    res_cyc, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=cyclic,
    )
    assert res_cyc.disposition == "hold" and res_cyc.reason == "history_chain_cycle"

    # Stub snapshot self-loop & dangling edge fail closed in _validate_snapshot_integrity.
    scenario = _Scenario(pipeline[0], text=_FACT)
    self_loop = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m2,),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "m2", "m2"),),
        sources=sources[1:2],
    )
    res_self = scenario.run(snapshot_catalog=_StubSnapshotCatalog(self_loop))
    assert res_self.status == "hold" and res_self.reason == "history_chain_cycle"

    dangling = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m2,),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "m2", "m-missing"),),
        sources=sources[1:2],
    )
    res_dang = scenario.run(snapshot_catalog=_StubSnapshotCatalog(dangling))
    assert res_dang.status == "hold" and res_dang.reason == "semantic_snapshot_incomplete"


# ---------------------------------------------------------------------------
# 3. Historical preservation, explicit correction, role-aware authorship
# ---------------------------------------------------------------------------


def test_step2b_historical_preservation_and_past_overlap_conflict():
    m_now = _stored_fact(
        "m-now",
        object_id="ent-rust",
        source_ids=("src-2",),
        valid_time=ValidTime(start=_T4, precision=TimePrecision.EXACT),
    )
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_now,),
        sources=(_stored_source("src-2", digest="2" * 64),),
    )
    # Strictly earlier EXACT point-in-time -> historical_record (does not overwrite m-now).
    hist, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            object_text="Python",
            valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        ),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")},
        snapshot=snap,
    )
    assert hist.disposition == "eligible" and hist.history is not None
    assert hist.history.action == "historical_record"
    assert hist.history.target_memory_id is None

    # Conflicting older record at the same past time T1 -> disputed_record citing m-old.
    m_old = _stored_fact(
        "m-old",
        object_id="ent-go",
        source_ids=("src-1",),
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    snap_with_old = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_old, m_now),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "m-old", "m-now"),),
        sources=(
            _stored_source("src-1", digest="1" * 64),
            _stored_source("src-2", digest="2" * 64),
        ),
    )
    past_conflict, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            object_text="Python",
            valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        ),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")},
        snapshot=snap_with_old,
    )
    assert past_conflict.disposition == "eligible" and past_conflict.history is not None
    assert past_conflict.history.action == "disputed_record"
    assert past_conflict.history.conflict_memory_ids == ("m-old",)


def test_step2b_explicit_supersession_and_objective_role_restrictions():
    m_prior = _stored_fact("m-prior", valid_time=ValidTime(precision=TimePrecision.UNKNOWN))
    cand_src = _stored_source("src-cand", digest="9" * 64, supersedes_source_id="src-1")
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_prior,),
        sources=(_stored_source("src-1", digest="1" * 64), cand_src),
    )
    roles = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")}

    # Different user updating an objective FactClaim via supersedes_source_id -> update_prior.
    other_user = _AUTHOR.model_copy(update={"principal_id": "user:rafi"})
    res_sup, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(precision=TimePrecision.UNKNOWN)),
        role_decisions=roles,
        snapshot=snap,
        candidate=_cand_admission(role="user", author=other_user),
        candidate_source=cand_src,
    )
    assert res_sup.disposition == "eligible" and res_sup.history is not None
    assert res_sup.history.action == "update_prior"
    assert res_sup.history.reason == "explicit_source_supersession"
    assert res_sup.history.target_memory_id == "m-prior"

    # Quoted or assistant role can NEVER supersede a stored record even when strictly_after.
    m_dated = _stored_fact(
        "m-dated", valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT)
    )
    snap_dated = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_dated,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    for role in ("quoted", "assistant"):
        res_low, _, _, _ = _eval_direct(
            outcome=_cand_fact_outcome(
                valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)
            ),
            role_decisions=roles,
            snapshot=snap_dated,
            candidate=_cand_admission(role=role, author=None),
        )
        assert res_low.disposition == "eligible" and res_low.history is not None
        assert res_low.history.action == "disputed_record"
        assert res_low.history.reason == "role_cannot_supersede_prior"


def test_step2b_personal_record_requires_trusted_prior_authorship():
    # Stored Preference whose SourceItem.provenance misleadingly claims user:maya.
    misleading_src = _stored_source("src-1", digest="1" * 64).model_copy(
        update={
            "provenance": Provenance(
                kind="conversation_turn",
                actor_id=_AUTHOR.principal_id,
                source_system="registered:chat",
            )
        }
    )
    misleading_src2 = _stored_source("src-2", digest="2" * 64).model_copy(
        update={
            "provenance": Provenance(
                kind="conversation_turn",
                actor_id=_AUTHOR.principal_id,
                source_system="registered:chat",
            )
        }
    )
    stored_pref = MemoryRecord(
        memory_id="mem-pref-1",
        record_type=RecordType.PREFERENCE.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "holder_ref": {"kind": "entity_reference", "entity_id": "ent-maya"},
            "target": {
                "role": "topic",
                "value": {"kind": "entity_reference", "entity_id": "ent-export"},
            },
            "preferred_value": {"kind": "literal", "value": "CSV"},
            "source_wording": "Maya prefers CSV",
            "persistence": "ongoing",
        },
        source_refs=(
            EvidenceRef(source_id="src-1", locator=_LOC),
            EvidenceRef(source_id="src-2", locator=_LOC),
        ),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    cand_pref = PreferencePayload(
        holder_ref=HolderReference(kind="entity_mention", text="Maya"),
        target=NamedArgument(role="topic", value=EntityMentionValue(text="export")),
        preferred_value=LiteralValue(value="JSON"),
        source_wording="Maya prefers JSON",
        persistence=PreferencePersistence.ONGOING,
    )
    outcome = CandidateOutcome(
        "c-pref",
        "eligible",
        "ok",
        RecordType.PREFERENCE,
        cand_pref,
        valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT),
    )
    roles = {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-export")}
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_pref,),
        sources=(misleading_src, misleading_src2),
    )

    # 1. No PriorRecordAuthorship configured -> disputed_record despite misleading provenance.
    res_none, _, _, _ = _eval_direct(outcome=outcome, role_decisions=roles, snapshot=snap)
    assert res_none.history is not None and res_none.history.action == "disputed_record"

    # 2. Wrong source_digest / wrong locator / partial multi-source verification -> disputed_record.
    wrong_loc = Locator(kind="utf8_byte_range", coordinates={"byte_start": 50, "byte_end": 60})

    class _StubPriorAuth:
        def __init__(self, fn):
            self.fn = fn

        def verify_record_authorship(
            self, caller, target, record, evidence, source_digest, *, timeout
        ):
            return self.fn(target, record, evidence, source_digest)

    bad_cases = [
        # Wrong digest bound in AuthorshipKey
        lambda t, r, ev, d: AuthorshipDecision(
            AuthorshipKey(t.scope_id, ev.source_id, "0" * 64, ev.locator, "v1"),
            "user",
            "pa:v1",
            _AUTHOR,
            "chat",
            "t1",
        ),
        # Wrong locator bound in AuthorshipKey
        lambda t, r, ev, d: AuthorshipDecision(
            AuthorshipKey(t.scope_id, ev.source_id, d, wrong_loc, "v1"),
            "user",
            "pa:v1",
            _AUTHOR,
            "chat",
            "t1",
        ),
        # Multi-source: src-1 verified for Maya, src-2 belongs to another user
        lambda t, r, ev, d: AuthorshipDecision(
            AuthorshipKey(t.scope_id, ev.source_id, d, ev.locator, "v1"),
            "user",
            "pa:v1",
            _AUTHOR
            if ev.source_id == "src-1"
            else _AUTHOR.model_copy(update={"principal_id": "user:other"}),
            "chat",
            "t1",
        ),
    ]
    for fn in bad_cases:
        res_bad, _, _, _ = _eval_direct(
            outcome=outcome,
            role_decisions=roles,
            snapshot=snap,
            prior_authorship=_StubPriorAuth(fn),
        )
        assert res_bad.history is not None and res_bad.history.action == "disputed_record"

    # 3. ALL supporting EvidenceRefs verified (scope, source_id, digest, locator) -> update_prior.
    observed = []
    good_auth = _StubPriorAuth(
        lambda t, r, ev, d: AuthorshipDecision(
            AuthorshipKey(t.scope_id, ev.source_id, d, ev.locator, "m7-utf8-evidence.v1"),
            "user",
            f"pa:{ev.source_id}:v1",
            _AUTHOR,
            "registered:chat",
            "t1",
        )
    )
    res_ok, _, _, _ = _eval_direct(
        outcome=outcome,
        role_decisions=roles,
        snapshot=snap,
        prior_authorship=good_auth,
        observed_prior_auth=observed,
    )
    assert res_ok.disposition == "eligible" and res_ok.history is not None
    assert res_ok.history.action == "update_prior"
    assert res_ok.history.target_memory_id == "mem-pref-1"
    assert len(observed) == 2


# ---------------------------------------------------------------------------
# 4. Multi-valued vs single-valued, PROPOSE_NEW value, world_mode, registry_version_stale
# ---------------------------------------------------------------------------


def test_step2b_multi_valued_coexistence_single_valued_propose_new_and_world_mode():
    # Multi-valued USES (single_valued=False): Atlas uses Flask + Atlas uses PostgreSQL coexist.
    m_flask = _stored_fact(
        "m-flask",
        predicate="USES",
        object_id="ent-flask",
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    snap_mv = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_flask,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    res_pg, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            predicate="USES",
            object_text="PostgreSQL",
            valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        ),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-pg")},
        snapshot=snap_mv,
        registry=DEFAULT_RELATION_REGISTRY,
    )
    assert res_pg.history is not None and res_pg.history.action == "new_record"

    # Opposing polarity on the same multi-valued assertion -> disputed_record.
    res_neg, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            predicate="USES",
            object_text="Flask",
            polarity="negative",
            valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        ),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-flask")},
        snapshot=snap_mv,
        registry=DEFAULT_RELATION_REGISTRY,
    )
    assert res_neg.history is not None and res_neg.history.action == "disputed_record"

    # Single-valued PRIMARY_LANG with PROPOSE_NEW object on matched subject -> update_prior!
    m_py = _stored_fact(
        "m-py",
        predicate="PRIMARY_LANG",
        object_id="ent-python",
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    snap_sv = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_py,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    res_new_val, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            predicate="PRIMARY_LANG",
            object_text="Zig",
            valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT),
        ),
        role_decisions={
            0: _dec(0, "ent-atlas"),
            1: _dec(1, None, wording="Zig", outcome=IdentityOutcome.PROPOSE_NEW),
        },
        snapshot=snap_sv,
    )
    assert res_new_val.history is not None and res_new_val.history.action == "update_prior"
    assert res_new_val.history.target_memory_id == "m-py"

    # Conditional/hypothetical claim never overwrites or disputes an actual_world claim.
    res_hyp, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            predicate="PRIMARY_LANG",
            object_text="Rust",
            world_mode="hypothetical",
            valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT),
        ),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=snap_sv,
    )
    assert res_hyp.history is not None and res_hyp.history.action == "new_record"


def test_step2b_stale_registry_version_holds_before_step1_revalidation(pipeline):
    # Extractor ran under DEFAULT_RELATION_REGISTRY ("1.0.0"), while AdmissionService has
    # bumped active registry ("1.1.0") -> must fail closed with registry_version_stale.
    scenario, reviews = _matched_scenario(pipeline[0])
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(),
        sources=(_stored_source(scenario.receipt.source_id, digest="9" * 64),),
    )
    result = scenario.run(
        review_mentions=reviews,
        snapshot_catalog=_StubSnapshotCatalog(snapshot),
        relation_registry=_SINGLE_VALUED_REGISTRY,
    )
    assert result.status == "hold" and result.reason == "registry_version_stale"
    assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION


# ---------------------------------------------------------------------------
# 5. Distinct events, UNKNOWN-time event hold, and compatible EXTENDS
# ---------------------------------------------------------------------------


def test_step2b_distinct_events_unknown_event_hold_and_compatible_extends():
    stored_ev = MemoryRecord(
        memory_id="mem-ev-1",
        record_type=RecordType.EVENT.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "event_kind": "MONEY_TRANSFER",
            "participants": [
                {"role": "actor", "value": {"kind": "entity_reference", "entity_id": "ent-maya"}}
            ],
            "occurrence_time": {
                "start": _T1.isoformat(),
                "end": None,
                "precision": "exact",
            },
        },
        source_refs=(EvidenceRef(source_id="src-1", locator=_LOC),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    snap_ev = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_ev,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    roles_ev = {0: _dec(0, "ent-maya")}

    # Different known occurrence_time -> distinct new_record.
    ev_diff_time = EventPayload(
        event_kind="MONEY_TRANSFER",
        participants=(EventParticipant(role="actor", value=EntityMentionValue(text="Maya")),),
        occurrence_time=ValidTime(start=_T3, precision=TimePrecision.EXACT),
    )
    res_diff, _, _, _ = _eval_direct(
        outcome=CandidateOutcome("e-2", "eligible", "ok", RecordType.EVENT, ev_diff_time),
        role_decisions=roles_ev,
        snapshot=snap_ev,
    )
    assert res_diff.history is not None and res_diff.history.action == "new_record"

    # UNKNOWN occurrence_time against existing same-(kind, participants) -> ambiguous_event_time.
    ev_unknown = EventPayload(
        event_kind="MONEY_TRANSFER",
        participants=(EventParticipant(role="actor", value=EntityMentionValue(text="Maya")),),
        occurrence_time=ValidTime(precision=TimePrecision.UNKNOWN),
    )
    res_unk, _, _, _ = _eval_direct(
        outcome=CandidateOutcome("e-unk", "eligible", "ok", RecordType.EVENT, ev_unknown),
        role_decisions=roles_ev,
        snapshot=snap_ev,
    )
    assert res_unk.disposition == "hold" and res_unk.reason == "ambiguous_event_time"

    # Same occurrence_time adding compatible location -> extend_prior.
    ev_ext = EventPayload(
        event_kind="MONEY_TRANSFER",
        participants=(EventParticipant(role="actor", value=EntityMentionValue(text="Maya")),),
        occurrence_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        location=EntityMentionValue(text="Dhaka"),
    )
    res_ext, _, _, _ = _eval_direct(
        outcome=CandidateOutcome("e-ext", "eligible", "ok", RecordType.EVENT, ev_ext),
        role_decisions={0: _dec(0, "ent-maya"), 1: _dec(1, "ent-dhaka")},
        snapshot=snap_ev,
    )
    assert res_ext.history is not None and res_ext.history.action == "extend_prior"
    assert res_ext.history.target_memory_id == "mem-ev-1"

    # FactClaim EXTENDS: adding qualifier extends; dropping prior qualifier does NOT extend.
    m_with_q = _stored_fact(
        "m-q",
        object_id="ent-python",
        qualifiers=[
            {
                "kind": "extra_detail",
                "property": "context",
                "value": {"kind": "literal", "value": "backend"},
                "original_text": "backend",
            }
        ],
    )
    snap_q = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_with_q,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    res_add_q, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            object_text="Python",
            qualifiers=[
                {
                    "kind": "extra_detail",
                    "property": "context",
                    "value": {"kind": "literal", "value": "backend"},
                    "original_text": "backend",
                },
                {
                    "kind": "extra_detail",
                    "property": "context",
                    "value": {"kind": "literal", "value": "prod"},
                    "original_text": "prod",
                },
            ],
        ),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")},
        snapshot=snap_q,
    )
    assert res_add_q.history is not None and res_add_q.history.action == "extend_prior"

    res_drop_q, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(object_text="Python"),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")},
        snapshot=snap_q,
    )
    assert res_drop_q.history is not None and res_drop_q.history.action != "extend_prior"


# ---------------------------------------------------------------------------
# 6. Intra-batch siblings, input-order permutation, and dependency propagation
# ---------------------------------------------------------------------------


def test_step2b_intra_batch_duplicates_conflicts_link_preservation_and_order_permutation():
    o_2024 = _cand_fact_outcome(
        "c-2024",
        object_text="Python",
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    o_2026 = _cand_fact_outcome(
        "c-2026",
        object_text="Rust",
        valid_time=ValidTime(start=_T5, precision=TimePrecision.EXACT),
    )
    o_dup = _cand_fact_outcome(
        "c-dup",
        object_text="Python",
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    o_overlap = _cand_fact_outcome(
        "c-overlap",
        object_text="Go",
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    r_py = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")}
    r_rs = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")}
    r_go = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-go")}

    c_2024 = canonicalize_candidate(
        o_2024,
        r_py,
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_2026 = canonicalize_candidate(
        o_2026,
        r_rs,
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_dup = canonicalize_candidate(
        o_dup,
        r_py,
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_overlap = canonicalize_candidate(
        o_overlap,
        r_go,
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_2024 and c_2026 and c_dup and c_overlap

    # 1. Input-order permutation: (c-2024, c-2026) and (c-2026, c-2024) yield IDENTICAL decisions.
    d_2024 = _cand_admission("c-2024")
    d_2026 = _cand_admission("c-2026")
    canon_map = {("ext-1", "c-2024"): c_2024, ("ext-1", "c-2026"): c_2026}

    fwd = {d.candidate_id: d for d in resolve_intra_batch_siblings((d_2024, d_2026), canon_map)}
    rev = {d.candidate_id: d for d in resolve_intra_batch_siblings((d_2026, d_2024), canon_map)}
    assert fwd["c-2024"].disposition == rev["c-2024"].disposition == "eligible"
    assert fwd["c-2026"].disposition == rev["c-2026"].disposition == "hold"
    assert fwd["c-2026"].reason == rev["c-2026"].reason == "intra_batch_ordered_update_deferred"

    # 2. Exact intra-batch duplicate holds second sibling.
    d_dup = _cand_admission("c-dup")
    dup_res = {
        d.candidate_id: d
        for d in resolve_intra_batch_siblings(
            (d_2024, d_dup), {("ext-1", "c-2024"): c_2024, ("ext-1", "c-dup"): c_dup}
        )
    }
    assert dup_res["c-2024"].disposition == "eligible"
    assert (
        dup_res["c-dup"].disposition == "hold"
        and dup_res["c-dup"].reason == "intra_batch_duplicate"
    )

    # 3. Overlapping conflicting siblings both hold.
    d_ov = _cand_admission("c-overlap")
    ov_res = {
        d.candidate_id: d
        for d in resolve_intra_batch_siblings(
            (d_2024, d_ov), {("ext-1", "c-2024"): c_2024, ("ext-1", "c-overlap"): c_overlap}
        )
    }
    assert (
        ov_res["c-2024"].disposition == "hold" and ov_res["c-2024"].reason == "intra_batch_conflict"
    )
    assert (
        ov_res["c-overlap"].disposition == "hold"
        and ov_res["c-overlap"].reason == "intra_batch_conflict"
    )

    # 4. link_evidence sibling is preserved when a diverging sibling conflicts.
    d_linked = replace(
        d_2024,
        history=_eval_direct(
            outcome=o_2024,
            role_decisions=r_py,
            snapshot=SemanticSnapshot(
                target=_TARGET,
                graph_generation=7,
                records=(
                    _stored_fact(
                        "m-existing",
                        object_id="ent-python",
                        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
                    ),
                ),
                sources=(_stored_source("src-1", digest="1" * 64),),
            ),
        )[0].history,
    )
    link_res = {
        d.candidate_id: d
        for d in resolve_intra_batch_siblings(
            (d_linked, d_ov), {("ext-1", "c-2024"): c_2024, ("ext-1", "c-overlap"): c_overlap}
        )
    }
    assert link_res["c-2024"].disposition == "eligible"
    assert (
        link_res["c-overlap"].disposition == "hold"
        and link_res["c-overlap"].reason == "intra_batch_conflict"
    )


def test_step2b_end_to_end_intra_batch_conflict_propagates_to_dependent_and_filters_read_set(
    pipeline, monkeypatch
):
    from memory_service.core.extraction import service as extraction_service
    from memory_service.core.extraction.support import Support

    monkeypatch.setattr(
        extraction_service,
        "check_support",
        lambda payload, text, **kw: (
            Support(transfer=True) if isinstance(payload, FactClaimPayload) else Support()
        ),
    )

    def proposals(units):
        (u1,) = units
        p_a = _fact_payload("Project Atlas", "Python", "PRIMARY_LANG")
        p_b = _fact_payload("Project Atlas", "Rust", "PRIMARY_LANG")
        p_dep = _fact_payload("Project Atlas", "Python", "USES")
        p_dep["claim_links"] = [{"kind": "reports", "target_claim_id": "c-a"}]
        return (
            _propose("fact_claim", u1.text, p_a, unit_id=u1.unit_id, candidate_id="c-a"),
            _propose("fact_claim", u1.text, p_b, unit_id=u1.unit_id, candidate_id="c-b"),
            _propose("fact_claim", u1.text, p_dep, unit_id=u1.unit_id, candidate_id="c-dep"),
        )

    scenario = _Scenario(
        pipeline[0],
        text="Project Atlas uses Python and Rust as primary language.",
        proposals=proposals,
    )
    atlas = _entry("ent-atlas", "Project Atlas", identifiers=(_ATLAS_ID,))
    python = _entry("ent-python", "Python", identifiers=(_PYTHON_ID,))
    rust = _entry("ent-rust", "Rust", identifiers=(_RUST_ID,))
    catalog = _catalog((atlas, python, rust))

    def _findings(request):
        anchors = {
            "ent-atlas": IdentityAnchor(
                _TARGET,
                "src-a",
                "1" * 64,
                "orig-a",
                request.mention.locator,
                request.mention.selector_version,
            ),
            "ent-python": IdentityAnchor(
                _TARGET,
                "src-p",
                "2" * 64,
                "orig-p",
                request.mention.locator,
                request.mention.selector_version,
            ),
            "ent-rust": IdentityAnchor(
                _TARGET,
                "src-r",
                "3" * 64,
                "orig-r",
                request.mention.locator,
                request.mention.selector_version,
            ),
        }
        return tuple(
            CandidateEvidence(c.entity.entity_id, identifier=anchors[c.entity.entity_id])
            for c in request.candidates
        )

    scenario.resolver = _resolver(
        catalog, evidence_authority=_FixtureAuthority(), reviewer=_Reviewed(_findings)
    )
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence,
        scenario.adapter,
        relation_registry=_SINGLE_VALUED_REGISTRY,
    )

    def reviews(caller, target, mentions, *, timeout):
        id_map = {"Project Atlas": _ATLAS_ID, "Python": _PYTHON_ID, "Rust": _RUST_ID}
        return {
            m.mention_id: MentionReview(
                m.mention_id,
                IdentityAnchor(
                    target, m.source_id, m.source_digest, "orig-cur", m.locator, m.selector_version
                ),
                "test",
                distinct_named_entity=True,
                identifier=id_map[m.wording],
            )
            for m in mentions
        }

    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(),
        sources=(_stored_source(scenario.receipt.source_id, digest="9" * 64),),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snap))
    assert result.status == "hold"
    by_id = {d.candidate_id: d for d in result.decisions}
    assert by_id["c-a"].disposition == "hold" and by_id["c-a"].reason == "intra_batch_conflict"
    assert by_id["c-b"].disposition == "hold" and by_id["c-b"].reason == "intra_batch_conflict"
    assert (
        by_id["c-dep"].disposition == "hold" and by_id["c-dep"].reason == "dependency_target_held"
    )
    assert by_id["c-dep"].history is None
    assert result.read_set is not None
    assert result.read_set.record_versions == ()
    assert result.read_set.conflict_domain_keys == ()


def test_step2b_prior_authorship_recheck_holds_on_drift(pipeline, monkeypatch):
    from memory_service.core.extraction import service as extraction_service
    from memory_service.core.extraction.support import Support

    monkeypatch.setattr(extraction_service, "check_support", lambda *a, **kw: Support())
    # Verify AdmissionService._recheck_prior_authorship holds with prior_authorship_stale
    # if prior authorship changes before AdmissionService.evaluate returns.
    stored_pref = MemoryRecord(
        memory_id="mem-pref-drift",
        record_type=RecordType.PREFERENCE.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "holder_ref": {"kind": "entity_reference", "entity_id": "ent-atlas"},
            "target": {
                "role": "topic",
                "value": {"kind": "entity_reference", "entity_id": "ent-fastapi"},
            },
            "preferred_value": {"kind": "literal", "value": "CSV"},
            "source_wording": "Project Atlas prefers CSV",
            "persistence": "ongoing",
        },
        source_refs=(EvidenceRef(source_id="src-1", locator=_LOC),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )

    def proposals(units):
        (u1,) = units
        return (
            _propose(
                "preference",
                u1.text,
                {
                    "holder_ref": {"kind": "entity_mention", "text": "Project Atlas"},
                    "target": {
                        "role": "topic",
                        "value": {"kind": "entity_mention", "text": "Python"},
                    },
                    "preferred_value": {"kind": "literal", "value": "JSON"},
                    "source_wording": u1.text,
                    "persistence": "ongoing",
                },
                unit_id=u1.unit_id,
                valid_time={"precision": "exact", "start": _T3.isoformat()},
            ),
        )

    scenario, reviews = _matched_scenario(
        pipeline[0], text="Project Atlas prefers JSON for Python.", proposals=proposals
    )
    calls = {"n": 0}

    class _DriftingPriorAuth:
        def verify_record_authorship(
            self, caller, target, record, evidence, source_digest, *, timeout
        ):
            calls["n"] += 1
            ver = "pa:v1" if calls["n"] == 1 else "pa:v2-changed"
            return AuthorshipDecision(
                AuthorshipKey(
                    target.scope_id, evidence.source_id, source_digest, evidence.locator, "v1"
                ),
                "user",
                ver,
                _AUTHOR,
                "registered:chat",
                "t1",
            )

    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_pref,),
        sources=(
            _stored_source(scenario.receipt.source_id, digest="9" * 64),
            _stored_source("src-1", digest="1" * 64),
        ),
    )
    res = scenario.run(
        review_mentions=reviews,
        snapshot_catalog=_StubSnapshotCatalog(snap),
        prior_authorship=_DriftingPriorAuth(),
    )
    assert res.status == "hold" and res.reason == "prior_authorship_stale"
    assert calls["n"] == 2


# ---------------------------------------------------------------------------
# 7. Live Neo4j zero-write verification for Batch 2b
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not (
        os.environ.get("NEO4J_URI")
        and os.environ.get("NEO4J_USERNAME")
        and os.environ.get("NEO4J_PASSWORD")
    ),
    reason="requires the configured local Neo4j environment",
)
def test_live_neo4j_batch2b_updates_and_disputed_leave_graph_unchanged(tmp_path):
    uri = os.environ.get("NEO4J_URI")
    username = os.environ.get("NEO4J_USERNAME")
    password = os.environ.get("NEO4J_PASSWORD")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    assert uri and username and password
    assert is_local_bolt_uri(uri), f"Refusing non-local Neo4j URI: {uri}"

    scope = f"scope:m9-s2b2b-{uuid4().hex}"
    graph_id = f"graph:m9-s2b2b-{uuid4().hex}"
    target = ScopedGraph(scope, graph_id)
    writer = _caller(frozenset({scope}), Operation.MEMORY_WRITE)

    m1_id = f"mem-b2b-1-{uuid4().hex}"
    m2_id = f"mem-b2b-2-{uuid4().hex}"
    s1_id = f"src-b2b-1-{uuid4().hex}"
    s2_id = f"src-b2b-2-{uuid4().hex}"

    intake_id = None

    with GraphDatabase.driver(uri, auth=(username, password)) as driver:

        def db_inventory():
            with driver.session(database=database) as s:
                labels = s.run("MATCH (n) RETURN labels(n) AS l, count(n) AS c ORDER BY l").data()
                rels = s.run("MATCH ()-[r]->() RETURN count(r) AS c").single()["c"]
                return ([(tuple(row["l"]), row["c"]) for row in labels], rels)

        try:
            repository = Neo4jIntakeRepository(driver, database=database)
            store = ContentAddressedFileStore(
                tmp_path / "source-store", repository_root=Path(__file__).parents[3]
            )
            intake = SourceIntakeService(store, repository)

            receipt = intake.accept(
                caller=writer,
                scope_id=scope,
                idempotency_key=f"m9-b2b-{uuid4().hex}",
                stream=BytesIO(_turn(_FACT, speaker="Maya")),
                declared_media_type="application/jsonl",
                source_metadata={"filename": "b2b.jsonl"},
                provenance=Provenance(
                    kind="conversation_turn",
                    actor_id=writer.principal.principal_id,
                    turn_id="b2b-turn-1",
                    source_system="registered:live-b2b",
                ),
            )
            intake_id = receipt.intake_id

            m1 = _stored_fact(
                m1_id,
                predicate="USES",
                object_id="ent-fastapi",
                source_ids=(s1_id,),
                valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
            ).model_copy(update={"scope_id": scope})
            m2 = _stored_fact(
                m2_id,
                predicate="USES",
                object_id="ent-fastapi",
                source_ids=(s2_id,),
                valid_time=ValidTime(start=_T2, precision=TimePrecision.EXACT),
                polarity="negative",
            ).model_copy(update={"scope_id": scope})

            with driver.session(database=database) as session:
                session.run(
                    "CREATE (g:MemoryGraph) SET g = $props",
                    props=memory_graph_properties(
                        MemoryGraphNode(
                            graph_id=graph_id,
                            scope_id=scope,
                            topic_key="m9-s2b2b",
                            directory_generation=7,
                            lifecycle_state=LifecycleState.ACTIVE,
                        )
                    ),
                ).consume()
                for src_obj in (
                    _stored_source(s1_id, scope_id=scope, digest="1" * 64),
                    _stored_source(s2_id, scope_id=scope, digest="2" * 64),
                ):
                    session.run(
                        "CREATE (s:SourceItem) SET s = $props",
                        props=source_item_properties(src_obj),
                    ).consume()
                for rec_obj in (m1, m2):
                    session.run(
                        "CREATE (m:MemoryRecord) SET m = $props",
                        props=memory_record_properties(rec_obj, graph_id=graph_id),
                    ).consume()
                link = MemoryHistoryLink(
                    link_kind=HistoryLinkKind.UPDATES,
                    graph_id=graph_id,
                    scope_id=scope,
                    prior_memory_id=m1_id,
                    newer_memory_id=m2_id,
                )
                _, link_props = memory_history_link_properties(
                    link,
                    prior_record=m1,
                    newer_record=m2,
                    prior_graph_id=graph_id,
                    newer_graph_id=graph_id,
                )
                session.run(
                    """
                    MATCH (p:MemoryRecord {memory_id: $p, scope_id: $scope, graph_id: $graph})
                    MATCH (n:MemoryRecord {memory_id: $n, scope_id: $scope, graph_id: $graph})
                    CREATE (p)-[r:UPDATES]->(n)
                    SET r = $props
                    """,
                    p=m1_id,
                    n=m2_id,
                    scope=scope,
                    graph=graph_id,
                    props=link_props,
                ).consume()

            post_setup_baseline = db_inventory()

            # Build M8 resolver matching Project Atlas -> ent-atlas and Python -> ent-fastapi.
            atlas = _entry("ent-atlas", "Project Atlas", target=target, identifiers=(_ATLAS_ID,))
            python = _entry("ent-fastapi", "Python", target=target, identifiers=(_PYTHON_ID,))
            m8_cat = _catalog((atlas, python), generation=7)

            def _findings(request):
                anchors = {
                    "ent-atlas": IdentityAnchor(
                        target,
                        s1_id,
                        "1" * 64,
                        "orig-1",
                        request.mention.locator,
                        request.mention.selector_version,
                    ),
                    "ent-fastapi": IdentityAnchor(
                        target,
                        s2_id,
                        "2" * 64,
                        "orig-2",
                        request.mention.locator,
                        request.mention.selector_version,
                    ),
                }
                return tuple(
                    CandidateEvidence(c.entity.entity_id, identifier=anchors[c.entity.entity_id])
                    for c in request.candidates
                )

            resolver = _resolver(
                m8_cat, evidence_authority=_FixtureAuthority(), reviewer=_Reviewed(_findings)
            )

            def live_reviews(caller, req_target, mentions, *, timeout):
                return {
                    item.mention_id: MentionReview(
                        item.mention_id,
                        IdentityAnchor(
                            req_target,
                            item.source_id,
                            item.source_digest,
                            "live-b2b-orig",
                            item.locator,
                            item.selector_version,
                        ),
                        "test",
                        distinct_named_entity=True,
                        identifier=_ATLAS_ID if item.wording == "Project Atlas" else _PYTHON_ID,
                    )
                    for item in mentions
                }

            def fact_proposals(units):
                (unit,) = units
                return (_propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id),)

            adapter = _Adapter(fact_proposals)
            parser = ParserService(intake, build_default_registry())
            extractor = ExtractionService(EvidenceVerificationService(intake, parser), adapter)
            catalog = Neo4jSemanticSnapshotCatalog(driver, database=database)

            service = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=lambda c, t, op, p, *, timeout: c.access.model_copy(
                    update={"operation": op}
                ),
                lifecycle=lambda c, t, subj, *, timeout: LifecycleDecision(
                    t, subj, "live-b2b:v1", "complete", LifecycleState.ACTIVE, True, True, False
                ),
                authorship=lambda c, k, *, timeout: AuthorshipDecision(
                    k, "user", "live-b2b:v1", writer.principal, "registered:live-b2b", "b2b-turn-1"
                ),
                review_mentions=live_reviews,
                snapshot_catalog=catalog,
                utcnow=lambda: _NOW,
            )
            res = service.evaluate(caller=writer, target=target, intake_id=intake_id)
            assert res.status == "eligible"
            (dec,) = res.decisions
            assert dec.history is not None
            assert dec.history.action == "disputed_record"
            assert dec.history.conflict_memory_ids == (m2_id,)
            assert res.read_set is not None
            assert (m2_id, record_version_digest(m2)) in res.read_set.record_versions
            assert repository.get_receipt(intake_id).status == IntakeState.RECEIVED
            # Confirm zero M9 writes to Neo4j.
            assert db_inventory() == post_setup_baseline
        finally:
            # Targeted cleanup retaining PayloadLifecycleGuard.
            driver.execute_query(
                "MATCH (n:MemoryRecord {scope_id: $scope, graph_id: $graph}) DETACH DELETE n",
                scope=scope,
                graph=graph_id,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:SourceItem {scope_id: $scope}) DETACH DELETE n",
                scope=scope,
                database_=database,
            )
            if intake_id:
                driver.execute_query(
                    "MATCH (n:IntakeReceipt {intake_id: $iid}) DETACH DELETE n",
                    iid=intake_id,
                    database_=database,
                )
            driver.execute_query(
                "MATCH (n:MemoryGraph {graph_id: $graph, scope_id: $scope}) DETACH DELETE n",
                graph=graph_id,
                scope=scope,
                database_=database,
            )


def test_step2b_event_extends_with_resolved_entity_location_and_new_attribute():
    stored_ev = MemoryRecord(
        memory_id="mem-ev-loc",
        record_type=RecordType.EVENT.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "event_kind": "MONEY_TRANSFER",
            "participants": [
                {"role": "actor", "value": {"kind": "entity_reference", "entity_id": "ent-maya"}}
            ],
            "occurrence_time": {"start": _T1.isoformat(), "end": None, "precision": "exact"},
            "location": {
                "kind": "entity_reference",
                "entity_id": "ent-dhaka",
                "display_text": "Dhaka",
            },
        },
        source_refs=(EvidenceRef(source_id="src-1", locator=_LOC),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_ev,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    from memory_service.core.record_schemas import Qualifier

    cand_ev = EventPayload(
        event_kind="MONEY_TRANSFER",
        participants=(EventParticipant(role="actor", value=EntityMentionValue(text="Maya")),),
        occurrence_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        location=EntityMentionValue(text="Dhaka"),
        attributes=(
            Qualifier(
                kind="extra_detail",
                property="channel",
                value=LiteralValue(value="bank"),
                original_text="bank",
            ),
        ),
    )
    res, _, _, _ = _eval_direct(
        outcome=CandidateOutcome("e-loc-ext", "eligible", "ok", RecordType.EVENT, cand_ev),
        role_decisions={0: _dec(0, "ent-maya"), 1: _dec(1, "ent-dhaka")},
        snapshot=snap,
    )
    assert res.disposition == "eligible" and res.history is not None
    assert res.history.action == "extend_prior"
    assert res.history.target_memory_id == "mem-ev-loc"


def test_step2b_extends_enforces_personal_authorship_and_source_role_guards():
    from memory_service.core.record_schemas import GoalOrPlanPayload, PlanStatus

    stored_goal = MemoryRecord(
        memory_id="mem-goal-1",
        record_type=RecordType.GOAL_OR_PLAN.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "owner_ref": {"kind": "entity_reference", "entity_id": "ent-maya"},
            "action": "migrate",
            "target": {"kind": "entity_reference", "entity_id": "ent-atlas"},
            "status": "intended",
        },
        source_refs=(EvidenceRef(source_id="src-1", locator=_LOC),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    cand_goal = GoalOrPlanPayload(
        owner_ref=HolderReference(kind="entity_mention", text="Maya"),
        action="migrate",
        target=EntityMentionValue(text="Atlas"),
        status=PlanStatus.INTENDED,
        blocker="waiting on budget",
    )
    outcome = CandidateOutcome(
        "c-goal",
        "eligible",
        "ok",
        RecordType.GOAL_OR_PLAN,
        cand_goal,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
    )
    roles = {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-atlas")}
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_goal,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )

    class _MayaOnlyAuth:
        def verify_record_authorship(
            self, caller, target, record, evidence, source_digest, *, timeout
        ):
            return AuthorshipDecision(
                AuthorshipKey(
                    target.scope_id, evidence.source_id, source_digest, evidence.locator, "v1"
                ),
                "user",
                "pa:v1",
                _AUTHOR,
                "chat",
                "t1",
            )

    # Another user trying to extend Maya's goal -> disputed_record (never extend_prior).
    other_user = _AUTHOR.model_copy(update={"principal_id": "user:rafi"})
    res_other, _, _, _ = _eval_direct(
        outcome=outcome,
        role_decisions=roles,
        snapshot=snap,
        candidate=_cand_admission(role="user", author=other_user),
        prior_authorship=_MayaOnlyAuth(),
    )
    assert res_other.history is not None and res_other.history.action == "disputed_record"
    assert res_other.history.reason == "prior_personal_authorship_unverified"

    # Verified same user (Maya) extending her own goal -> extend_prior.
    res_maya, _, _, _ = _eval_direct(
        outcome=outcome,
        role_decisions=roles,
        snapshot=snap,
        candidate=_cand_admission(role="user", author=_AUTHOR),
        prior_authorship=_MayaOnlyAuth(),
    )
    assert res_maya.history is not None and res_maya.history.action == "extend_prior"
    assert res_maya.history.target_memory_id == "mem-goal-1"

    # Quoted/assistant adding a qualifier to an objective FactClaim -> disputed_record.
    m_obj = _stored_fact("m-obj", object_id="ent-python")
    snap_obj = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_obj,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    for role in ("quoted", "assistant"):
        res_q, _, _, _ = _eval_direct(
            outcome=_cand_fact_outcome(
                object_text="Python",
                qualifiers=[
                    {
                        "kind": "extra_detail",
                        "property": "context",
                        "value": {"kind": "literal", "value": "prod"},
                        "original_text": "prod",
                    }
                ],
            ),
            role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")},
            snapshot=snap_obj,
            candidate=_cand_admission(role=role, author=None),
        )
        assert res_q.history is not None and res_q.history.action == "disputed_record"
        assert res_q.history.reason == "role_cannot_extend_prior"


def test_step2b_truth_scope_qualifier_addition_is_not_compatible_extends():
    m_base = _stored_fact("m-base", object_id="ent-python")
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_base,),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    roles = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")}

    # Adding a restricting truth_scope qualifier changes truth conditions -> NOT extend_prior.
    res_ts, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            object_text="Python",
            qualifiers=[
                {
                    "kind": "truth_scope",
                    "property": "context",
                    "value": {"kind": "literal", "value": "staging only"},
                    "original_text": "staging only",
                }
            ],
        ),
        role_decisions=roles,
        snapshot=snap,
    )
    assert res_ts.history is not None and res_ts.history.action != "extend_prior"

    # Adding an extra_detail qualifier remains extend_prior.
    res_ed, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(
            object_text="Python",
            qualifiers=[
                {
                    "kind": "extra_detail",
                    "property": "context",
                    "value": {"kind": "literal", "value": "backend"},
                    "original_text": "backend",
                }
            ],
        ),
        role_decisions=roles,
        snapshot=snap,
    )
    assert res_ed.history is not None and res_ed.history.action == "extend_prior"


def test_step2b_multi_hop_non_domain_history_cycle_holds():
    # m1 (in domain) -> x1 (other domain) -> x2 (other domain) -> m1 must hold history_chain_cycle.
    m1 = _stored_fact("m1", subject_id="ent-atlas", object_id="ent-python", source_ids=("src-1",))
    x1 = _stored_fact("x1", subject_id="ent-other-1", object_id="ent-go", source_ids=("src-1",))
    x2 = _stored_fact("x2", subject_id="ent-other-2", object_id="ent-go", source_ids=("src-1",))
    snap = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, x1, x2),
        history_edges=(
            HistoryEdge(HistoryLinkKind.UPDATES, "m1", "x1"),
            HistoryEdge(HistoryLinkKind.UPDATES, "x1", "x2"),
            HistoryEdge(HistoryLinkKind.UPDATES, "x2", "m1"),
        ),
        sources=(_stored_source("src-1", digest="1" * 64),),
    )
    res, _, _, _ = _eval_direct(
        outcome=_cand_fact_outcome(valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)),
        role_decisions={0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        snapshot=snap,
    )
    assert res.disposition == "hold" and res.reason == "history_chain_cycle"


def test_step2b_custom_source_role_intra_batch_unknown_event_and_link_asymmetry():
    # 1. Single-valued relation with custom source_role="project" (not "subject").
    custom_reg = RelationRegistrySnapshot(
        registry_version="1.2.0",
        relations=(
            RelationDefinition(
                predicate_id="rel:lead_lang",
                canonical_name="LEAD_LANG",
                definition="Lead language for a project.",
                source_role="project",
                target_role="language",
                allowed_source_families=(EndpointFamily.ENTITY,),
                allowed_target_families=(EndpointFamily.ENTITY,),
                single_valued=True,
                temporal_behavior=TemporalBehavior.VALID_TIME,
                positive_examples=("Atlas uses Python.",),
                counterexamples=("Atlas compares Python.",),
                decision_reference="test-only custom source_role",
            ),
        ),
    )
    p_custom = FactClaimPayload.model_validate(
        {
            "proposition": {
                "kind": "nary_relation",
                "predicate_text": "LEAD_LANG",
                "arguments": [
                    {"role": "language", "value": {"kind": "entity_mention", "text": "Rust"}},
                    {"role": "project", "value": {"kind": "entity_mention", "text": "Atlas"}},
                    {"role": "component", "value": {"kind": "literal", "value": "core"}},
                ],
            },
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "source", "source_id": "src-cand"},
                    "factuality_degree": "certain",
                    "polarity": "positive",
                }
            ],
            "world_mode": "actual_world",
            "discourse_act": "assertion",
        }
    )
    c_custom = canonicalize_candidate(
        CandidateOutcome("c-cust", "eligible", "ok", RecordType.FACT_CLAIM, p_custom),
        {
            0: _dec(0, None, wording="Rust", outcome=IdentityOutcome.PROPOSE_NEW),
            1: _dec(1, "ent-atlas", wording="Atlas"),
        },
        relation_registry=custom_reg,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_custom is not None
    assert c_custom.domain_has_propose_new is False and c_custom.value_has_propose_new is True

    # 2. Intra-batch dated EventPayload + UNKNOWN-time EventPayload -> UNKNOWN one holds.
    ev_dated = EventPayload(
        event_kind="MONEY_TRANSFER",
        participants=(EventParticipant(role="actor", value=EntityMentionValue(text="Maya")),),
        occurrence_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
    )
    ev_unk = EventPayload(
        event_kind="MONEY_TRANSFER",
        participants=(EventParticipant(role="actor", value=EntityMentionValue(text="Maya")),),
        occurrence_time=ValidTime(precision=TimePrecision.UNKNOWN),
    )
    c_ev_d = canonicalize_candidate(
        CandidateOutcome("e-d", "eligible", "ok", RecordType.EVENT, ev_dated),
        {0: _dec(0, "ent-maya")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_ev_u = canonicalize_candidate(
        CandidateOutcome("e-u", "eligible", "ok", RecordType.EVENT, ev_unk),
        {0: _dec(0, "ent-maya")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_ev_d and c_ev_u
    ev_batch = {
        d.candidate_id: d
        for d in resolve_intra_batch_siblings(
            (_cand_admission("e-d"), _cand_admission("e-u")),
            {("ext-1", "e-d"): c_ev_d, ("ext-1", "e-u"): c_ev_u},
        )
    }
    assert ev_batch["e-d"].disposition == "eligible"
    assert (
        ev_batch["e-u"].disposition == "hold" and ev_batch["e-u"].reason == "ambiguous_event_time"
    )

    # 3. 1 link_evidence sibling + 2 ordered non-linked siblings -> both non-linked hold.
    c1 = canonicalize_candidate(
        _cand_fact_outcome(
            "c1",
            object_text="Python",
            valid_time=ValidTime(start=_T1, precision=TimePrecision.EXACT),
        ),
        {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-python")},
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c2 = canonicalize_candidate(
        _cand_fact_outcome(
            "c2", object_text="Go", valid_time=ValidTime(start=_T3, precision=TimePrecision.EXACT)
        ),
        {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-go")},
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c3 = canonicalize_candidate(
        _cand_fact_outcome(
            "c3", object_text="Rust", valid_time=ValidTime(start=_T5, precision=TimePrecision.EXACT)
        ),
        {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-rust")},
        relation_registry=_SINGLE_VALUED_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c1 and c2 and c3
    from memory_service.core.admission.contracts import HistoryProposal

    d1 = replace(
        _cand_admission("c1"),
        history=HistoryProposal("link_evidence", "matched", target_memory_id="m-1"),
    )
    d2 = _cand_admission("c2")
    d3 = _cand_admission("c3")
    asym = {
        d.candidate_id: d
        for d in resolve_intra_batch_siblings(
            (d1, d2, d3),
            {("ext-1", "c1"): c1, ("ext-1", "c2"): c2, ("ext-1", "c3"): c3},
        )
    }
    assert asym["c1"].disposition == "eligible"
    assert asym["c2"].disposition == "hold" and asym["c2"].reason == "intra_batch_conflict"
    assert asym["c3"].disposition == "hold" and asym["c3"].reason == "intra_batch_conflict"
