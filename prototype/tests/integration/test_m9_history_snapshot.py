"""Verify M9 Step 2 Batch 1: semantic snapshot, lifecycle inspection, and durable refs."""

from __future__ import annotations

import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.admission.contracts import (
    HISTORY_ADMISSION_POLICY_VERSION,
    AuthorshipDecision,
    LifecycleDecision,
)
from memory_service.core.admission.service import AdmissionService
from memory_service.core.admission.snapshot import (
    DEFAULT_MAX_LINEAGE_DEPTH,
    DEFAULT_MAX_SNAPSHOT_HISTORY_EDGES,
    DEFAULT_MAX_SNAPSHOT_MENTIONS,
    DEFAULT_MAX_SNAPSHOT_RECORDS,
    DEFAULT_MAX_SNAPSHOT_SOURCES,
    HistoryEdge,
    Neo4jSemanticSnapshotCatalog,
    SemanticSnapshot,
    SemanticSnapshotUnavailable,
    SnapshotLimits,
    StoredMention,
    _exceeds_lineage_depth,
    _has_lineage_cycle,
    record_version_digest,
)
from memory_service.core.contracts import (
    ContentDigest,
    EvidenceRef,
    IntakeState,
    InterpretationKind,
    LifecycleState,
    MemoryRecord,
    Operation,
    Provenance,
    SourceItem,
    TimePrecision,
    ValidationState,
    ValidTime,
)
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.extraction import service as extraction_service
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.extraction.support import Support
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import (
    HistoryLinkKind,
    MemoryHistoryLink,
    memory_history_link_properties,
    memory_record_properties,
    source_item_properties,
)
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.record_schemas import (
    CURRENT_RECORD_SCHEMA_VERSION,
    FactClaimPayload,
    HolderReference,
    RecordReferenceValue,
    RecordType,
)
from memory_service.core.relation_registry import (
    EndpointFamily,
    RelationDefinition,
    RelationRegistrySnapshot,
)
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m7_evidence_verification import _READ, _SCOPE, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _FACT,
    _TRANSFER_REGISTRY,
    _fact_payload,
    _propose,
)
from .test_m8_candidate_search import _TARGET
from .test_m8_identity_resolution import _catalog, _resolver
from .test_m9_preliminary_admission import _NOW, _Adapter, _review, _Scenario
from .test_neo4j_source_intake import _caller

_REF_TEXT = "Project Atlas cites the prior claim."
_REF_REGISTRY = RelationRegistrySnapshot(
    registry_version="m9-step2-ref-fixture.v1",
    relations=(
        *_TRANSFER_REGISTRY.relations,
        RelationDefinition(
            predicate_id="fixture:cites_record",
            canonical_name="CITES_RECORD",
            definition="Synthetic record-reference relation for Step 2 Batch 1 tests.",
            source_role="subject",
            target_role="object",
            allowed_source_families=(EndpointFamily.ENTITY,),
            allowed_target_families=(EndpointFamily.MEMORY_RECORD,),
            temporal_behavior="time_independent",
            positive_examples=(_REF_TEXT,),
            counterexamples=("No record is cited.",),
            decision_reference="test-only",
        ),
    ),
)


class _StubSnapshotCatalog:
    def __init__(self, snapshot: SemanticSnapshot | None, *, current_generation: int | None = None):
        self.snapshot = snapshot
        self.current_generation = (
            current_generation
            if current_generation is not None
            else (snapshot.graph_generation if snapshot is not None else None)
        )
        self.fetch_calls = 0
        self.generation_calls = 0
        self.error: Exception | None = None

    def fetch(
        self,
        target: ScopedGraph,
        *,
        candidate_source_id: str,
        candidate_source_digest: str | None,
        limits: SnapshotLimits,
        timeout: float,
    ) -> SemanticSnapshot | None:
        self.fetch_calls += 1
        if self.error is not None:
            raise self.error
        return self.snapshot

    def generation(self, target: ScopedGraph, *, timeout: float) -> int | None:
        self.generation_calls += 1
        if self.error is not None:
            raise self.error
        return self.current_generation


