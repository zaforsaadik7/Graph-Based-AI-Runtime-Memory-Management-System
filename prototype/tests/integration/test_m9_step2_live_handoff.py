"""End-to-end M5-to-M9 Step 2 Windows and live Neo4j handoff verification (Batch 3)."""

from __future__ import annotations

import os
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
    LifecycleDecision,
)
from memory_service.core.admission.service import AdmissionService
from memory_service.core.admission.snapshot import (
    HistoryEdge,
    Neo4jSemanticSnapshotCatalog,
    SemanticSnapshot,
    SnapshotLimits,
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
    Provenance,
    TimePrecision,
    ValidationState,
    ValidTime,
)
from memory_service.core.entity_resolution.identity_evidence import (
    CandidateEvidence,
    IdentityAnchor,
    MentionReview,
)
from memory_service.core.entity_resolution.models import Identifier, ScopedGraph
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import (
    EntityNode,
    HistoryLinkKind,
    MemoryGraphNode,
    MemoryHistoryLink,
    entity_node_properties,
    memory_graph_properties,
    memory_history_link_properties,
    memory_record_properties,
    source_item_properties,
)
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.record_schemas import CURRENT_RECORD_SCHEMA_VERSION, RecordType
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m7_evidence_verification import _READ, _SCOPE, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _DATE,
    _EXACT,
    _FACT,
    _PREFERENCE,
    _TRANSFER,
    _TRANSFER_REGISTRY,
    _event,
    _fact_payload,
    _plan,
    _preference,
    _propose,
    _transfer_fact,
)
from .test_m8_candidate_search import _TARGET, _entry
from .test_m8_identity_resolution import _catalog, _FixtureAuthority, _resolver, _Reviewed
from .test_m9_dependency_and_graph_checks import _COMPLETED
from .test_m9_history_canonical_and_linking import (
    _ATLAS_ID,
    _PYTHON_ID,
    _matched_resolver,
    _stored_atlas_uses_fastapi,
)
from .test_m9_history_snapshot import _stored_source, _StubSnapshotCatalog
from .test_m9_live_handoff import _WINDOWS_ONLY, _assert_authorship_slice, _assert_readback
from .test_m9_preliminary_admission import _AUTHOR, _NOW, _Adapter, _Scenario
from .test_neo4j_source_intake import _caller

_MAYA_ID = Identifier("northstar:staff-id", "Maya")
_RAFI_ID = Identifier("fieldnote:staff-id", "Rafi")
_LOC = Locator(kind="utf8_byte_range", coordinates={"byte_start": 0, "byte_end": 10})

_T_2024 = datetime(2024, 1, 1, 10, 0, tzinfo=UTC)
_T_2025 = datetime(2025, 1, 1, 10, 0, tzinfo=UTC)
_T_2026_APR = datetime.fromisoformat(_DATE)
_T_2026_DEC = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)

_TRANSFER_EARLY_DATE = "2024-01-01T10:00:00+00:00"
_TRANSFER_EARLY = f"On {_TRANSFER_EARLY_DATE}, Maya transferred 100 taka to Rafi."


def _transfer_resolver(target: ScopedGraph = _TARGET):
    """M8 resolver matching Maya, Rafi, Project Atlas, and Python deterministically."""
    entries = (
        _entry("ent-maya", "Maya", target=target, identifiers=(_MAYA_ID,)),
        _entry("ent-rafi", "Rafi", target=target, identifiers=(_RAFI_ID,)),
        _entry("ent-atlas", "Project Atlas", target=target, identifiers=(_ATLAS_ID,)),
        _entry("ent-fastapi", "Python", target=target, identifiers=(_PYTHON_ID,)),
    )
    cat = _catalog(entries, generation=7)
    id_map = {
        "Maya": _MAYA_ID,
        "Rafi": _RAFI_ID,
        "Project Atlas": _ATLAS_ID,
        "Python": _PYTHON_ID,
    }

    def _findings(request):
        anchors = {
            eid: IdentityAnchor(
                target,
                f"src-dir-{eid}",
                f"{idx + 1}" * 64,
                f"orig-dir-{idx + 1}",
                request.mention.locator,
                request.mention.selector_version,
            )
            for idx, eid in enumerate(("ent-maya", "ent-rafi", "ent-atlas", "ent-fastapi"))
        }
        return tuple(
            CandidateEvidence(c.entity.entity_id, identifier=anchors[c.entity.entity_id])
            for c in request.candidates
        )

    resolver = _resolver(cat, evidence_authority=_FixtureAuthority(), reviewer=_Reviewed(_findings))

    def reviews(caller, req_target, mentions, *, timeout):
        return {
            m.mention_id: MentionReview(
                m.mention_id,
                IdentityAnchor(
                    req_target,
                    m.source_id,
                    m.source_digest,
                    "fixture:origin-current",
                    m.locator,
                    m.selector_version,
                ),
                "test",
                distinct_named_entity=True,
                identifier=id_map[m.wording],
            )
            for m in mentions
        }

    return resolver, reviews


