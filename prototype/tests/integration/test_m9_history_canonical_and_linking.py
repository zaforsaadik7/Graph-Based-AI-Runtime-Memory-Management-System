"""Verify M9 Step 2 Batch 2a: M8 role binding, canonicalization, lineage, and LINK_EVIDENCE."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from memory_service.core.admission.contracts import LifecycleDecision
from memory_service.core.admission.history import (
    LineageGroups,
    canonicalize_candidate,
    canonicalize_stored_record,
)
from memory_service.core.admission.snapshot import (
    SemanticSnapshot,
    StoredMention,
    record_version_digest,
)
from memory_service.core.contracts import (
    EvidenceRef,
    InterpretationKind,
    LifecycleState,
    MemoryRecord,
    TimePrecision,
    ValidationState,
    ValidTime,
)
from memory_service.core.entity_resolution.identity_evidence import (
    CandidateEvidence,
    IdentityAnchor,
    MentionReview,
)
from memory_service.core.entity_resolution.models import Identifier, Mention
from memory_service.core.entity_resolution.resolution import IdentityDecision, IdentityOutcome
from memory_service.core.extraction.service import CandidateOutcome
from memory_service.core.record_schemas import (
    CURRENT_RECORD_SCHEMA_VERSION,
    EntityMentionValue,
    EventParticipant,
    EventPayload,
    FactClaimPayload,
    FactualityAssessment,
    FactualityDegree,
    FrameKind,
    GoalOrPlanPayload,
    HolderReference,
    LiteralValue,
    NamedArgument,
    PlanStatus,
    Polarity,
    PreferencePayload,
    PreferencePersistence,
    Qualifier,
    RecordReferenceValue,
    RecordType,
    SemanticFrame,
    WorldMode,
)
from memory_service.core.relation_registry import (
    DEFAULT_EVENT_KIND_REGISTRY,
    DEFAULT_RELATION_REGISTRY,
)

from .test_m7_evidence_verification import _READ, _SCOPE
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import _FACT, _fact_payload, _propose
from .test_m8_candidate_search import _TARGET, _entry
from .test_m8_identity_resolution import (
    _catalog,
    _FixtureAuthority,
    _resolver,
    _Reviewed,
)
from .test_m9_history_snapshot import (
    _REF_REGISTRY,
    _patch_ref_support,
    _ref_scenario,
    _stored_fact_record,
    _stored_source,
    _StubSnapshotCatalog,
)
from .test_m9_preliminary_admission import _NOW, _Scenario

_ATLAS_ID = Identifier("northstar:staff-id", "Project Atlas")
_PYTHON_ID = Identifier("fieldnote:staff-id", "Python")


def _matched_resolver():
    """Build an M8 resolver where 'Project Atlas' and 'Python' MATCH_EXISTING."""
    atlas = _entry("ent-atlas", "Project Atlas", identifiers=(_ATLAS_ID,))
    python = _entry("ent-fastapi", "Python", identifiers=(_PYTHON_ID,))
    catalog = _catalog((atlas, python))
    authority = _FixtureAuthority()

    def _findings(request):
        anchors = {
            "ent-atlas": IdentityAnchor(
                _TARGET,
                "src-dir-atlas",
                "1" * 64,
                "origin-dir-1",
                request.mention.locator,
                request.mention.selector_version,
            ),
            "ent-fastapi": IdentityAnchor(
                _TARGET,
                "src-dir-fastapi",
                "2" * 64,
                "origin-dir-2",
                request.mention.locator,
                request.mention.selector_version,
            ),
        }
        return tuple(
            CandidateEvidence(
                candidate.entity.entity_id,
                identifier=anchors[candidate.entity.entity_id],
            )
            for candidate in request.candidates
        )

    resolver = _resolver(
        catalog,
        evidence_authority=authority,
        reviewer=_Reviewed(_findings),
    )

    def reviews(caller, target, mentions, *, timeout):
        result = {}
        for item in mentions:
            ident = _ATLAS_ID if item.wording == "Project Atlas" else _PYTHON_ID
            result[item.mention_id] = MentionReview(
                item.mention_id,
                IdentityAnchor(
                    target,
                    item.source_id,
                    item.source_digest,
                    "fixture:origin-current",
                    item.locator,
                    item.selector_version,
                ),
                "test",
                distinct_named_entity=True,
                identifier=ident,
            )
        return result

    return resolver, reviews


def _matched_scenario(intake, *, text=_FACT, additional_texts=(), proposals=None):
    """Build a Scenario where both 'Project Atlas' and 'Python' MATCH_EXISTING in M8."""
    kwargs = {"additional_texts": additional_texts}
    if proposals is not None:
        kwargs["proposals"] = proposals
    scenario = _Scenario(intake, text=text, **kwargs)
    scenario.resolver, reviews = _matched_resolver()
    return scenario, reviews


def _stored_atlas_uses_fastapi(
    memory_id: str = "mem-existing-1",
    *,
    source_id: str = "src-existing-1",
    predicate_text: str = "USES",
    interpretation_kind: InterpretationKind = InterpretationKind.DIRECT,
    lifecycle_state: LifecycleState = LifecycleState.ACTIVE,
    validation_state: ValidationState = ValidationState.VALIDATED,
    valid_time: ValidTime | None = None,
) -> MemoryRecord:
    payload = {
        "proposition": {
            "kind": "binary_relation",
            "predicate_text": predicate_text,
            "arguments": [
                {
                    "role": "subject",
                    "value": {
                        "kind": "entity_reference",
                        "entity_id": "ent-atlas",
                        "display_text": "Atlas Legacy",
                    },
                },
                {
                    "role": "object",
                    "value": {
                        "kind": "entity_reference",
                        "entity_id": "ent-fastapi",
                        "display_text": "FastAPI Framework",
                    },
                },
            ],
        },
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "source", "source_id": source_id},
                "factuality_degree": "certain",
                "polarity": "positive",
            }
        ],
        "world_mode": "actual_world",
        "discourse_act": "assertion",
    }
    return MemoryRecord(
        memory_id=memory_id,
        record_type=RecordType.FACT_CLAIM.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=payload,
        source_refs=(EvidenceRef(source_id=source_id),),
        interpretation_kind=interpretation_kind,
        recorded_at=_NOW,
        valid_time=valid_time or ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=validation_state,
        lifecycle_state=lifecycle_state,
        scope_id=_SCOPE,
    )


def test_step2a_match_existing_links_evidence_with_independent_origin(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    candidate_src = _stored_source(scenario.receipt.source_id, digest="9" * 64)
    existing_src = _stored_source("src-existing-1", digest="8" * 64)
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(candidate_src, existing_src),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "link_evidence"
    assert decision.history.target_memory_id == "mem-existing-1"
    assert decision.history.corroboration_kind == "independent_origin"
    assert result.read_set is not None
    assert result.read_set.record_versions == (("mem-existing-1", record_version_digest(stored)),)
    assert len(result.read_set.conflict_domain_keys) == 1


def test_step2a_alias_predicate_matches_canonical_relation_for_link_evidence(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    # Stored record uses approved alias "uses" for canonical "USES" (rel:uses).
    stored_alias = _stored_atlas_uses_fastapi(
        "mem-alias-1", source_id="src-existing-1", predicate_text="uses"
    )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_alias,),
        sources=(
            _stored_source(scenario.receipt.source_id, digest="9" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "link_evidence"
    assert decision.history.target_memory_id == "mem-alias-1"

    # Unapproved phrase "relies on" must NOT match canonical "USES".
    stored_unapproved = _stored_atlas_uses_fastapi(
        "mem-unapproved-1", source_id="src-existing-1", predicate_text="relies on"
    )
    snapshot_unapproved = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored_unapproved,),
        sources=(
            _stored_source(scenario.receipt.source_id, digest="9" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    result_unapproved = scenario.run(
        review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot_unapproved)
    )
    assert result_unapproved.status == "eligible"
    (decision_unapproved,) = result_unapproved.decisions
    assert decision_unapproved.history is not None
    assert decision_unapproved.history.action == "new_record"


@pytest.mark.parametrize("lineage_mode", ["parent_chain", "supersedes_chain"])
def test_step2a_lineage_grouping_marks_same_origin_duplicate(pipeline, lineage_mode):
    scenario, reviews = _matched_scenario(pipeline[0])
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    cand_id = scenario.receipt.source_id
    if lineage_mode == "parent_chain":
        sources = (
            _stored_source("src-root", digest="1" * 64),
            _stored_source(cand_id, digest="2" * 64, parent_source_id="src-root"),
            _stored_source("src-existing-1", digest="3" * 64, parent_source_id="src-root"),
        )
    else:
        sources = (
            _stored_source("src-existing-1", digest="1" * 64),
            _stored_source(cand_id, digest="2" * 64, supersedes_source_id="src-existing-1"),
        )
    snapshot = SemanticSnapshot(
        target=_TARGET, graph_generation=7, records=(stored,), sources=sources
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "link_evidence"
    assert decision.history.corroboration_kind == "same_origin_duplicate"


def test_step2a_identical_bytes_from_distinct_or_unknown_origin_stay_separate_from_lineage(
    pipeline,
):
    scenario, reviews = _matched_scenario(pipeline[0])
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    cand_id = scenario.receipt.source_id
    cand_src = _stored_source(cand_id, digest="7" * 64)
    existing_src = _stored_source("src-existing-1", digest="7" * 64)
    # Matching bytes must NOT union provenance lineage groups or merge unrelated chains.
    child_of_existing = _stored_source(
        "src-child", digest="4" * 64, parent_source_id="src-existing-1"
    )
    stored_from_child = _stored_atlas_uses_fastapi("mem-from-child", source_id="src-child")
    groups = LineageGroups((cand_src, existing_src, child_of_existing), (stored, stored_from_child))
    assert groups.shares_origin(cand_id, stored) is False
    assert groups.shares_origin(cand_id, stored_from_child) is False
    assert groups.find(cand_id) != groups.find("src-child")
    assert groups.shares_content_digest(cand_src, stored) is True
    assert groups.shares_content_digest(cand_src, stored_from_child) is True

    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(cand_src, existing_src),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "link_evidence"
    assert decision.history.corroboration_kind == "identical_bytes_unverified_origin"


def test_step2a_summary_without_proven_lineage_is_not_same_origin_duplicate(pipeline):
    from memory_service.core.admission.contracts import (
        AuthorshipDecision,
        AuthorshipKey,
        CandidateAdmission,
    )
    from memory_service.core.admission.history import match_equivalent_record
    from memory_service.core.contracts import Locator

    # 1. End-to-end: Step 1 holds summary authorship before Step 2 promotion.
    scenario, reviews = _matched_scenario(pipeline[0])
    scenario.author_role = "summary"
    scenario.author = None
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    cand_id = scenario.receipt.source_id
    unlinked_snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(
            _stored_source(cand_id, digest="9" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    e2e_res = scenario.run(
        review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(unlinked_snapshot)
    )
    assert e2e_res.status == "hold"
    assert e2e_res.decisions[0].reason == "source_authorship_unverified"

    # 2. Directly at match_equivalent_record: a summary without proven lineage is labeled
    # summary_unverified_origin (never same_origin_duplicate and never independent_origin),
    # while a summary with proven lineage is labeled same_origin_duplicate.
    class _ActiveChecks:
        def inspect_lifecycle(self, subject):
            return LifecycleDecision(
                _TARGET, subject, "life:v1", "complete", LifecycleState.ACTIVE, True, True, False
            )

    raw_payload = _fact_payload()
    raw_payload["factuality_assessments"][0]["holder_ref"]["source_id"] = cand_id
    payload = FactClaimPayload.model_validate(raw_payload)
    outcome = CandidateOutcome(
        "c-sum",
        "eligible",
        "ok",
        RecordType.FACT_CLAIM,
        payload,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
    )
    key = AuthorshipKey(
        _SCOPE,
        cand_id,
        "9" * 64,
        Locator(kind="utf8_byte_range", coordinates={"byte_start": 0, "byte_end": 10}),
        "m7-utf8-evidence.v1",
    )
    candidate = CandidateAdmission(
        extraction_id="ext-1",
        candidate_id="c-sum",
        disposition="eligible",
        reason="evidence_and_authorship_verified",
        authorship=AuthorshipDecision(key, "summary", "role:v1", None, "summarizer:v1", None),
        identities=("dec-0", "dec-1"),
        graph_generation=7,
    )

    def _dec(idx: int, ent_id: str) -> IdentityDecision:
        m = Mention(f"m-{idx}", "r", "x", cand_id, "9" * 64, "run", "ext-1", "c-sum", None, None)
        return IdentityDecision(
            IdentityOutcome.MATCH_EXISTING, "verified", "op", f"dec-{idx}", m, "v1", "test", ent_id
        )

    role_decisions = {0: _dec(0, "ent-atlas"), 1: _dec(1, "ent-fastapi")}

    unlinked_cand_src = _stored_source(cand_id, digest="9" * 64)
    unlinked_match = match_equivalent_record(
        checks=_ActiveChecks(),
        candidate=candidate,
        outcome=outcome,
        role_decisions=role_decisions,
        candidate_source=unlinked_cand_src,
        snapshot=unlinked_snapshot,
        lineage=LineageGroups(unlinked_snapshot.sources, unlinked_snapshot.records),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
        matched_versions={},
        conflict_domains=set(),
    )
    assert unlinked_match.disposition == "eligible" and unlinked_match.history is not None
    assert unlinked_match.history.action == "link_evidence"
    assert unlinked_match.history.corroboration_kind == "summary_unverified_origin"

    linked_cand_src = _stored_source(cand_id, digest="9" * 64, parent_source_id="src-existing-1")
    linked_snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(linked_cand_src, _stored_source("src-existing-1", digest="8" * 64)),
    )
    linked_match = match_equivalent_record(
        checks=_ActiveChecks(),
        candidate=candidate,
        outcome=outcome,
        role_decisions=role_decisions,
        candidate_source=linked_cand_src,
        snapshot=linked_snapshot,
        lineage=LineageGroups(linked_snapshot.sources, linked_snapshot.records),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
        matched_versions={},
        conflict_domains=set(),
    )
    assert linked_match.disposition == "eligible" and linked_match.history is not None
    assert linked_match.history.action == "link_evidence"
    assert linked_match.history.corroboration_kind == "same_origin_duplicate"


def test_step2a_none_digests_do_not_group_unrelated_sources():
    s1 = _stored_source("src-a", digest=None)
    s2 = _stored_source("src-b", digest=None)
    rec = _stored_fact_record("mem-1", source_id="src-a")
    lineage = LineageGroups((s1, s2), (rec,))
    assert lineage.shares_origin("src-b", rec) is False


def test_step2a_propose_new_never_matches_existing_record(pipeline):
    scenario = _Scenario(pipeline[0], text=_FACT)
    # Even if an existing stored record has unresolved entity_id=None, PROPOSE_NEW must not match.
    unresolved_stored = MemoryRecord(
        memory_id="mem-unresolved-1",
        record_type=RecordType.FACT_CLAIM.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "USES",
                "arguments": [
                    {
                        "role": "subject",
                        "value": {"kind": "entity_mention", "text": "Project Atlas"},
                    },
                    {"role": "object", "value": {"kind": "entity_mention", "text": "FastAPI"}},
                ],
            },
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "source", "source_id": "src-existing-1"},
                    "factuality_degree": "certain",
                    "polarity": "positive",
                }
            ],
            "world_mode": "actual_world",
            "discourse_act": "assertion",
        },
        source_refs=(EvidenceRef(source_id="src-existing-1"),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(unresolved_stored,),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "new_record"
    assert decision.history.reason == "new_entity_candidate"


def test_step2a_derived_existing_record_excluded_from_link_evidence(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    derived = _stored_atlas_uses_fastapi(
        "mem-derived-1",
        source_id="src-existing-1",
        interpretation_kind=InterpretationKind.DERIVED,
    )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(derived,),
        sources=(
            _stored_source(scenario.receipt.source_id, digest="9" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "new_record"


def test_step2a_stored_mentions_mismatch_holds_fail_closed(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        mentions=(StoredMention("mem-existing-1", "ent-contradictory", 0, "Wrong"),),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == "stored_mentions_mismatch"


@pytest.mark.parametrize(
    ("record_kwargs", "lifecycle_override", "expected_reason"),
    [
        (
            {"validation_state": ValidationState.CANDIDATE},
            None,
            "equivalent_record_not_validated",
        ),
        (
            {"lifecycle_state": LifecycleState.DELETE_PENDING},
            (
                "record",
                "mem-existing-1",
                lambda d: LifecycleDecision(
                    d.target,
                    d.subject,
                    d.version,
                    "complete",
                    LifecycleState.DELETE_PENDING,
                    False,
                    False,
                    True,
                ),
            ),
            "equivalent_record_lifecycle_restricted",
        ),
        (
            {"lifecycle_state": LifecycleState.ACTIVE},
            (
                "record",
                "mem-existing-1",
                lambda d: LifecycleDecision(
                    d.target,
                    d.subject,
                    d.version,
                    "unknown",
                    LifecycleState.ACTIVE,
                    True,
                    True,
                    False,
                ),
            ),
            "lifecycle_coverage_incomplete",
        ),
        (
            {"lifecycle_state": LifecycleState.ACTIVE},
            (
                "record",
                "mem-existing-1",
                lambda d: LifecycleDecision(
                    d.target,
                    d.subject,
                    d.version,
                    "complete",
                    LifecycleState.ARCHIVED,
                    True,
                    True,
                    False,
                ),
            ),
            "equivalent_record_lifecycle_mismatch",
        ),
    ],
)
def test_step2a_equivalent_record_lifecycle_and_validation_guards(
    pipeline, record_kwargs, lifecycle_override, expected_reason
):
    scenario, reviews = _matched_scenario(pipeline[0])
    if lifecycle_override is not None:
        kind, item_id, fn = lifecycle_override
        scenario.lifecycle_changes[(kind, item_id)] = fn
    stored = _stored_atlas_uses_fastapi("mem-existing-1", **record_kwargs)
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == expected_reason


def test_step2a_ambiguous_multiple_active_equivalent_records_hold(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    rec_a = _stored_atlas_uses_fastapi("mem-dup-a", source_id="src-existing-1")
    rec_b = _stored_atlas_uses_fastapi("mem-dup-b", source_id="src-existing-1")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(rec_a, rec_b),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == "ambiguous_equivalent_records"


def test_step2a_archived_equivalent_record_does_not_link_evidence(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    scenario.lifecycle_changes[("record", "mem-arch-1")] = lambda d: LifecycleDecision(
        d.target, d.subject, d.version, "complete", LifecycleState.ARCHIVED, True, True, False
    )
    stored = _stored_atlas_uses_fastapi(
        "mem-arch-1", source_id="src-existing-1", lifecycle_state=LifecycleState.ARCHIVED
    )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "new_record"
    assert decision.history.reason == "equivalent_only_archived_record"


def test_step2a_literal_type_tags_and_utc_time_canonicalization():
    def fact_with_literal(val, valid_time):
        payload = FactClaimPayload(
            proposition=SemanticFrame(
                kind=FrameKind.BINARY_RELATION,
                predicate_text="USES",
                arguments=(
                    NamedArgument(
                        role="subject", value=EntityMentionValue(text="A", entity_id="e1")
                    ),
                    NamedArgument(role="object", value=LiteralValue(value=val)),
                ),
            ),
            factuality_assessments=(
                FactualityAssessment(
                    holder_ref=HolderReference(kind="source", source_id="src-1"),
                    factuality_degree=FactualityDegree.CERTAIN,
                    polarity=Polarity.POSITIVE,
                ),
            ),
            world_mode=WorldMode.ACTUAL_WORLD,
        )
        return MemoryRecord(
            memory_id="m",
            record_type=RecordType.FACT_CLAIM.value,
            schema_version=CURRENT_RECORD_SCHEMA_VERSION,
            payload=payload.model_dump(mode="json"),
            source_refs=(EvidenceRef(source_id="src-1"),),
            interpretation_kind=InterpretationKind.DIRECT,
            recorded_at=_NOW,
            valid_time=valid_time,
            validation_state=ValidationState.VALIDATED,
            lifecycle_state=LifecycleState.ACTIVE,
            scope_id=_SCOPE,
        )

    t_utc = ValidTime(start=datetime(2026, 5, 1, 0, 0, tzinfo=UTC), precision=TimePrecision.EXACT)
    t_dhaka = ValidTime(
        start=datetime(2026, 5, 1, 6, 0, tzinfo=timezone(timedelta(hours=6))),
        precision=TimePrecision.EXACT,
    )
    c_int, _ = canonicalize_stored_record(
        fact_with_literal(1, t_utc),
        (),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_int_dhaka, _ = canonicalize_stored_record(
        fact_with_literal(1, t_dhaka),
        (),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_bool, _ = canonicalize_stored_record(
        fact_with_literal(True, t_utc),
        (),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_float, _ = canonicalize_stored_record(
        fact_with_literal(1.0, t_utc),
        (),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_int is not None and c_int_dhaka is not None
    assert c_bool is not None and c_float is not None
    assert c_int.equivalence_key == c_int_dhaka.equivalence_key
    assert len({c_int.equivalence_key, c_bool.equivalence_key, c_float.equivalence_key}) == 3


def test_step2a_repeated_event_roles_disambiguated_by_role_index():
    event = EventPayload(
        event_kind="MEETING",
        participants=(
            EventParticipant(role="attendee", value=EntityMentionValue(text="Maya")),
            EventParticipant(role="attendee", value=EntityMentionValue(text="Rafi")),
        ),
        occurrence_time=ValidTime(
            start=datetime(2026, 5, 1, 10, 0, tzinfo=UTC), precision=TimePrecision.EXACT
        ),
    )
    outcome = CandidateOutcome("ev-1", "eligible", "ok", RecordType.EVENT, event)

    def fake_decision(role_idx: int, entity_id: str) -> IdentityDecision:
        mention = Mention(
            f"m-{role_idx}",
            "attendee",
            "x",
            "src-1",
            "a" * 64,
            "run-1",
            "ext-1",
            "ev-1",
            None,
            None,
        )
        return IdentityDecision(
            IdentityOutcome.MATCH_EXISTING,
            "verified",
            "op",
            f"dec-{role_idx}",
            mention,
            "rev",
            "person",
            entity_id,
        )

    c1 = canonicalize_candidate(
        outcome,
        {0: fake_decision(0, "ent-maya"), 1: fake_decision(1, "ent-rafi")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c2 = canonicalize_candidate(
        outcome,
        {0: fake_decision(0, "ent-maya"), 1: fake_decision(1, "ent-other")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c1 is not None and c2 is not None
    assert c1.equivalence_key != c2.equivalence_key


def test_step2a_lineage_derived_record_missing_first_source_still_unions_remaining():
    s_a = _stored_source("src-a", digest="a" * 64)
    s_b = _stored_source("src-b", digest="b" * 64)
    s_c = _stored_source("src-c", digest="c" * 64)
    upstream = _stored_fact_record("mem-up", source_id="src-c")
    # First ref is absent from snapshot.sources; remaining refs + recursive memory_id still union.
    derived = MemoryRecord(
        memory_id="mem-derived-chain",
        record_type=RecordType.FACT_CLAIM.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=upstream.payload,
        source_refs=(
            EvidenceRef(source_id="src-missing-0"),
            EvidenceRef(source_id="src-a"),
            EvidenceRef(source_id="src-b", memory_id="mem-up"),
        ),
        interpretation_kind=InterpretationKind.DERIVED,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    groups = LineageGroups((s_a, s_b, s_c), (upstream, derived))
    assert groups.find("src-a") == groups.find("src-b") == groups.find("src-c")
    assert groups.shares_origin("src-a", upstream) is True


def test_step2a_malformed_stored_record_fails_closed(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    malformed = MemoryRecord(
        memory_id="mem-malformed",
        record_type=RecordType.FACT_CLAIM.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={"broken": True},
        source_refs=(EvidenceRef(source_id="src-existing-1"),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(malformed,),
        sources=(
            _stored_source(scenario.receipt.source_id, digest="9" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "hold"
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == "stored_record_invalid"


def test_step2a_candidate_source_omitted_from_snapshot_still_detects_matching_bytes(pipeline):
    scenario, reviews = _matched_scenario(pipeline[0])
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    # Omit candidate source from snapshot.sources; existing source shares candidate digest.
    candidate_digest = scenario.intake.read_source(
        caller=_READ, source_id=scenario.receipt.source_id, scope_id=_SCOPE
    ).item.content_digest.value
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(_stored_source("src-existing-1", digest=candidate_digest),),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.history is not None
    assert decision.history.action == "link_evidence"
    assert decision.history.corroboration_kind == "identical_bytes_unverified_origin"


def test_step2a_match_hold_clears_durable_reference_ids(pipeline, monkeypatch):
    _patch_ref_support(monkeypatch)
    ref_target = _stored_fact_record("mem-ref-target", source_id="src-ref")
    resolver, reviews = _matched_resolver()
    scenario = _ref_scenario(pipeline[0], "mem-ref-target")
    scenario.resolver = resolver
    # _ref_scenario already sets _REF_REGISTRY on scenario.extractor.
    cites_payload = {
        "proposition": {
            "kind": "binary_relation",
            "predicate_text": "CITES_RECORD",
            "arguments": [
                {
                    "role": "subject",
                    "value": {
                        "kind": "entity_reference",
                        "entity_id": "ent-atlas",
                        "display_text": "Project Atlas",
                    },
                },
                {
                    "role": "object",
                    "value": {"kind": "record_reference", "record_id": "mem-ref-target"},
                },
            ],
        },
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "source", "source_id": "src-existing-1"},
                "factuality_degree": "certain",
                "polarity": "positive",
            }
        ],
        "world_mode": "actual_world",
        "discourse_act": "assertion",
    }
    dup1 = MemoryRecord(
        memory_id="mem-dup-1",
        record_type=RecordType.FACT_CLAIM.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=cites_payload,
        source_refs=(EvidenceRef(source_id="src-existing-1"),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )
    dup2 = dup1.model_copy(update={"memory_id": "mem-dup-2"})
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(ref_target, dup1, dup2),
        sources=(
            _stored_source(scenario.receipt.source_id, digest="9" * 64),
            _stored_source("src-ref", digest="7" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "hold"
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == "ambiguous_equivalent_records"
    assert decision.durable_reference_ids == ()
    assert decision.history is None
    assert result.read_set is not None and result.read_set.record_versions == ()


@pytest.mark.parametrize(
    ("include_source", "lifecycle_override", "expected_reason"),
    [
        (False, None, "equivalent_record_source_missing"),
        (True, {"state": LifecycleState.ARCHIVED}, "equivalent_record_source_restricted"),
        (True, {"coverage": "incomplete"}, "lifecycle_coverage_incomplete"),
    ],
)
def test_step2a_equivalent_record_supporting_source_guards(
    pipeline, include_source, lifecycle_override, expected_reason
):
    scenario, reviews = _matched_scenario(pipeline[0])
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    sources = [_stored_source(scenario.receipt.source_id, digest="9" * 64)]
    if include_source:
        sources.append(_stored_source("src-existing-1", digest="8" * 64))
    if lifecycle_override is not None:
        scenario.lifecycle_changes[("source", "src-existing-1")] = lambda dec: LifecycleDecision(
            dec.target,
            dec.subject,
            dec.version,
            lifecycle_override.get("coverage", dec.coverage),
            lifecycle_override.get("state", dec.state),
            lifecycle_override.get("readable", dec.readable),
            lifecycle_override.get("retainable", dec.retainable),
            lifecycle_override.get("suppressed", dec.suppressed),
        )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=tuple(sources),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "hold"
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == expected_reason


def test_step2a_verified_identity_rejects_forged_or_mismatched_identifier(pipeline):
    from memory_service.core.admission.service import _verified_identity

    scenario, _ = _matched_scenario(pipeline[0])
    src_digest = scenario.intake.read_source(
        caller=_READ, source_id=scenario.receipt.source_id, scope_id=_SCOPE
    ).item.content_digest.value
    mention = Mention(
        "m-1",
        "subject",
        "Project Atlas",
        scenario.receipt.source_id,
        src_digest,
        "run-1",
        "ext-1",
        "fact",
        None,
        None,
    )
    forged_mention = replace(mention, identifier=Identifier("northstar:staff-id", "Project Atlas"))
    decision = IdentityDecision(
        IdentityOutcome.MATCH_EXISTING,
        "verified",
        "op",
        "dec-1",
        forged_mention,
        "rev",
        "test",
        "ent-atlas",
        candidate_snapshot=("ent-atlas",),
        source_anchors=(
            IdentityAnchor(
                _TARGET,
                scenario.receipt.source_id,
                src_digest,
                "origin",
                None,
                None,
            ),
        ),
    )
    # Forged identifier when review is None must be rejected.
    assert _verified_identity(mention, [decision], None, "complete", None, review=None) is None
    # Mismatched identifier when review supplies a different identifier must be rejected.
    wrong_review = MentionReview(
        "m-1",
        decision.source_anchors[0],
        "test",
        identifier=Identifier("fieldnote:staff-id", "Project Atlas"),
    )
    assert (
        _verified_identity(mention, [decision], None, "complete", None, review=wrong_review) is None
    )


def test_step2a_propagated_step2_hold_clears_history_and_read_set(pipeline, monkeypatch):
    from memory_service.core.extraction import service as extraction_service
    from memory_service.core.extraction.service import ExtractionService
    from memory_service.core.extraction.support import Support

    monkeypatch.setattr(
        extraction_service,
        "check_support",
        lambda payload, text, **kw: (
            Support(transfer=True) if kw.get("label") == "CITES_RECORD" else Support()
        ),
    )

    # Candidate 1 (fact-bad) cites missing durable record -> holds in Step 2.
    # Candidate 2 (fact-good) matches mem-existing-1 (link_evidence) and depends on fact-bad.
    def proposals(units):
        (u1,) = units
        p1 = {
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "CITES_RECORD",
                "arguments": [
                    {
                        "role": "subject",
                        "value": {"kind": "entity_mention", "text": "Project Atlas"},
                    },
                    {
                        "role": "object",
                        "value": {"kind": "record_reference", "record_id": "mem-missing"},
                    },
                ],
            },
            "factuality_assessments": [
                {
                    "holder_ref": {"kind": "source"},
                    "factuality_degree": "certain",
                    "polarity": "positive",
                }
            ],
            "world_mode": "actual_world",
            "discourse_act": "assertion",
        }
        c_bad = _propose("fact_claim", u1.text, p1, unit_id=u1.unit_id, candidate_id="fact-bad")
        p2 = _fact_payload()
        p2["claim_links"] = [{"kind": "reports", "target_claim_id": "fact-bad"}]
        c_good = _propose(
            "fact_claim",
            u1.text,
            p2,
            unit_id=u1.unit_id,
            candidate_id="fact-good",
        )
        return (c_bad, c_good)

    two_turn, reviews = _matched_scenario(
        pipeline[0],
        text="Project Atlas uses Python and cites the prior baseline record.",
        proposals=proposals,
    )
    two_turn.extractor = ExtractionService(
        two_turn.extractor._evidence,
        two_turn.adapter,
        relation_registry=_REF_REGISTRY,
    )
    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(stored,),
        sources=(
            _stored_source(two_turn.receipt.source_id, digest="9" * 64),
            _stored_source("src-existing-1", digest="8" * 64),
        ),
    )
    result = two_turn.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "hold"
    by_id = {d.candidate_id: d for d in result.decisions}
    assert by_id["fact-bad"].disposition == "hold"
    assert by_id["fact-bad"].reason == "durable_reference_not_found"
    assert by_id["fact-good"].disposition == "hold"
    assert by_id["fact-good"].reason == "dependency_target_held"
    assert by_id["fact-good"].history is None
    assert result.read_set is not None and result.read_set.record_versions == ()


def test_step2a_semantic_distinctions_prevent_false_equivalence():
    base = _stored_atlas_uses_fastapi("mem-base")
    c_base, _ = canonicalize_stored_record(
        base,
        (),
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_base is not None

    variants = []
    # Different world_mode
    p_world = dict(base.payload)
    p_world["world_mode"] = "hypothetical"
    variants.append(base.model_copy(update={"payload": p_world}))
    # Different discourse_act
    p_act = dict(base.payload)
    p_act["discourse_act"] = "question"
    variants.append(base.model_copy(update={"payload": p_act}))
    # Different factuality_degree
    p_deg = dict(base.payload)
    p_deg["factuality_assessments"] = [
        {
            "holder_ref": {"kind": "source", "source_id": "src-existing-1"},
            "factuality_degree": "probable",
            "polarity": "positive",
        }
    ]
    variants.append(base.model_copy(update={"payload": p_deg}))
    # Different polarity
    p_pol = dict(base.payload)
    p_pol["factuality_assessments"] = [
        {
            "holder_ref": {"kind": "source", "source_id": "src-existing-1"},
            "factuality_degree": "certain",
            "polarity": "negative",
        }
    ]
    variants.append(base.model_copy(update={"payload": p_pol}))
    # Extra qualifier
    p_qual = dict(base.payload)
    p_qual["proposition"] = {
        **p_qual["proposition"],
        "qualifiers": [
            {
                "kind": "extra_detail",
                "property": "context",
                "value": {"kind": "literal", "value": "production"},
                "original_text": "production",
            }
        ],
    }
    variants.append(base.model_copy(update={"payload": p_qual}))

    for variant in variants:
        c_var, err = canonicalize_stored_record(
            variant,
            (),
            relation_registry=DEFAULT_RELATION_REGISTRY,
            event_registry=DEFAULT_EVENT_KIND_REGISTRY,
        )
        assert err is None and c_var is not None
        assert c_var.equivalence_key != c_base.equivalence_key


def test_step2a_preference_goal_and_event_canonicalization():
    def _dec(role_idx: int, entity_id: str) -> IdentityDecision:
        mention = Mention(
            f"m-{role_idx}",
            "r",
            "x",
            "src-1",
            "a" * 64,
            "run-1",
            "ext-1",
            "cand-1",
            None,
            None,
        )
        return IdentityDecision(
            IdentityOutcome.MATCH_EXISTING,
            "verified",
            "op",
            f"dec-{role_idx}",
            mention,
            "rev",
            "test",
            entity_id,
        )

    # PreferencePayload: source_wording differences must not break equivalence.
    pref1 = PreferencePayload(
        holder_ref=HolderReference(kind="entity_mention", text="Maya"),
        target=NamedArgument(role="topic", value=EntityMentionValue(text="CSV")),
        preferred_value=LiteralValue(value="csv"),
        source_wording="Maya prefers CSV",
        persistence=PreferencePersistence.ONGOING,
    )
    pref2 = pref1.model_copy(update={"source_wording": "Maya likes CSV format"})
    c_pref1 = canonicalize_candidate(
        CandidateOutcome("p1", "eligible", "ok", RecordType.PREFERENCE, pref1),
        {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-csv")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_pref2 = canonicalize_candidate(
        CandidateOutcome("p2", "eligible", "ok", RecordType.PREFERENCE, pref2),
        {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-csv")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_pref1 is not None and c_pref2 is not None
    assert c_pref1.equivalence_key == c_pref2.equivalence_key

    # GoalOrPlanPayload: distinct target entities produce distinct equivalence keys.
    goal1 = GoalOrPlanPayload(
        owner_ref=HolderReference(kind="entity_mention", text="Maya"),
        action="migrate",
        target=EntityMentionValue(text="Atlas"),
        status=PlanStatus.INTENDED,
    )
    c_goal1 = canonicalize_candidate(
        CandidateOutcome("g1", "eligible", "ok", RecordType.GOAL_OR_PLAN, goal1),
        {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-atlas")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_goal2 = canonicalize_candidate(
        CandidateOutcome("g2", "eligible", "ok", RecordType.GOAL_OR_PLAN, goal1),
        {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-other")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_goal1 is not None and c_goal2 is not None
    assert c_goal1.equivalence_key != c_goal2.equivalence_key

    # EventPayload with location (idx=1) and attribute (idx=2) aligns role_index properly.
    ev = EventPayload(
        event_kind="MEETING",
        participants=(EventParticipant(role="attendee", value=EntityMentionValue(text="Maya")),),
        location=EntityMentionValue(text="Dhaka"),
        attributes=(
            Qualifier(
                kind="extra_detail",
                property="topic",
                value=EntityMentionValue(text="Atlas"),
                original_text="Atlas",
            ),
            Qualifier(
                kind="extra_detail",
                property="ref",
                value=RecordReferenceValue(record_id="mem-ref-1"),
                original_text="mem-ref-1",
            ),
        ),
        occurrence_time=ValidTime(
            start=datetime(2026, 5, 1, 10, 0, tzinfo=UTC), precision=TimePrecision.EXACT
        ),
    )
    c_ev1 = canonicalize_candidate(
        CandidateOutcome("e1", "eligible", "ok", RecordType.EVENT, ev),
        {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-dhaka"), 2: _dec(2, "ent-atlas")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    c_ev2 = canonicalize_candidate(
        CandidateOutcome("e2", "eligible", "ok", RecordType.EVENT, ev),
        {0: _dec(0, "ent-maya"), 1: _dec(1, "ent-dhaka"), 2: _dec(2, "ent-other")},
        relation_registry=DEFAULT_RELATION_REGISTRY,
        event_registry=DEFAULT_EVENT_KIND_REGISTRY,
    )
    assert c_ev1 is not None and c_ev2 is not None
    assert c_ev1.equivalence_key != c_ev2.equivalence_key