def _stored_fact_record(
    memory_id: str,
    *,
    scope_id: str = _SCOPE,
    source_id: str = "src-existing-1",
    lifecycle_state: LifecycleState = LifecycleState.ACTIVE,
    validation_state: ValidationState = ValidationState.VALIDATED,
    record_type: str = RecordType.FACT_CLAIM.value,
) -> MemoryRecord:
    if record_type == RecordType.GENERIC.value:
        payload: dict[str, object] = {"reason": "source_only"}
    else:
        payload = {
            "proposition": {
                "kind": "binary_relation",
                "predicate_text": "USES",
                "arguments": [
                    {"role": "subject", "value": {"kind": "entity_reference", "entity_id": "e1"}},
                    {"role": "object", "value": {"kind": "entity_reference", "entity_id": "e2"}},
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
        record_type=record_type,
        schema_version=CURRENT_RECORD_SCHEMA_VERSION,
        payload=payload,
        source_refs=(EvidenceRef(source_id=source_id),),
        interpretation_kind=InterpretationKind.DIRECT,
        recorded_at=_NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=validation_state,
        lifecycle_state=lifecycle_state,
        scope_id=scope_id,
    )


def _stored_source(
    source_id: str,
    *,
    scope_id: str = _SCOPE,
    digest: str | None = None,
    parent_source_id: str | None = None,
    supersedes_source_id: str | None = None,
) -> SourceItem:
    return SourceItem(
        source_id=source_id,
        scope_id=scope_id,
        payload={"note": source_id},
        declared_media_type="application/json",
        recorded_at=_NOW,
        provenance=Provenance(kind="conversation_turn"),
        content_digest=(ContentDigest(algorithm="sha256", value=digest) if digest else None),
        parent_source_id=parent_source_id,
        supersedes_source_id=supersedes_source_id,
    )


def _patch_ref_support(monkeypatch) -> None:
    original = extraction_service.check_support

    def patched(payload, text, *, label, source_id, valid_time):
        if (
            isinstance(payload, FactClaimPayload)
            and label == "CITES_RECORD"
            and text == _REF_TEXT
            and payload.factuality_assessments[0].holder_ref
            == HolderReference(kind="source", source_id=source_id)
            and any(
                isinstance(arg.value, RecordReferenceValue) for arg in payload.proposition.arguments
            )
        ):
            return Support()
        return original(payload, text, label=label, source_id=source_id, valid_time=valid_time)

    monkeypatch.setattr(extraction_service, "check_support", patched)


def _ref_proposals(record_id: str, *, include_local_same_id: bool = False):
    def build(units):
        ref_unit = units[0]
        payload = {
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
                        "value": {"kind": "record_reference", "record_id": record_id},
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
        items = [
            _propose(
                "fact_claim",
                ref_unit.text,
                payload,
                candidate_id="citer",
                unit_id=ref_unit.unit_id,
            )
        ]
        if include_local_same_id:
            fact_unit = units[1]
            items.append(
                _propose(
                    "fact_claim",
                    fact_unit.text,
                    _fact_payload(),
                    candidate_id=record_id,
                    unit_id=fact_unit.unit_id,
                )
            )
        return tuple(items)

    return build


def _ref_scenario(pipeline_intake, record_id: str, *, include_local_same_id: bool = False):
    scenario = _Scenario(
        pipeline_intake,
        text=_REF_TEXT,
        additional_texts=(_FACT,) if include_local_same_id else (),
        proposals=_ref_proposals(record_id, include_local_same_id=include_local_same_id),
    )
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence, scenario.adapter, relation_registry=_REF_REGISTRY
    )
    return scenario


def test_step2_snapshot_bounds_and_defaults():
    limits = SnapshotLimits()
    assert limits.max_records == DEFAULT_MAX_SNAPSHOT_RECORDS == 512
    assert limits.max_sources == DEFAULT_MAX_SNAPSHOT_SOURCES == 512
    assert limits.max_lineage_depth == DEFAULT_MAX_LINEAGE_DEPTH == 32
    assert limits.max_history_edges == DEFAULT_MAX_SNAPSHOT_HISTORY_EDGES == 2048
    assert limits.max_mentions == DEFAULT_MAX_SNAPSHOT_MENTIONS == 4096
    with pytest.raises(ValueError):
        SnapshotLimits(max_records=0)
    with pytest.raises(ValueError):
        SnapshotLimits(max_sources=-1)
    with pytest.raises(ValueError):
        SnapshotLimits(max_lineage_depth=0)
    with pytest.raises(ValueError):
        SnapshotLimits(max_history_edges=0)
    with pytest.raises(ValueError):
        SnapshotLimits(max_mentions=0)


@pytest.mark.parametrize(
    ("snapshot_kwargs", "expected_reason"),
    [
        ({"records_capped": True, "complete": False}, "semantic_snapshot_record_limit"),
        (
            {"history_edges_capped": True, "complete": False},
            "semantic_snapshot_history_edge_limit",
        ),
        ({"mentions_capped": True, "complete": False}, "semantic_snapshot_mention_limit"),
        ({"sources_capped": True, "complete": False}, "semantic_snapshot_source_limit"),
        ({"lineage_depth_exceeded": True, "complete": False}, "source_lineage_depth_limit"),
        ({"lineage_cycle_detected": True, "complete": False}, "source_lineage_cycle"),
        ({"lineage_incomplete": True, "complete": False}, "source_lineage_incomplete"),
        ({"complete": False}, "semantic_snapshot_incomplete"),
    ],
)
def test_step2_incomplete_or_capped_snapshot_fails_closed(
    pipeline, snapshot_kwargs, expected_reason
):
    scenario = _Scenario(pipeline[0], text=_FACT)
    snapshot = SemanticSnapshot(target=_TARGET, graph_generation=7, **snapshot_kwargs)
    catalog = _StubSnapshotCatalog(snapshot)
    result = scenario.run(snapshot_catalog=catalog)
    assert result.status == "hold" and result.reason == expected_reason
    assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION
    assert result.read_set is None


def test_step2_snapshot_unavailable_and_generation_drift_hold(pipeline):
    scenario = _Scenario(pipeline[0], text=_FACT)

    # 1. None snapshot -> hold with Step 2 policy_version
    res_none = scenario.run(snapshot_catalog=_StubSnapshotCatalog(None))
    assert res_none.status == "hold" and res_none.reason == "semantic_snapshot_unavailable"
    assert res_none.policy_version == HISTORY_ADMISSION_POLICY_VERSION

    # 2. Raised SemanticSnapshotUnavailable -> hold (never crashes)
    err_cat = _StubSnapshotCatalog(None)
    err_cat.error = SemanticSnapshotUnavailable("neo4j_read_failed")
    res_err = scenario.run(snapshot_catalog=err_cat)
    assert res_err.status == "hold" and res_err.reason == "neo4j_read_failed"
    assert res_err.policy_version == HISTORY_ADMISSION_POLICY_VERSION

    # 3. Step 1 vs Step 2 generation mismatch -> hold
    mismatch = _StubSnapshotCatalog(SemanticSnapshot(target=_TARGET, graph_generation=8))
    res_mismatch = scenario.run(snapshot_catalog=mismatch)
    assert res_mismatch.status == "hold" and res_mismatch.reason == "semantic_snapshot_stale"

    # 4. Post-Step-2 generation drift before return -> hold
    drift = _StubSnapshotCatalog(
        SemanticSnapshot(target=_TARGET, graph_generation=7), current_generation=8
    )
    res_drift = scenario.run(snapshot_catalog=drift)
    assert res_drift.status == "hold" and res_drift.reason == "semantic_snapshot_stale"


def test_step2_unauthorized_request_stops_before_snapshot_fetch(pipeline):
    scenario = _Scenario(pipeline[0], text=_FACT)
    catalog = _StubSnapshotCatalog(SemanticSnapshot(target=_TARGET, graph_generation=7))
    with pytest.raises(IntakeDeniedError):
        scenario.run(caller=_READ, snapshot_catalog=catalog)
    assert catalog.fetch_calls == 0 and catalog.generation_calls == 0


def test_step2_unrelated_archived_or_deleted_records_do_not_block_eligible_candidate(pipeline):
    scenario = _Scenario(pipeline[0], text=_FACT)
    archived = _stored_fact_record("mem-archived", lifecycle_state=LifecycleState.ARCHIVED)
    deleted = _stored_fact_record("mem-deleted", lifecycle_state=LifecycleState.DELETE_PENDING)
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(archived, deleted),
        sources=(_stored_source("src-existing-1"),),
    )
    catalog = _StubSnapshotCatalog(snapshot)
    result = scenario.run(snapshot_catalog=catalog)
    assert result.status == "eligible"
    assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION
    assert result.read_set is not None
    assert result.read_set.graph_generation == 7
    assert result.read_set.snapshot_digest == snapshot.digest()
    assert result.read_set.source_digest == result.source_digest
    assert _FACT not in repr(result)


def test_step2_durable_record_reference_validates_active_record_and_records_version(
    pipeline, monkeypatch
):
    _patch_ref_support(monkeypatch)
    scenario = _ref_scenario(pipeline[0], "mem-durable-1")
    target_record = _stored_fact_record("mem-durable-1", source_id="src-existing-1")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(target_record,),
        sources=(_stored_source("src-existing-1", digest="a" * 64),),
    )
    result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "eligible"
    (decision,) = result.decisions
    assert decision.disposition == "eligible"
    assert decision.durable_reference_ids == ("mem-durable-1",)
    assert result.read_set is not None
    assert result.read_set.record_versions == (
        ("mem-durable-1", record_version_digest(target_record)),
    )
    assert ("record", "mem-durable-1", "life:v1") in result.read_set.lifecycle_versions
    assert ("src-existing-1", "a" * 64) in result.read_set.source_lineage_versions