def _stored_transfer(
    memory_id: str,
    *,
    source_id: str,
    valid_time: ValidTime,
    polarity: str = "positive",
) -> MemoryRecord:
    payload = {
        "proposition": {
            "kind": "nary_relation",
            "predicate_text": "TRANSFER",
            "arguments": [
                {
                    "role": "sender",
                    "value": {
                        "kind": "entity_reference",
                        "entity_id": "ent-maya",
                        "display_text": "Maya",
                    },
                },
                {
                    "role": "recipient",
                    "value": {
                        "kind": "entity_reference",
                        "entity_id": "ent-rafi",
                        "display_text": "Rafi",
                    },
                },
                {
                    "role": "amount",
                    "value": {
                        "kind": "literal",
                        "value": 100,
                        "value_type": "money",
                        "unit": "BDT",
                        "original_text": "100 taka",
                    },
                },
            ],
        },
        "factuality_assessments": [
            {
                "holder_ref": {"kind": "source", "source_id": source_id},
                "factuality_degree": "certain",
                "polarity": polarity,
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
        source_refs=(EvidenceRef(source_id=source_id, locator=_LOC),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=valid_time,
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )


def _stored_maya_preference(
    memory_id: str,
    *,
    source_id: str,
    preferred_value: str,
) -> MemoryRecord:
    return MemoryRecord(
        memory_id=memory_id,
        record_type=RecordType.PREFERENCE.value,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload={
            "holder_ref": {"kind": "entity_reference", "entity_id": "ent-maya"},
            "target": {
                "role": "activity",
                "value": {"kind": "literal", "value": "weekly exports"},
            },
            "preferred_value": {"kind": "literal", "value": preferred_value},
            "context": "weekly exports",
            "source_wording": f"Maya prefers {preferred_value} for weekly exports.",
            "persistence": "contextual",
        },
        source_refs=(EvidenceRef(source_id=source_id, locator=_LOC),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.VALIDATED,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=_SCOPE,
    )


# ---------------------------------------------------------------------------
# Case 1: Windows M5 -> M9 Step 2 LINK_EVIDENCE (3 corroboration modes)
# ---------------------------------------------------------------------------


@_WINDOWS_ONLY
@pytest.mark.parametrize(
    ("mode", "expected_corroboration"),
    [
        ("independent", "independent_origin"),
        ("same_origin", "same_origin_duplicate"),
        ("identical_bytes", "identical_bytes_unverified_origin"),
    ],
)
def test_windows_m5_to_m9_step2_link_evidence_handoff(pipeline, mode, expected_corroboration):
    intake, _ = pipeline
    scenario = _Scenario(intake, text=_FACT, real_windows=True)
    scenario.resolver, reviews = _matched_resolver()
    cand_id = scenario.receipt.source_id
    cand_digest = intake.read_source(
        caller=_READ, source_id=cand_id, scope_id=_SCOPE
    ).item.content_digest.value

    stored = _stored_atlas_uses_fastapi("mem-existing-1", source_id="src-existing-1")
    if mode == "independent":
        sources = (
            _stored_source(cand_id, digest=cand_digest),
            _stored_source("src-existing-1", digest="8" * 64),
        )
    elif mode == "same_origin":
        sources = (
            _stored_source(cand_id, digest=cand_digest),
            _stored_source("src-existing-1", digest="8" * 64, parent_source_id=cand_id),
        )
    else:
        sources = (
            _stored_source(cand_id, digest=cand_digest),
            _stored_source("src-existing-1", digest=cand_digest),
        )

    snapshot = SemanticSnapshot(
        target=_TARGET, graph_generation=7, records=(stored,), sources=sources
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))

    assert result.status == "eligible"
    assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION
    assert result.source_coverage == "complete"
    (decision,) = result.decisions
    assert decision.disposition == "eligible"
    assert decision.graph_generation == 7
    assert len(decision.identities) == 2
    assert decision.dependency_ids == ()
    assert decision.history is not None
    assert decision.history.action == "link_evidence"
    assert decision.history.target_memory_id == "mem-existing-1"
    assert decision.history.corroboration_kind == expected_corroboration

    raw = _assert_readback(
        intake,
        source_id=cand_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(decision, raw, _FACT)

    # Full HistoryReadSet verification.
    rs = result.read_set
    assert rs is not None
    assert rs.target == _TARGET
    assert rs.graph_generation == 7
    assert rs.admission_policy_version == HISTORY_ADMISSION_POLICY_VERSION
    assert rs.source_digest == result.source_digest
    assert rs.snapshot_digest == snapshot.digest()
    assert rs.record_versions == (("mem-existing-1", record_version_digest(stored)),)
    assert len(rs.conflict_domain_keys) == 1
    assert len(rs.access_versions) == 2
    assert rs.lifecycle_versions
    assert rs.registry_versions
    assert rs.source_lineage_versions
    assert rs.prior_authorship_versions == ()


# ---------------------------------------------------------------------------
# Case 2: Windows M5 -> M9 Step 2 UPDATES (personal + temporal) and EXTENDS
# ---------------------------------------------------------------------------


@_WINDOWS_ONLY
def test_windows_m5_to_m9_step2_personal_preference_updates_with_prior_authorship(pipeline):
    intake, _ = pipeline

    def pref_proposals(units):
        (unit,) = units
        return (_preference(unit.text, unit_id=unit.unit_id),)

    scenario = _Scenario(intake, text=_PREFERENCE, proposals=pref_proposals, real_windows=True)
    scenario.resolver, reviews = _transfer_resolver()
    cand_id = scenario.receipt.source_id

    # Attach supersedes_source_id to the persisted SourceItem in the test repository
    # (M5 accept() does not expose supersedes_source_id; fingerprint excludes it).
    saved_source = intake.repository.sources[cand_id]
    intake.repository.sources[cand_id] = saved_source.model_copy(
        update={"supersedes_source_id": "src-pref-2"}
    )
    cand_digest = saved_source.content_digest.value

    m1 = _stored_maya_preference("mem-pref-1", source_id="src-pref-1", preferred_value="TSV")
    m2 = _stored_maya_preference("mem-pref-2", source_id="src-pref-2", preferred_value="JSON")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "mem-pref-1", "mem-pref-2"),),
        sources=(
            _stored_source("src-pref-1", digest="1" * 64),
            _stored_source("src-pref-2", digest="2" * 64),
            _stored_source(cand_id, digest=cand_digest, supersedes_source_id="src-pref-2"),
        ),
    )

    class _VerifiedMayaPriorAuth:
        def verify_record_authorship(
            self, caller, target, record, evidence, source_digest, *, timeout
        ):
            return AuthorshipDecision(
                AuthorshipKey(
                    target.scope_id,
                    evidence.source_id,
                    source_digest,
                    evidence.locator,
                    "m7-utf8-evidence.v1",
                ),
                "user",
                "prior-auth:maya:v1",
                _AUTHOR,
                "registered:chat-client",
                "turn:prior",
            )

    result = scenario.run(
        review_mentions=reviews,
        snapshot_catalog=_StubSnapshotCatalog(snapshot),
        prior_authorship=_VerifiedMayaPriorAuth(),
    )
    assert result.status == "eligible"
    assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION
    (decision,) = result.decisions
    assert decision.disposition == "eligible"
    assert decision.history is not None
    assert decision.history.action == "update_prior"
    assert decision.history.reason == "explicit_source_supersession"
    assert decision.history.target_memory_id == "mem-pref-2"

    raw = _assert_readback(
        intake,
        source_id=cand_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(decision, raw, _PREFERENCE)

    rs = result.read_set
    assert rs is not None
    assert ("mem-pref-2", record_version_digest(m2)) in rs.record_versions
    assert rs.prior_authorship_versions == (("mem-pref-2", "src-pref-2", "prior-auth:maya:v1"),)


@_WINDOWS_ONLY
def test_windows_m5_to_m9_step2_temporal_updates_and_extends_transfer_handoff(pipeline):
    intake, _ = pipeline

    def transfer_proposals(units):
        (unit,) = units
        return (_transfer_fact(unit.text, valid_time=_EXACT, unit_id=unit.unit_id),)

    scenario = _Scenario(intake, text=_TRANSFER, proposals=transfer_proposals, real_windows=True)
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence,
        scenario.adapter,
        relation_registry=_TRANSFER_REGISTRY,
    )
    scenario.resolver, reviews = _transfer_resolver()
    cand_id = scenario.receipt.source_id
    cand_digest = intake.read_source(
        caller=_READ, source_id=cand_id, scope_id=_SCOPE
    ).item.content_digest.value

    # 1. Temporal UPDATES (strictly_after M1 --UPDATES--> M2).
    m1 = _stored_transfer(
        "mem-tr-1",
        source_id="src-tr-1",
        valid_time=ValidTime(start=_T_2024, precision=TimePrecision.EXACT),
    )
    m2 = _stored_transfer(
        "mem-tr-2",
        source_id="src-tr-2",
        valid_time=ValidTime(start=_T_2025, precision=TimePrecision.EXACT),
    )
    snap_upd = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m1, m2),
        history_edges=(HistoryEdge(HistoryLinkKind.UPDATES, "mem-tr-1", "mem-tr-2"),),
        sources=(
            _stored_source("src-tr-1", digest="1" * 64),
            _stored_source("src-tr-2", digest="2" * 64),
            _stored_source(cand_id, digest=cand_digest),
        ),
    )
    res_upd = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snap_upd))
    assert res_upd.status == "eligible"
    (dec_upd,) = res_upd.decisions
    assert dec_upd.history is not None
    assert dec_upd.history.action == "update_prior"
    assert dec_upd.history.reason == "ordered_state_transition"
    assert dec_upd.history.target_memory_id == "mem-tr-2"
    assert res_upd.read_set is not None
    assert ("mem-tr-2", record_version_digest(m2)) in res_upd.read_set.record_versions

    # 2. Compatible EXTENDS (refining stored UNKNOWN valid_time to grounded EXACT).
    m_unk = _stored_transfer(
        "mem-tr-unk",
        source_id="src-tr-unk",
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
    )
    snap_ext = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(m_unk,),
        sources=(
            _stored_source("src-tr-unk", digest="3" * 64),
            _stored_source(cand_id, digest=cand_digest),
        ),
    )
    res_ext = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snap_ext))
    assert res_ext.status == "eligible"
    (dec_ext,) = res_ext.decisions
    assert dec_ext.history is not None
    assert dec_ext.history.action == "extend_prior"
    assert dec_ext.history.target_memory_id == "mem-tr-unk"
    assert res_ext.read_set is not None
    assert ("mem-tr-unk", record_version_digest(m_unk)) in res_ext.read_set.record_versions

    raw = _assert_readback(
        intake,
        source_id=cand_id,
        expected_digest=res_ext.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(dec_ext, raw, _TRANSFER)


# ---------------------------------------------------------------------------
# Case 3: Windows M5 -> M9 Step 2 Historical & Disputed handoff
# ---------------------------------------------------------------------------


@_WINDOWS_ONLY
def test_windows_m5_to_m9_step2_historical_and_disputed_handoff(pipeline, tmp_path):
    intake, _ = pipeline

    # Subcase A: disputed_record (opposing polarity with UNKNOWN time on _FACT).
    scenario_disp = _Scenario(intake, text=_FACT, real_windows=True)
    scenario_disp.resolver, reviews_disp = _matched_resolver()
    cand_disp_id = scenario_disp.receipt.source_id
    cand_disp_digest = intake.read_source(
        caller=_READ, source_id=cand_disp_id, scope_id=_SCOPE
    ).item.content_digest.value
    neg_stored = _stored_atlas_uses_fastapi("mem-neg-1", source_id="src-neg-1")
    neg_payload = dict(neg_stored.payload)
    neg_payload["factuality_assessments"] = [
        {
            "holder_ref": {"kind": "source", "source_id": "src-neg-1"},
            "factuality_degree": "certain",
            "polarity": "negative",
        }
    ]
    neg_stored = neg_stored.model_copy(update={"payload": neg_payload})
    snap_disp = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(neg_stored,),
        sources=(
            _stored_source("src-neg-1", digest="4" * 64),
            _stored_source(cand_disp_id, digest=cand_disp_digest),
        ),
    )
    res_disp = scenario_disp.run(
        review_mentions=reviews_disp, snapshot_catalog=_StubSnapshotCatalog(snap_disp)
    )
    assert res_disp.status == "eligible"
    (dec_disp,) = res_disp.decisions
    assert dec_disp.history is not None
    assert dec_disp.history.action == "disputed_record"
    assert dec_disp.history.target_memory_id is None
    assert dec_disp.history.conflict_memory_ids == ("mem-neg-1",)
    assert res_disp.read_set is not None
    assert ("mem-neg-1", record_version_digest(neg_stored)) in res_disp.read_set.record_versions
    raw_disp = _assert_readback(
        intake,
        source_id=cand_disp_id,
        expected_digest=res_disp.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(dec_disp, raw_disp, _FACT)

    # Subcase B: historical_record (grounded earlier EXACT date via _TRANSFER_REGISTRY).
    early_exact = {"precision": "exact", "start": _TRANSFER_EARLY_DATE}

    def early_transfer(units):
        (unit,) = units
        return (_transfer_fact(unit.text, valid_time=early_exact, unit_id=unit.unit_id),)

    # Use a fresh intake store so idempotency key doesn't collide with Subcase A.
    fresh_store = ContentAddressedFileStore(
        tmp_path / "source-store-hist",
        repository_root=Path(__file__).parents[3],
    )
    fresh_intake = SourceIntakeService(fresh_store, type(intake.repository)())
    scenario_hist = _Scenario(
        fresh_intake, text=_TRANSFER_EARLY, proposals=early_transfer, real_windows=True
    )
    scenario_hist.extractor = ExtractionService(
        scenario_hist.extractor._evidence,
        scenario_hist.adapter,
        relation_registry=_TRANSFER_REGISTRY,
    )
    scenario_hist.resolver, reviews_hist = _transfer_resolver()
    cand_hist_id = scenario_hist.receipt.source_id
    cand_hist_digest = fresh_intake.read_source(
        caller=_READ, source_id=cand_hist_id, scope_id=_SCOPE
    ).item.content_digest.value

    later_tip = _stored_transfer(
        "mem-tr-later",
        source_id="src-tr-later",
        valid_time=ValidTime(start=_T_2026_DEC, precision=TimePrecision.EXACT),
    )
    snap_hist = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(later_tip,),
        sources=(
            _stored_source("src-tr-later", digest="5" * 64),
            _stored_source(cand_hist_id, digest=cand_hist_digest),
        ),
    )
    res_hist = scenario_hist.run(
        review_mentions=reviews_hist, snapshot_catalog=_StubSnapshotCatalog(snap_hist)
    )
    assert res_hist.status == "eligible"
    (dec_hist,) = res_hist.decisions
    assert dec_hist.history is not None
    assert dec_hist.history.action == "historical_record"
    assert dec_hist.history.target_memory_id is None
    assert res_hist.read_set is not None
    assert ("mem-tr-later", record_version_digest(later_tip)) in res_hist.read_set.record_versions
    assert ("relation_registry", "test-transfer.v1") in res_hist.read_set.registry_versions
    raw_hist = _assert_readback(
        fresh_intake,
        source_id=cand_hist_id,
        expected_digest=res_hist.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(dec_hist, raw_hist, _TRANSFER_EARLY)


# ---------------------------------------------------------------------------
# Case 4: Pre-parse auth stop, capped snapshot hold, & Step 2 dependency propagation
# ---------------------------------------------------------------------------


@_WINDOWS_ONLY
def test_windows_m5_to_m9_step2_pre_parse_stop_and_capped_snapshot_hold(pipeline, monkeypatch):
    intake, _ = pipeline
    scenario = _Scenario(intake, text=_FACT, real_windows=True)
    scenario.resolver, reviews = _matched_resolver()

    parse_calls = 0
    orig_parse = ParserService.parse_accepted_source

    def spy_parse(self, *args, **kwargs):
        nonlocal parse_calls
        parse_calls += 1
        return orig_parse(self, *args, **kwargs)

    monkeypatch.setattr(ParserService, "parse_accepted_source", spy_parse)

    class _CountingCatalog(_StubSnapshotCatalog):
        def __init__(self, snap):
            super().__init__(snap)
            self.fetch_calls = 0
            self.generation_calls = 0

        def fetch(self, *args, **kwargs):
            self.fetch_calls += 1
            return super().fetch(*args, **kwargs)

        def generation(self, *args, **kwargs):
            self.generation_calls += 1
            return super().generation(*args, **kwargs)

    # 1. Unauthorized caller stops before parsing, extraction, or snapshot reads.
    counting_cat = _CountingCatalog(SemanticSnapshot(target=_TARGET, graph_generation=7))
    foreign_caller = _caller(frozenset({"scope:other"}), Operation.MEMORY_WRITE)
    with pytest.raises(IntakeDeniedError):
        scenario.run(caller=foreign_caller, review_mentions=reviews, snapshot_catalog=counting_cat)
    assert parse_calls == 0
    assert scenario.adapter.calls == 0
    assert counting_cat.fetch_calls == 0
    assert counting_cat.generation_calls == 0

    # 2. Capped snapshots fail closed with HISTORY_ADMISSION_POLICY_VERSION and read_set=None.
    for kwargs, expected_reason in (
        ({"records_capped": True, "complete": False}, "semantic_snapshot_record_limit"),
        ({"history_edges_capped": True, "complete": False}, "semantic_snapshot_history_edge_limit"),
        ({"mentions_capped": True, "complete": False}, "semantic_snapshot_mention_limit"),
    ):
        capped_res = scenario.run(
            review_mentions=reviews,
            snapshot_catalog=_StubSnapshotCatalog(
                SemanticSnapshot(target=_TARGET, graph_generation=7, **kwargs)
            ),
        )
        assert capped_res.status == "hold" and capped_res.reason == expected_reason
        assert capped_res.policy_version == HISTORY_ADMISSION_POLICY_VERSION
        assert capped_res.read_set is None


@_WINDOWS_ONLY
def test_windows_m5_to_m9_step2_dependency_hold_propagation_with_surviving_sibling(pipeline):
    intake, _ = pipeline

    def two_unit_proposals(units):
        (u_transfer, u_fact) = units
        return (
            _transfer_fact(u_transfer.text, valid_time=_EXACT, unit_id=u_transfer.unit_id),
            _event(u_transfer.text, unit_id=u_transfer.unit_id),
            _plan(u_transfer.text, completed=True, unit_id=u_transfer.unit_id),
            _propose(
                "fact_claim",
                u_fact.text,
                _fact_payload(),
                candidate_id="independent",
                unit_id=u_fact.unit_id,
            ),
        )

    scenario = _Scenario(
        intake,
        text=_COMPLETED,
        additional_texts=(_FACT,),
        proposals=two_unit_proposals,
        real_windows=True,
    )
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence,
        scenario.adapter,
        relation_registry=_TRANSFER_REGISTRY,
    )
    scenario.resolver, reviews = _transfer_resolver()
    cand_id = scenario.receipt.source_id
    cand_digest = intake.read_source(
        caller=_READ, source_id=cand_id, scope_id=_SCOPE
    ).item.content_digest.value

    # Two identical active TRANSFER records trigger ambiguous_equivalent_records on "claim",
    # propagating dependency_target_held to "event" and "plan", while "independent" links cleanly!
    dup_tr_1 = _stored_transfer(
        "mem-tr-dup-1",
        source_id="src-tr-1",
        valid_time=ValidTime(start=_T_2026_APR, precision=TimePrecision.EXACT),
    )
    dup_tr_2 = _stored_transfer(
        "mem-tr-dup-2",
        source_id="src-tr-2",
        valid_time=ValidTime(start=_T_2026_APR, precision=TimePrecision.EXACT),
    )
    existing_fact = _stored_atlas_uses_fastapi("mem-indep-1", source_id="src-indep-1")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(dup_tr_1, dup_tr_2, existing_fact),
        sources=(
            _stored_source("src-tr-1", digest="1" * 64),
            _stored_source("src-tr-2", digest="2" * 64),
            _stored_source("src-indep-1", digest="3" * 64),
            _stored_source(cand_id, digest=cand_digest),
        ),
    )
    result = scenario.run(review_mentions=reviews, snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "partial"
    assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION
    by_id = {d.candidate_id: d for d in result.decisions}
    assert by_id["claim"].disposition == "hold"
    assert by_id["claim"].reason == "ambiguous_equivalent_records"
    assert by_id["claim"].history is None
    assert by_id["event"].disposition == "hold"
    assert by_id["event"].reason == "dependency_target_held"
    assert by_id["event"].history is None and by_id["event"].durable_reference_ids == ()
    assert by_id["plan"].disposition == "hold"
    assert by_id["plan"].reason == "dependency_target_held"
    assert by_id["plan"].history is None and by_id["plan"].durable_reference_ids == ()
    assert by_id["independent"].disposition == "eligible"
    assert by_id["independent"].history is not None
    assert by_id["independent"].history.action == "link_evidence"
    assert by_id["independent"].history.target_memory_id == "mem-indep-1"

    # HistoryReadSet includes only the surviving sibling's record and conflict domain.
    rs = result.read_set
    assert rs is not None
    assert rs.record_versions == (("mem-indep-1", record_version_digest(existing_fact)),)
    assert len(rs.conflict_domain_keys) == 1


# ---------------------------------------------------------------------------
# Case 5: Live Neo4j M5 -> M9 Step 2 Full Handoff (zero writes, guard retained)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("NEO4J_PASSWORD"),
    reason="requires the Windows parser and the configured local Neo4j environment",
)
def test_live_neo4j_m5_to_m9_step2_full_handoff(tmp_path):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    assert is_local_bolt_uri(uri), f"Refusing non-local Neo4j URI: {uri}"

    scope = f"scope:m9-s2b3-{uuid4().hex}"
    graph_id = f"graph:m9-s2b3-{uuid4().hex}"
    target = ScopedGraph(scope, graph_id)
    writer = _caller(frozenset({scope}), Operation.MEMORY_WRITE)
    reader = _caller(frozenset({scope}), Operation.RECORD_READ)

    m_equiv_id = f"mem-b3-eq-{uuid4().hex}"
    m0_id = f"mem-b3-0-{uuid4().hex}"
    m1_id = f"mem-b3-1-{uuid4().hex}"
    m2_id = f"mem-b3-2-{uuid4().hex}"
    s_eq_id = f"src-b3-eq-{uuid4().hex}"
    s0_id = f"src-b3-0-{uuid4().hex}"
    s1_id = f"src-b3-1-{uuid4().hex}"
    s2_id = f"src-b3-2-{uuid4().hex}"
    e_atlas_id = "ent-atlas"
    e_python_id = "ent-fastapi"
    e_maya_id = "ent-maya"

    intake_id = None
    works_on_text = "Maya works on Project Atlas."

    with GraphDatabase.driver(uri, auth=(username, password), telemetry_disabled=True) as driver:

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

            # Turn 1 triggers LINK_EVIDENCE (USES); Turn 2 triggers disputed_record (WORKS_ON).
            raw_jsonl = b"\n".join(
                (_turn(_FACT, speaker="Maya"), _turn(works_on_text, speaker="Maya"))
            )
            receipt = intake.accept(
                caller=writer,
                scope_id=scope,
                idempotency_key=f"m9-b3-{uuid4().hex}",
                stream=BytesIO(raw_jsonl),
                declared_media_type="application/jsonl",
                source_metadata={"filename": "step2-handoff.jsonl"},
                provenance=Provenance(
                    kind="conversation_turn",
                    actor_id=writer.principal.principal_id,
                    turn_id="b3-turn-1",
                    source_system="registered:live-b3",
                ),
            )
            intake_id = receipt.intake_id
            intake_source_id = receipt.source_id

            # Build stored records in two distinct conflict domains:
            # 1. USES domain: M_equiv (parent_source_id=intake_source_id -> same_origin_duplicate)
            #    and 2 :MENTIONS edges (for max_mentions=1 overflow test).
            m_equiv = _stored_atlas_uses_fastapi(m_equiv_id, source_id=s_eq_id).model_copy(
                update={"scope_id": scope}
            )

            # 2. WORKS_ON domain: M0 --UPDATES--> M1 --UPDATES--> M2 (2 :UPDATES edges for
            #    max_history_edges=1 overflow test; M2 has opposing polarity -> disputed_record).
            def _works_on_rec(
                mid: str,
                sid: str,
                *,
                polarity: str = "negative",
                valid_time: ValidTime | None = None,
            ) -> MemoryRecord:
                return MemoryRecord(
                    memory_id=mid,
                    record_type=RecordType.FACT_CLAIM.value,
                    schema_version=CURRENT_RECORD_SCHEMA_VERSION,
                    payload={
                        "proposition": {
                            "kind": "binary_relation",
                            "predicate_text": "WORKS_ON",
                            "arguments": [
                                {
                                    "role": "subject",
                                    "value": {
                                        "kind": "entity_reference",
                                        "entity_id": e_maya_id,
                                        "display_text": "Maya",
                                    },
                                },
                                {
                                    "role": "object",
                                    "value": {
                                        "kind": "entity_reference",
                                        "entity_id": e_atlas_id,
                                        "display_text": "Project Atlas",
                                    },
                                },
                            ],
                        },
                        "factuality_assessments": [
                            {
                                "holder_ref": {"kind": "source", "source_id": sid},
                                "factuality_degree": "certain",
                                "polarity": polarity,
                            }
                        ],
                        "world_mode": "actual_world",
                        "discourse_act": "assertion",
                    },
                    source_refs=(EvidenceRef(source_id=sid, locator=_LOC),),
                    interpretation_kind=InterpretationKind.DIRECT,
                    recorded_at=_NOW,
                    valid_time=valid_time or ValidTime(precision=TimePrecision.UNKNOWN),
                    validation_state=ValidationState.VALIDATED,
                    lifecycle_state=LifecycleState.ACTIVE,
                    scope_id=scope,
                )

            m0 = _works_on_rec(
                m0_id, s0_id, valid_time=ValidTime(start=_T_2024, precision=TimePrecision.EXACT)
            )
            m1 = _works_on_rec(
                m1_id, s1_id, valid_time=ValidTime(start=_T_2025, precision=TimePrecision.EXACT)
            )
            m2 = _works_on_rec(m2_id, s2_id)

            with driver.session(database=database) as session:
                session.run(
                    "CREATE (g:MemoryGraph) SET g = $props",
                    props=memory_graph_properties(
                        MemoryGraphNode(
                            graph_id=graph_id,
                            scope_id=scope,
                            topic_key="m9-s2b3",
                            directory_generation=7,
                            lifecycle_state=LifecycleState.ACTIVE,
                        )
                    ),
                ).consume()
                for eid, cname in (
                    (e_atlas_id, "Project Atlas"),
                    (e_python_id, "Python"),
                    (e_maya_id, "Maya"),
                ):
                    session.run(
                        "CREATE (e:Entity) SET e = $props",
                        props=entity_node_properties(
                            EntityNode(
                                entity_id=eid,
                                graph_id=graph_id,
                                scope_id=scope,
                                canonical_name=cname,
                                entity_type="test",
                                resolution_state="resolved",
                            )
                        ),
                    ).consume()
                for src_obj in (
                    _stored_source(
                        s_eq_id, scope_id=scope, digest="1" * 64, parent_source_id=intake_source_id
                    ),
                    _stored_source(s0_id, scope_id=scope, digest="2" * 64),
                    _stored_source(s1_id, scope_id=scope, digest="3" * 64),
                    _stored_source(s2_id, scope_id=scope, digest="4" * 64),
                ):
                    session.run(
                        "CREATE (s:SourceItem) SET s = $props",
                        props=source_item_properties(src_obj),
                    ).consume()
                for rec_obj in (m_equiv, m0, m1, m2):
                    session.run(
                        "CREATE (m:MemoryRecord) SET m = $props",
                        props=memory_record_properties(rec_obj, graph_id=graph_id),
                    ).consume()
                # 2 :MENTIONS edges on m_equiv (for max_mentions=1 overflow check).
                session.run(
                    """
                    MATCH (m:MemoryRecord {memory_id: $mid, scope_id: $scope, graph_id: $graph})
                    MATCH (e1:Entity {entity_id: $e1, scope_id: $scope, graph_id: $graph})
                    MATCH (e2:Entity {entity_id: $e2, scope_id: $scope, graph_id: $graph})
                    CREATE (m)-[:MENTIONS {mention_index: 0, mention_text: 'Project Atlas'}]->(e1)
                    CREATE (m)-[:MENTIONS {mention_index: 1, mention_text: 'Python'}]->(e2)
                    """,
                    mid=m_equiv_id,
                    e1=e_atlas_id,
                    e2=e_python_id,
                    scope=scope,
                    graph=graph_id,
                ).consume()
                # 2 :UPDATES edges: m0 -> m1 -> m2 (for max_history_edges=1 overflow check).
                for prior_rec, newer_rec in ((m0, m1), (m1, m2)):
                    link = MemoryHistoryLink(
                        link_kind=HistoryLinkKind.UPDATES,
                        graph_id=graph_id,
                        scope_id=scope,
                        prior_memory_id=prior_rec.memory_id,
                        newer_memory_id=newer_rec.memory_id,
                    )
                    _, link_props = memory_history_link_properties(
                        link,
                        prior_record=prior_rec,
                        newer_record=newer_rec,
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
                        p=prior_rec.memory_id,
                        n=newer_rec.memory_id,
                        scope=scope,
                        graph=graph_id,
                        props=link_props,
                    ).consume()

            post_setup_baseline = db_inventory()

            def two_domain_proposals(units):
                (u_uses, u_works) = units
                return (
                    _propose(
                        "fact_claim",
                        u_uses.text,
                        _fact_payload("Project Atlas", "Python", "USES"),
                        candidate_id="uses-claim",
                        unit_id=u_uses.unit_id,
                    ),
                    _propose(
                        "fact_claim",
                        u_works.text,
                        _fact_payload("Maya", "Project Atlas", "WORKS_ON"),
                        candidate_id="works-claim",
                        unit_id=u_works.unit_id,
                    ),
                )

            adapter = _Adapter(two_domain_proposals)
            parser = ParserService(intake, build_default_registry())
            extractor = ExtractionService(EvidenceVerificationService(intake, parser), adapter)
            resolver, reviews = _transfer_resolver(target=target)
            catalog = Neo4jSemanticSnapshotCatalog(driver, database=database)

            def make_service(limits: SnapshotLimits | None = None) -> AdmissionService:
                return AdmissionService(
                    intake,
                    extractor,
                    resolver,
                    authorize=lambda c, t, op, p, *, timeout: c.access.model_copy(
                        update={"operation": op}
                    ),
                    lifecycle=lambda c, t, subj, *, timeout: LifecycleDecision(
                        t, subj, "live-b3:v1", "complete", LifecycleState.ACTIVE, True, True, False
                    ),
                    authorship=lambda c, k, *, timeout: AuthorshipDecision(
                        k, "user", "live-b3:v1", writer.principal, "registered:live-b3", "b3-turn-1"
                    ),
                    review_mentions=reviews,
                    snapshot_catalog=catalog,
                    snapshot_limits=limits,
                    utcnow=lambda: _NOW,
                )

            # 1. Full Step 2 evaluation: LINK_EVIDENCE (same_origin_duplicate) + disputed_record.
            res = make_service().evaluate(caller=writer, target=target, intake_id=intake_id)
            assert res.status == "eligible"
            assert res.policy_version == HISTORY_ADMISSION_POLICY_VERSION
            assert res.source_coverage == "complete"
            by_id = {d.candidate_id: d for d in res.decisions}
            assert by_id["uses-claim"].history is not None
            assert by_id["uses-claim"].history.action == "link_evidence"
            assert by_id["uses-claim"].history.target_memory_id == m_equiv_id
            assert by_id["uses-claim"].history.corroboration_kind == "same_origin_duplicate"

            assert by_id["works-claim"].history is not None
            assert by_id["works-claim"].history.action == "disputed_record"
            assert by_id["works-claim"].history.conflict_memory_ids == (m2_id,)

            # Readback & authorship byte-slice verification.
            raw = _assert_readback(
                intake,
                source_id=intake_source_id,
                expected_digest=res.source_digest,
                expected_filename="step2-handoff.jsonl",
                expected_media_type="application/jsonl",
                caller=reader,
                scope_id=scope,
            )
            _assert_authorship_slice(by_id["uses-claim"], raw, _FACT)
            _assert_authorship_slice(by_id["works-claim"], raw, works_on_text)

            # HistoryReadSet verification.
            rs = res.read_set
            assert rs is not None
            assert rs.graph_generation == 7
            assert (m_equiv_id, record_version_digest(m_equiv)) in rs.record_versions
            assert (m2_id, record_version_digest(m2)) in rs.record_versions
            assert len(rs.conflict_domain_keys) == 2
            assert repository.get_receipt(intake_id).status == IntakeState.RECEIVED

            # 2. Live Neo4j overflow holds (max_history_edges=1 and max_mentions=1).
            res_edge_cap = make_service(SnapshotLimits(max_history_edges=1)).evaluate(
                caller=writer, target=target, intake_id=intake_id
            )
            assert res_edge_cap.status == "hold"
            assert res_edge_cap.reason == "semantic_snapshot_history_edge_limit"

            res_mention_cap = make_service(SnapshotLimits(max_mentions=1)).evaluate(
                caller=writer, target=target, intake_id=intake_id
            )
            assert res_mention_cap.status == "hold"
            assert res_mention_cap.reason == "semantic_snapshot_mention_limit"

            # 3. Confirm zero M9 writes to Neo4j across all live Step 2 evaluations.
            assert db_inventory() == post_setup_baseline
        finally:
            # Targeted DETACH DELETE cleanup retaining PayloadLifecycleGuard.
            driver.execute_query(
                "MATCH (n:MemoryRecord {scope_id: $scope, graph_id: $graph}) DETACH DELETE n",
                scope=scope,
                graph=graph_id,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:Entity {scope_id: $scope, graph_id: $graph}) DETACH DELETE n",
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