def test_step2_durable_reference_never_binds_to_local_candidate_id(pipeline, monkeypatch):
    _patch_ref_support(monkeypatch)
    scenario = _ref_scenario(pipeline[0], "local_same_id", include_local_same_id=True)
    snapshot = SemanticSnapshot(target=_TARGET, graph_generation=7, records=())
    result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(snapshot))
    citer = next(item for item in result.decisions if item.candidate_id == "citer")
    assert citer.disposition == "hold" and citer.reason == "durable_reference_not_found"
    assert not citer.durable_reference_ids


@pytest.mark.parametrize(
    ("record_kwargs", "lifecycle_override", "expected_reason"),
    [
        ({"record_type": RecordType.GENERIC.value}, None, "durable_reference_type_invalid"),
        (
            {"validation_state": ValidationState.NEEDS_REVIEW},
            None,
            "durable_reference_not_validated",
        ),
        (
            {"lifecycle_state": LifecycleState.ARCHIVED},
            (
                "record",
                "mem-target",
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
            "durable_reference_inactive",
        ),
        (
            {"lifecycle_state": LifecycleState.ACTIVE},
            (
                "record",
                "mem-target",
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
            "durable_reference_lifecycle_mismatch",
        ),
        (
            {"lifecycle_state": LifecycleState.ACTIVE},
            (
                "record",
                "mem-target",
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
                "mem-target",
                lambda d: LifecycleDecision(
                    d.target,
                    d.subject,
                    d.version,
                    "complete",
                    LifecycleState.ACTIVE,
                    True,
                    True,
                    True,
                ),
            ),
            "durable_reference_lifecycle_restricted",
        ),
        (
            {"lifecycle_state": LifecycleState.ACTIVE},
            (
                "source",
                "src-existing-1",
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
            "durable_reference_source_restricted",
        ),
    ],
)
def test_step2_durable_reference_lifecycle_and_type_guards(
    pipeline, monkeypatch, record_kwargs, lifecycle_override, expected_reason
):
    _patch_ref_support(monkeypatch)
    scenario = _ref_scenario(pipeline[0], "mem-target")
    if lifecycle_override is not None:
        kind, item_id, fn = lifecycle_override
        scenario.lifecycle_changes[(kind, item_id)] = fn
    target_record = _stored_fact_record("mem-target", **record_kwargs)
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(target_record,),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(snapshot))
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == expected_reason


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("NEO4J_PASSWORD"),
    reason="requires the Windows parser and the configured local Neo4j environment",
)
def test_m9_step2_batch1_live_neo4j_snapshot_bounds_and_zero_writes(tmp_path, monkeypatch):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    assert is_local_bolt_uri(uri), "M9 live integration only permits the approved local endpoint"
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    scope = f"m9-s2b1-scope-{uuid4().hex}"
    foreign_scope = f"m9-s2b1-foreign-{uuid4().hex}"
    graph_id = f"m9-s2b1-graph-{uuid4().hex}"
    target = ScopedGraph(scope, graph_id)
    writer = _caller(frozenset({scope}), Operation.MEMORY_WRITE)
    key = f"m9-s2b1-key-{uuid4().hex}"
    source_bytes = _turn(_FACT, source_id="s2b1-turn-1", speaker="Maya") + b"\r\n"
    digest = sha256(source_bytes).hexdigest()
    store = ContentAddressedFileStore(
        tmp_path / "m9-s2b1-store", repository_root=Path(__file__).parents[3]
    )

    mem1_id = f"mem-s2b1-1-{uuid4().hex}"
    mem2_id = f"mem-s2b1-2-{uuid4().hex}"
    src0_id = f"src-s2b1-0-{uuid4().hex}"
    src1_id = f"src-s2b1-1-{uuid4().hex}"
    src2_id = f"src-s2b1-2-{uuid4().hex}"
    cyc_a = f"src-s2b1-cyca-{uuid4().hex}"
    cyc_b = f"src-s2b1-cycb-{uuid4().hex}"
    broken_src = f"src-s2b1-broken-{uuid4().hex}"
    foreign_src_id = f"src-s2b1-foreign-{uuid4().hex}"

    rec1 = _stored_fact_record(mem1_id, scope_id=scope, source_id=src2_id)
    rec2 = _stored_fact_record(mem2_id, scope_id=scope, source_id=src2_id)
    src0 = _stored_source(src0_id, scope_id=scope)
    src1 = _stored_source(src1_id, scope_id=scope, parent_source_id=src0_id)
    src2 = _stored_source(src2_id, scope_id=scope, parent_source_id=src1_id)
    foreign_src = _stored_source(foreign_src_id, scope_id=foreign_scope, digest=digest)

    with GraphDatabase.driver(
        uri,
        auth=(os.environ.get("NEO4J_USERNAME", "neo4j"), os.environ["NEO4J_PASSWORD"]),
        telemetry_disabled=True,
    ) as driver:
        driver.verify_connectivity()
        constraints = {
            row["name"]
            for row in driver.execute_query(
                "SHOW CONSTRAINTS YIELD name RETURN name", database_=database
            ).records
        }
        assert {
            "intake_receipt_id_unique",
            "payload_lifecycle_guard_ref_unique",
            "memory_graph_id_unique",
            "memory_record_id_unique",
        } <= constraints

        repository = Neo4jIntakeRepository(driver, database=database)
        intake = SourceIntakeService(store, repository)
        catalog = Neo4jSemanticSnapshotCatalog(driver, database=database)

        def db_inventory():
            with driver.session(database=database) as session:
                nodes = session.run("MATCH (n) RETURN count(n) AS total").single(strict=True)[
                    "total"
                ]
                rels = session.run("MATCH ()-[r]->() RETURN count(r) AS total").single(strict=True)[
                    "total"
                ]
                return nodes, rels

        intake_id = None
        intake_source_id = None
        try:
            with driver.session(database=database) as session:
                session.run(
                    "CREATE (:MemoryGraph {graph_id: $graph, scope_id: $scope, "
                    "lifecycle_state: 'ACTIVE', directory_generation: 7, topic_key: $graph})",
                    graph=graph_id,
                    scope=scope,
                ).consume()
                for rec in (rec1, rec2):
                    session.run(
                        "CREATE (m:MemoryRecord) SET m = $props",
                        props=memory_record_properties(rec, graph_id=graph_id),
                    ).consume()
                link = MemoryHistoryLink(
                    link_kind=HistoryLinkKind.UPDATES,
                    graph_id=graph_id,
                    scope_id=scope,
                    prior_memory_id=mem1_id,
                    newer_memory_id=mem2_id,
                )
                _, link_props = memory_history_link_properties(
                    link,
                    prior_record=rec1,
                    newer_record=rec2,
                    prior_graph_id=graph_id,
                    newer_graph_id=graph_id,
                )
                session.run(
                    "MATCH (p:MemoryRecord {memory_id: $prior}), "
                    "(n:MemoryRecord {memory_id: $newer}) "
                    "CREATE (p)-[:UPDATES $props]->(n)",
                    prior=mem1_id,
                    newer=mem2_id,
                    props=link_props,
                ).consume()
                for src in (src0, src1, src2, foreign_src):
                    session.run(
                        "CREATE (s:SourceItem) SET s = $props",
                        props=source_item_properties(src),
                    ).consume()

            receipt = intake.accept(
                caller=writer,
                scope_id=scope,
                idempotency_key=key,
                stream=BytesIO(source_bytes),
                declared_media_type="application/jsonl",
                provenance=Provenance(
                    kind="conversation_turn",
                    actor_id=writer.principal.principal_id,
                    turn_id="s2b1-turn-1",
                    source_system="registered:live-s2b1",
                ),
                source_metadata={"filename": "s2b1.jsonl"},
            )
            intake_id, intake_source_id = receipt.intake_id, receipt.source_id
            post_setup_baseline = db_inventory()

            # 1. Complete fetch reads MemoryRecord, UPDATES edge, and scope-only SourceItem lineage
            #    while strictly excluding the foreign-scope SourceItem with the same digest.
            snap = catalog.fetch(
                target,
                candidate_source_id=intake_source_id,
                candidate_source_digest=digest,
                limits=SnapshotLimits(max_records=512, max_sources=512, max_lineage_depth=32),
                timeout=5.0,
            )
            assert snap is not None and snap.complete is True
            assert snap.graph_generation == 7
            assert {r.memory_id for r in snap.records} == {mem1_id, mem2_id}
            assert len(snap.history_edges) == 1
            assert snap.history_edges[0].prior_memory_id == mem1_id
            assert snap.history_edges[0].newer_memory_id == mem2_id
            source_ids = {s.source_id for s in snap.sources}
            assert {intake_source_id, src0_id, src1_id, src2_id} <= source_ids
            assert foreign_src_id not in source_ids

            # 2. Record overflow (2 records > max_records=1, detected via LIMIT 2) fails closed.
            rec_cap = catalog.fetch(
                target,
                candidate_source_id=intake_source_id,
                candidate_source_digest=digest,
                limits=SnapshotLimits(max_records=1, max_sources=512, max_lineage_depth=32),
                timeout=5.0,
            )
            assert (
                rec_cap is not None and rec_cap.records_capped is True and rec_cap.complete is False
            )

            # 3. Source overflow (4 sources > max_sources=2) fails closed.
            src_cap = catalog.fetch(
                target,
                candidate_source_id=intake_source_id,
                candidate_source_digest=digest,
                limits=SnapshotLimits(max_records=512, max_sources=2, max_lineage_depth=32),
                timeout=5.0,
            )
            assert (
                src_cap is not None and src_cap.sources_capped is True and src_cap.complete is False
            )

            # 4. Lineage depth overflow (2-hop chain > max_lineage_depth=1) fails closed.
            depth_cap = catalog.fetch(
                target,
                candidate_source_id=intake_source_id,
                candidate_source_digest=digest,
                limits=SnapshotLimits(max_records=512, max_sources=512, max_lineage_depth=1),
                timeout=5.0,
            )
            assert (
                depth_cap is not None
                and depth_cap.lineage_depth_exceeded is True
                and depth_cap.complete is False
            )

            # 5. End-to-end M9 AdmissionService with live snapshot catalog -> zero writes.
            def fact_proposals(units):
                (unit,) = units
                return (_propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id),)

            adapter = _Adapter(fact_proposals)
            parser = ParserService(intake, build_default_registry())
            extractor = ExtractionService(EvidenceVerificationService(intake, parser), adapter)
            resolver = _resolver(_catalog(generation=7))

            def authorize(caller, req_target, operation, purpose, *, timeout):
                assert req_target == target and purpose == "memory-write-admission" and timeout > 0
                return caller.access.model_copy(update={"operation": operation})

            def lifecycle(caller, req_target, subject, *, timeout):
                return LifecycleDecision(
                    req_target,
                    subject,
                    "live-s2b1:v1",
                    "complete",
                    LifecycleState.ACTIVE,
                    True,
                    True,
                    False,
                )

            def authorship(caller, key_obj, *, timeout):
                return AuthorshipDecision(
                    key_obj,
                    "user",
                    "live-s2b1:v1",
                    writer.principal,
                    "registered:live-s2b1",
                    "s2b1-turn-1",
                )

            service = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=authorize,
                lifecycle=lifecycle,
                authorship=authorship,
                review_mentions=_review,
                snapshot_catalog=catalog,
                utcnow=lambda: _NOW,
            )
            res = service.evaluate(caller=writer, target=target, intake_id=intake_id)
            assert res.status == "eligible"
            assert res.policy_version == HISTORY_ADMISSION_POLICY_VERSION
            assert res.read_set is not None and res.read_set.graph_generation == 7
            assert res.read_set.snapshot_digest == snap.digest()
            assert repository.get_receipt(intake_id).status == IntakeState.RECEIVED
            assert db_inventory() == post_setup_baseline

            # 6. History-edge and mention overflow in live Neo4j fail closed via LIMIT + 1.
            ent_id = f"ent-s2b1-{uuid4().hex}"
            with driver.session(database=database) as session:
                session.run(
                    """
                    MATCH (m1:MemoryRecord {memory_id: $m1, scope_id: $scope, graph_id: $graph})
                    MATCH (m2:MemoryRecord {memory_id: $m2, scope_id: $scope, graph_id: $graph})
                    CREATE (m1)-[:EXTENDS]->(m2)
                    CREATE (e:Entity {
                        entity_id: $ent, scope_id: $scope, graph_id: $graph,
                        canonical_name: 'Project Atlas', lifecycle_state: 'ACTIVE'
                    })
                    CREATE (m1)-[:MENTIONS {mention_index: 0, mention_text: 'Project Atlas'}]->(e)
                    CREATE (m2)-[:MENTIONS {mention_index: 0, mention_text: 'Project Atlas'}]->(e)
                    """,
                    m1=mem1_id,
                    m2=mem2_id,
                    ent=ent_id,
                    scope=scope,
                    graph=graph_id,
                ).consume()
            edge_cap = catalog.fetch(
                target,
                candidate_source_id=intake_source_id,
                candidate_source_digest=digest,
                limits=SnapshotLimits(max_history_edges=1),
                timeout=5.0,
            )
            assert (
                edge_cap is not None
                and edge_cap.history_edges_capped is True
                and edge_cap.complete is False
            )
            edge_hold = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=authorize,
                lifecycle=lifecycle,
                authorship=authorship,
                review_mentions=_review,
                snapshot_catalog=catalog,
                snapshot_limits=SnapshotLimits(max_history_edges=1),
                utcnow=lambda: _NOW,
            ).evaluate(caller=writer, target=target, intake_id=intake_id)
            assert (
                edge_hold.status == "hold"
                and edge_hold.reason == "semantic_snapshot_history_edge_limit"
            )

            mention_cap = catalog.fetch(
                target,
                candidate_source_id=intake_source_id,
                candidate_source_digest=digest,
                limits=SnapshotLimits(max_mentions=1),
                timeout=5.0,
            )
            assert (
                mention_cap is not None
                and mention_cap.mentions_capped is True
                and mention_cap.complete is False
            )
            mention_hold = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=authorize,
                lifecycle=lifecycle,
                authorship=authorship,
                review_mentions=_review,
                snapshot_catalog=catalog,
                snapshot_limits=SnapshotLimits(max_mentions=1),
                utcnow=lambda: _NOW,
            ).evaluate(caller=writer, target=target, intake_id=intake_id)
            assert (
                mention_hold.status == "hold"
                and mention_hold.reason == "semantic_snapshot_mention_limit"
            )

            # 7. Lineage cycle in Neo4j fails closed.
            with driver.session(database=database) as session:
                session.run(
                    "CREATE (s:SourceItem) SET s = $props",
                    props=source_item_properties(
                        _stored_source(cyc_a, scope_id=scope, parent_source_id=cyc_b)
                    ),
                ).consume()
                session.run(
                    "CREATE (s:SourceItem) SET s = $props",
                    props=source_item_properties(
                        _stored_source(cyc_b, scope_id=scope, parent_source_id=cyc_a)
                    ),
                ).consume()
            cyc_snap = catalog.fetch(
                target,
                candidate_source_id=cyc_a,
                candidate_source_digest=None,
                limits=SnapshotLimits(max_records=512, max_sources=512, max_lineage_depth=32),
                timeout=5.0,
            )
            assert (
                cyc_snap is not None
                and cyc_snap.lineage_cycle_detected is True
                and cyc_snap.complete is False
            )

            # 7. Missing / foreign-scope upstream lineage fails closed (lineage_incomplete).
            with driver.session(database=database) as session:
                session.run(
                    "CREATE (s:SourceItem) SET s = $props",
                    props=source_item_properties(
                        _stored_source(broken_src, scope_id=scope, parent_source_id=foreign_src_id)
                    ),
                ).consume()
            inc_snap = catalog.fetch(
                target,
                candidate_source_id=broken_src,
                candidate_source_digest=None,
                limits=SnapshotLimits(max_records=512, max_sources=512, max_lineage_depth=32),
                timeout=5.0,
            )
            assert (
                inc_snap is not None
                and inc_snap.lineage_incomplete is True
                and inc_snap.complete is False
            )
        finally:
            # Retain PayloadLifecycleGuard; DETACH DELETE only temporary test nodes.
            if intake_id is not None:
                driver.execute_query(
                    "MATCH (n:IntakeReceipt {intake_id: $intake_id, scope_id: $scope}) "
                    "DETACH DELETE n",
                    intake_id=intake_id,
                    scope=scope,
                    database_=database,
                )
            driver.execute_query(
                "MATCH (n:MemoryRecord) WHERE n.memory_id IN $ids DETACH DELETE n",
                ids=[mem1_id, mem2_id],
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:SourceItem) WHERE n.source_id IN $ids DETACH DELETE n",
                ids=[
                    sid
                    for sid in (
                        intake_source_id,
                        src0_id,
                        src1_id,
                        src2_id,
                        cyc_a,
                        cyc_b,
                        broken_src,
                        foreign_src_id,
                    )
                    if sid is not None
                ],
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:Entity {scope_id: $scope, graph_id: $graph_id}) DETACH DELETE n",
                scope=scope,
                graph_id=graph_id,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:MemoryGraph {graph_id: $graph_id, scope_id: $scope}) DETACH DELETE n",
                graph_id=graph_id,
                scope=scope,
                database_=database,
            )


def test_step2_iterative_lineage_checks_handle_deep_chains_without_recursion_error():
    deep_chain = {
        f"s-{i}": _stored_source(f"s-{i}", parent_source_id=(f"s-{i - 1}" if i > 0 else None))
        for i in range(1200)
    }
    assert _has_lineage_cycle(deep_chain) is False
    assert _exceeds_lineage_depth(deep_chain, 1000) is True
    assert _exceeds_lineage_depth(deep_chain, 1500) is False

    deep_cycle = dict(deep_chain)
    deep_cycle["s-0"] = _stored_source("s-0", parent_source_id="s-1199")
    assert _has_lineage_cycle(deep_cycle) is True


def test_step2_snapshot_digest_includes_mentions():
    snap_a = SemanticSnapshot(target=_TARGET, graph_generation=7, mentions=())
    snap_b = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        mentions=(StoredMention("mem-1", "ent-1", 0, "Project Atlas"),),
    )
    assert snap_a.digest() != snap_b.digest()


def test_step2_durable_reference_missing_supporting_source_holds(pipeline, monkeypatch):
    _patch_ref_support(monkeypatch)
    scenario = _ref_scenario(pipeline[0], "mem-missing-src")
    target_record = _stored_fact_record("mem-missing-src", source_id="src-not-in-snapshot")
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(target_record,),
        sources=(),
    )
    result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(snapshot))
    (decision,) = result.decisions
    assert decision.disposition == "hold" and decision.reason == "durable_reference_source_missing"


def test_step2_scope_mismatch_snapshot_holds(pipeline):
    scenario = _Scenario(pipeline[0], text=_FACT)
    foreign_target = ScopedGraph("foreign-scope", _TARGET.graph_id)
    for bad_snap in (
        SemanticSnapshot(target=foreign_target, graph_generation=7),
        SemanticSnapshot(
            target=_TARGET,
            graph_generation=7,
            records=(_stored_fact_record("mem-foreign", scope_id="foreign-scope"),),
        ),
        SemanticSnapshot(
            target=_TARGET,
            graph_generation=7,
            sources=(_stored_source("src-foreign", scope_id="foreign-scope"),),
        ),
    ):
        result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(bad_snap))
        assert result.status == "hold" and result.reason == "semantic_snapshot_scope_mismatch"
        assert result.policy_version == HISTORY_ADMISSION_POLICY_VERSION


def test_step2_partial_with_archived_ref_and_eligible_sibling_rechecks_cleanly(
    pipeline, monkeypatch
):
    _patch_ref_support(monkeypatch)
    scenario = _ref_scenario(pipeline[0], "mem-archived-ref", include_local_same_id=True)
    scenario.lifecycle_changes[("record", "mem-archived-ref")] = lambda d: LifecycleDecision(
        d.target, d.subject, d.version, "complete", LifecycleState.ARCHIVED, True, True, False
    )
    archived = _stored_fact_record(
        "mem-archived-ref", source_id="src-existing-1", lifecycle_state=LifecycleState.ARCHIVED
    )
    snapshot = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        records=(archived,),
        sources=(_stored_source("src-existing-1"),),
    )
    result = scenario.run(snapshot_catalog=_StubSnapshotCatalog(snapshot))
    assert result.status == "partial"
    by_id = {item.candidate_id: item for item in result.decisions}
    assert by_id["citer"].disposition == "hold"
    assert by_id["citer"].reason == "durable_reference_inactive"
    assert by_id["mem-archived-ref"].disposition == "eligible"
    assert result.read_set is not None and result.read_set.record_versions == ()


def test_step2_snapshot_rejects_uncapped_list_overflow_for_edges_and_mentions(pipeline):
    scenario = _Scenario(pipeline[0], text=_FACT)
    over_edges = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        history_edges=(
            HistoryEdge(HistoryLinkKind.UPDATES, "m1", "m2"),
            HistoryEdge(HistoryLinkKind.EXTENDS, "m2", "m3"),
        ),
    )
    res_edges = scenario.run(
        snapshot_catalog=_StubSnapshotCatalog(over_edges),
        snapshot_limits=SnapshotLimits(max_history_edges=1),
    )
    assert res_edges.status == "hold" and res_edges.reason == "semantic_snapshot_history_edge_limit"

    over_mentions = SemanticSnapshot(
        target=_TARGET,
        graph_generation=7,
        mentions=(
            StoredMention("m1", "e1", 0, "A"),
            StoredMention("m2", "e2", 0, "B"),
        ),
    )
    res_mentions = scenario.run(
        snapshot_catalog=_StubSnapshotCatalog(over_mentions),
        snapshot_limits=SnapshotLimits(max_mentions=1),
    )
    assert (
        res_mentions.status == "hold" and res_mentions.reason == "semantic_snapshot_mention_limit"
    )


def test_step2_propagate_holds_clears_durable_refs_and_filters_read_set():
    from memory_service.core.admission.contracts import CandidateAdmission
    from memory_service.core.admission.service import _propagate_step2_holds

    decisions = (
        CandidateAdmission("ext-1", "parent", "hold", "durable_reference_not_found"),
        CandidateAdmission(
            "ext-1",
            "child",
            "eligible",
            "evidence_and_authorship_verified",
            dependency_ids=("parent",),
            durable_reference_ids=("mem-good",),
        ),
    )
    propagated = _propagate_step2_holds(decisions)
    child = propagated[1]
    assert child.disposition == "hold" and child.reason == "dependency_target_held"
    assert child.dependency_ids == () and child.durable_reference_ids == ()
