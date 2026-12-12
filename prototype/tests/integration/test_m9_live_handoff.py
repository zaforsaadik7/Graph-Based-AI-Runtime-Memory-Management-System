"""End-to-end M5-to-M9 Windows and live Neo4j handoff verification for Step 1."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.admission.contracts import AuthorshipDecision, LifecycleDecision
from memory_service.core.admission.service import AdmissionService
from memory_service.core.contracts import (
    IntakeState,
    LifecycleState,
    Operation,
    Provenance,
)
from memory_service.core.entity_resolution.identity_evidence import IdentityAnchor, MentionReview
from memory_service.core.entity_resolution.models import ScopedGraph
from memory_service.core.entity_resolution.neo4j_catalog import Neo4jEntityCatalog
from memory_service.core.entity_resolution.resolution import IdentityOutcome, IdentityResolver
from memory_service.core.entity_resolution.search import CandidateSearch
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.extraction.service import ExtractionService
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m7_evidence_verification import _READ, _SCOPE, _turn
from .test_m7_evidence_verification import pipeline as pipeline
from .test_m7_offline_extraction import (
    _EXACT,
    _FACT,
    _PLAN,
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
from .test_m9_dependency_and_graph_checks import _COMPLETED
from .test_m9_preliminary_admission import _NOW, _Adapter, _Scenario
from .test_neo4j_source_intake import _caller

_WINDOWS_ONLY = pytest.mark.skipif(
    os.name != "nt",
    reason="requires the isolated Windows parser boundary",
)


def _assert_readback(
    intake: SourceIntakeService,
    *,
    source_id: str,
    expected_digest: str,
    expected_filename: str,
    expected_media_type: str,
    caller=_READ,
    scope_id: str = _SCOPE,
) -> bytes:
    readback = intake.read_source(caller=caller, source_id=source_id, scope_id=scope_id)
    with readback.stream as stream:
        raw = stream.read()
    assert sha256(raw).hexdigest() == expected_digest
    assert readback.item.content_digest.value == expected_digest
    assert readback.item.source_metadata["filename"] == expected_filename
    assert readback.item.declared_media_type == expected_media_type
    return raw


def _assert_authorship_slice(decision, raw_bytes: bytes, expected_text: str) -> None:
    assert decision.authorship is not None and decision.authorship.role == "user"
    coords = decision.authorship.key.locator.coordinates
    start, end = coords["byte_start"], coords["byte_end"]
    assert raw_bytes[start:end] == expected_text.encode("utf-8")


@_WINDOWS_ONLY
def test_windows_m5_to_m9_fact_claim_handoff(pipeline):
    intake, _ = pipeline
    scenario = _Scenario(intake, text=_FACT, real_windows=True)
    result = scenario.run()
    assert scenario.adapter.calls == 1
    assert result.status == "eligible"
    assert result.source_coverage == "complete"
    (decision,) = result.decisions
    assert (decision.candidate_id, decision.disposition, decision.reason) == (
        "fact",
        "eligible",
        "evidence_and_authorship_verified",
    )
    assert decision.graph_generation == 7
    assert len(decision.identities) == 2
    raw = _assert_readback(
        intake,
        source_id=scenario.receipt.source_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(decision, raw, _FACT)


@_WINDOWS_ONLY
def test_windows_m5_to_m9_event_and_completed_plan_handoff_test_only_registry(pipeline):
    """Exercise Event and completed GoalOrPlan under the test-only transfer registry."""
    intake, _ = pipeline

    def event_and_completed_plan(units):
        (unit,) = units
        return (
            _transfer_fact(unit.text, valid_time=_EXACT, unit_id=unit.unit_id),
            _event(unit.text, unit_id=unit.unit_id),
            _plan(unit.text, completed=True, unit_id=unit.unit_id),
        )

    scenario = _Scenario(
        intake,
        text=_COMPLETED,
        proposals=event_and_completed_plan,
        real_windows=True,
    )
    scenario.extractor = ExtractionService(
        scenario.extractor._evidence,
        scenario.adapter,
        relation_registry=_TRANSFER_REGISTRY,
    )
    result = scenario.run()
    assert scenario.adapter.calls == 1
    assert result.status == "eligible"
    assert result.source_coverage == "complete"
    by_id = {item.candidate_id: item for item in result.decisions}
    assert tuple(by_id) == ("claim", "event", "plan")
    assert all(item.disposition == "eligible" for item in by_id.values())
    assert {item.graph_generation for item in by_id.values()} == {7}
    assert all(len(item.identities) == 2 for item in by_id.values())
    assert by_id["event"].dependency_ids == ("claim",)
    assert by_id["plan"].dependency_ids == ("event",)
    raw = _assert_readback(
        intake,
        source_id=scenario.receipt.source_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    for item in by_id.values():
        _assert_authorship_slice(item, raw, _COMPLETED)


@_WINDOWS_ONLY
def test_windows_m5_to_m9_preference_handoff(pipeline):
    intake, _ = pipeline

    def preference_proposal(units):
        (unit,) = units
        return (_preference(unit.text, unit_id=unit.unit_id),)

    scenario = _Scenario(
        intake,
        text=_PREFERENCE,
        proposals=preference_proposal,
        real_windows=True,
    )
    result = scenario.run()
    assert scenario.adapter.calls == 1
    assert result.status == "eligible"
    assert result.source_coverage == "complete"
    (decision,) = result.decisions
    assert (decision.candidate_id, decision.disposition, decision.reason) == (
        "preference",
        "eligible",
        "evidence_and_authorship_verified",
    )
    assert decision.graph_generation == 7
    assert len(decision.identities) == 1
    raw = _assert_readback(
        intake,
        source_id=scenario.receipt.source_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(decision, raw, _PREFERENCE)


@_WINDOWS_ONLY
def test_windows_m5_to_m9_intended_goal_or_plan_handoff(pipeline):
    intake, _ = pipeline

    def intended_plan_proposal(units):
        (unit,) = units
        return (_plan(unit.text, completed=False, unit_id=unit.unit_id),)

    scenario = _Scenario(
        intake,
        text=_PLAN,
        proposals=intended_plan_proposal,
        real_windows=True,
    )
    result = scenario.run()
    assert scenario.adapter.calls == 1
    assert result.status == "eligible"
    assert result.source_coverage == "complete"
    (decision,) = result.decisions
    assert (decision.candidate_id, decision.disposition, decision.reason) == (
        "plan",
        "eligible",
        "evidence_and_authorship_verified",
    )
    assert decision.graph_generation == 7
    assert len(decision.identities) == 2
    raw = _assert_readback(
        intake,
        source_id=scenario.receipt.source_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    _assert_authorship_slice(decision, raw, _PLAN)


@_WINDOWS_ONLY
def test_windows_m5_to_m9_generic_parser_fallback_handoff(pipeline):
    intake, _ = pipeline
    scenario = _Scenario(intake, binary=True, real_windows=True)
    result = scenario.run()
    assert result.status == "source_only"
    assert result.source_coverage == "incomplete"
    assert scenario.adapter.calls == 0
    (decision,) = result.decisions
    assert decision.candidate_id is None
    assert (decision.disposition, decision.reason) == (
        "source_only",
        "original_source_preserved",
    )
    raw = _assert_readback(
        intake,
        source_id=scenario.receipt.source_id,
        expected_digest=result.source_digest,
        expected_filename="input.bin",
        expected_media_type="application/octet-stream",
    )
    assert raw == b"\x00\xfe\x03"


@_WINDOWS_ONLY
def test_windows_m5_to_m9_generic_model_fallback_handoff(pipeline):
    intake, _ = pipeline

    def generic_proposal(units):
        (unit,) = units
        return (
            _propose(
                "generic",
                unit.text,
                {"reason": "source_only"},
                candidate_id="generic_fallback",
                unit_id=unit.unit_id,
            ),
        )

    scenario = _Scenario(
        intake,
        text=_TRANSFER,
        proposals=generic_proposal,
        real_windows=True,
    )
    result = scenario.run()
    assert scenario.adapter.calls == 1
    assert result.status == "source_only"
    assert result.source_coverage == "incomplete"
    (decision,) = result.decisions
    assert (decision.candidate_id, decision.disposition, decision.reason) == (
        "generic_fallback",
        "source_only",
        "original_source_preserved",
    )
    raw = _assert_readback(
        intake,
        source_id=scenario.receipt.source_id,
        expected_digest=result.source_digest,
        expected_filename="input.jsonl",
        expected_media_type="application/jsonl",
    )
    assert _TRANSFER.encode("utf-8") in raw


@_WINDOWS_ONLY
def test_windows_m9_unauthorized_request_stops_before_parsing_or_extraction(pipeline, monkeypatch):
    intake, _ = pipeline
    scenario = _Scenario(intake, text=_FACT, real_windows=True)
    parser_calls = 0
    original_parse = ParserService.parse_accepted_source

    def spy_parse(self, *args, **kwargs):
        nonlocal parser_calls
        parser_calls += 1
        return original_parse(self, *args, **kwargs)

    monkeypatch.setattr(ParserService, "parse_accepted_source", spy_parse)
    foreign = _caller(frozenset({"unrelated-m9-scope"}), Operation.MEMORY_WRITE)

    with pytest.raises(IntakeDeniedError):
        scenario.run(caller=foreign)
    assert parser_calls == 0 and scenario.adapter.calls == 0
    assert not scenario.lifecycle_reads and not scenario.proofs

    with pytest.raises(IntakeDeniedError):
        scenario.run(caller=_READ)
    assert parser_calls == 0 and scenario.adapter.calls == 0
    assert not scenario.lifecycle_reads and not scenario.proofs


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("NEO4J_PASSWORD"),
    reason="requires the Windows parser and the configured local Neo4j environment",
)
def test_m9_handoff_from_live_neo4j_preserves_source_and_holds_without_writes(
    tmp_path, monkeypatch
):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    assert is_local_bolt_uri(uri), "M9 live integration only permits the approved local endpoint"
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    scope = f"m9-live-scope-{uuid4().hex}"
    graph_id = f"m9-live-graph-{uuid4().hex}"
    target = ScopedGraph(scope, graph_id)
    entity_id = f"m9-live-entity-{uuid4().hex}"
    writer = _caller(frozenset({scope}), Operation.MEMORY_WRITE)
    reader = _caller(frozenset({scope}), Operation.RECORD_READ)
    outsider = _caller(frozenset({"unrelated-m9-live-scope"}), Operation.MEMORY_WRITE)
    key = f"m9-live-key-{uuid4().hex}"
    intake_id = stable_application_id(
        "intake",
        writer.principal.issuer,
        writer.principal.principal_id,
        writer.principal.client_id,
        Operation.MEMORY_WRITE.value,
        key,
    )
    source_id = stable_application_id("source", intake_id)
    source_bytes = _turn(_FACT, source_id="live-turn-1", speaker="Maya") + b"\r\n"
    digest = sha256(source_bytes).hexdigest()
    store = ContentAddressedFileStore(
        tmp_path / "m9-live-source-store",
        repository_root=Path(__file__).parents[3],
    )

    def fact_proposals(units):
        (unit,) = units
        return (_propose("fact_claim", unit.text, _fact_payload(), unit_id=unit.unit_id),)

    adapter = _Adapter(fact_proposals)

    def live_review(caller, requested_target, mentions, *, timeout):
        assert caller.access.operation == Operation.RECORD_READ and timeout > 0
        return {
            item.mention_id: MentionReview(
                item.mention_id,
                IdentityAnchor(
                    requested_target,
                    item.source_id,
                    item.source_digest,
                    "live-fixture:origin",
                    item.locator,
                    item.selector_version,
                ),
                "project",
                distinct_named_entity=True,
            )
            for item in mentions
        }

    def authorize(caller, requested_target, operation, purpose, *, timeout):
        assert requested_target == target and purpose == "memory-write-admission" and timeout > 0
        if caller.principal != writer.principal or scope not in caller.access.allowed_scope_ids:
            raise IntakeDeniedError("unauthorized caller for live M9 handoff")
        return caller.access.model_copy(update={"operation": operation})

    def active_lifecycle(caller, requested_target, subject, *, timeout):
        assert caller.access.operation == Operation.RECORD_READ and timeout > 0
        return LifecycleDecision(
            requested_target,
            subject,
            "live-fixture:v1",
            "complete",
            LifecycleState.ACTIVE,
            True,
            True,
            False,
        )

    def unknown_lifecycle(caller, requested_target, subject, *, timeout):
        assert caller.access.operation == Operation.RECORD_READ and timeout > 0
        return LifecycleDecision(
            requested_target,
            subject,
            "live-unknown:v1",
            "unknown",
            LifecycleState.ACTIVE,
            True,
            True,
            False,
        )

    def authorship(caller, key_obj, *, timeout):
        assert caller.access.operation == Operation.RECORD_READ and timeout > 0
        return AuthorshipDecision(
            key_obj,
            "user",
            "live-authorship:v1",
            writer.principal,
            "registered:live-test",
            "live-turn-1",
        )

    parser_calls = 0
    original_parse = ParserService.parse_accepted_source

    def spy_parse(self, *args, **kwargs):
        nonlocal parser_calls
        parser_calls += 1
        return original_parse(self, *args, **kwargs)

    monkeypatch.setattr(ParserService, "parse_accepted_source", spy_parse)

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
        indexes = {
            row["name"]
            for row in driver.execute_query(
                "SHOW INDEXES YIELD name RETURN name", database_=database
            ).records
        }
        assert {
            "intake_receipt_id_unique",
            "payload_lifecycle_guard_ref_unique",
            "memory_graph_id_unique",
            "entity_id_unique",
        } <= constraints
        assert "source_payload_ref" in indexes

        repository = Neo4jIntakeRepository(driver, database=database)
        intake = SourceIntakeService(store, repository)
        parser = ParserService(intake, build_default_registry())
        evidence = EvidenceVerificationService(intake, parser)
        extractor = ExtractionService(evidence, adapter)
        catalog = Neo4jEntityCatalog(driver, database=database)
        search = CandidateSearch(
            catalog,
            refresh_access=lambda caller, _target: caller.access,
            utcnow=lambda: datetime.now(UTC),
        )
        resolver = IdentityResolver(search)
        observed_batches = []
        original_resolve = resolver.resolve

        def spy_resolve(*args, **kwargs):
            batch = original_resolve(*args, **kwargs)
            observed_batches.append(batch)
            return batch

        monkeypatch.setattr(resolver, "resolve", spy_resolve)

        def db_inventory():
            with driver.session(database=database) as session:
                nodes = session.run("MATCH (n) RETURN count(n) AS total").single(strict=True)[
                    "total"
                ]
                rels = session.run("MATCH ()-[r]->() RETURN count(r) AS total").single(strict=True)[
                    "total"
                ]
                scoped = session.run(
                    "MATCH (n) WHERE n.scope_id = $scope "
                    "RETURN labels(n) AS labels, properties(n) AS props "
                    "ORDER BY labels, n.source_id, n.intake_id, n.graph_id, n.entity_id",
                    scope=scope,
                ).data()
                return nodes, rels, scoped

        try:
            with driver.session(database=database) as session:
                session.run(
                    "CREATE (:MemoryGraph {graph_id: $graph, scope_id: $scope, "
                    "lifecycle_state: 'ACTIVE', directory_generation: 5, topic_key: $graph})",
                    graph=graph_id,
                    scope=scope,
                ).consume()
                session.run(
                    "CREATE (:Entity {entity_id: $entity, graph_id: $graph, scope_id: $scope, "
                    "canonical_name: 'Project Atlas', aliases: ['Atlas'], "
                    "entity_type: 'project', resolution_state: 'resolved'})",
                    entity=entity_id,
                    graph=graph_id,
                    scope=scope,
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
                    turn_id="live-turn-1",
                    source_system="registered:live-test",
                ),
                source_metadata={"filename": "live_handoff.jsonl"},
            )
            assert (receipt.intake_id, receipt.source_id) == (intake_id, source_id)
            assert repository.get_receipt(intake_id) == receipt

            # Post-intake baseline: M9 must not write anything to Neo4j.
            post_intake_baseline = db_inventory()

            live_service = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=authorize,
                lifecycle=active_lifecycle,
                authorship=authorship,
                review_mentions=live_review,
                utcnow=lambda: _NOW,
            )

            # 1. Unauthorized requests stop before parsing or extraction.
            with pytest.raises(IntakeDeniedError):
                live_service.evaluate(caller=outsider, target=target, intake_id=intake_id)
            with pytest.raises(IntakeDeniedError):
                live_service.evaluate(caller=reader, target=target, intake_id=intake_id)
            assert parser_calls == 0 and adapter.calls == 0

            # 2. Unknown live lifecycle policy fails closed before parsing or extraction.
            unknown_lifecycle_service = AdmissionService(
                intake,
                extractor,
                resolver,
                authorize=authorize,
                lifecycle=unknown_lifecycle,
                authorship=authorship,
                review_mentions=live_review,
                utcnow=lambda: _NOW,
            )
            unknown_result = unknown_lifecycle_service.evaluate(
                caller=writer, target=target, intake_id=intake_id
            )
            assert (unknown_result.status, unknown_result.reason) == (
                "hold",
                "lifecycle_coverage_incomplete",
            )
            assert parser_calls == 0 and adapter.calls == 0

            # 3. Live Neo4jEntityCatalog lacks rich identity metadata -> clear fail-closed hold.
            live_result = live_service.evaluate(caller=writer, target=target, intake_id=intake_id)
            assert parser_calls == 1 and adapter.calls == 1
            assert live_result.status == "hold"
            assert live_result.source_coverage == "complete"
            assert live_result.source_id == source_id
            assert live_result.source_digest == digest
            (decision,) = live_result.decisions
            assert (decision.candidate_id, decision.disposition, decision.reason) == (
                "fact",
                "hold",
                "identity_evidence_unverified",
            )
            _assert_authorship_slice(decision, source_bytes, _FACT)
            (batch,) = observed_batches
            assert batch.fence.generation == 5
            assert not batch.fence.covered_entity_types
            assert {item.outcome for item in batch.decisions} == {IdentityOutcome.UNRESOLVED}
            assert {item.reason for item in batch.decisions} == {"identity_coverage_unavailable"}

            # 4. Authorized original-source readback preserves exact bytes and metadata.
            read_bytes = _assert_readback(
                intake,
                source_id=source_id,
                expected_digest=digest,
                expected_filename="live_handoff.jsonl",
                expected_media_type="application/jsonl",
                caller=reader,
                scope_id=scope,
            )
            assert read_bytes == source_bytes
            assert repository.get_receipt(intake_id).status == IntakeState.RECEIVED

            # 5. Graph state is completely unchanged after parsing and M9 admission.
            assert db_inventory() == post_intake_baseline
        finally:
            # Remove only test receipt, source, and temporary graph/entity nodes.
            # Retain PayloadLifecycleGuard to preserve intake/cleanup serialization.
            driver.execute_query(
                "MATCH (n:IntakeReceipt {intake_id: $intake_id, scope_id: $scope}) DETACH DELETE n",
                intake_id=intake_id,
                scope=scope,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:SourceItem {source_id: $source_id, scope_id: $scope}) DETACH DELETE n",
                source_id=source_id,
                scope=scope,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:Entity {entity_id: $entity_id, scope_id: $scope}) DETACH DELETE n",
                entity_id=entity_id,
                scope=scope,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:MemoryGraph {graph_id: $graph_id, scope_id: $scope}) DETACH DELETE n",
                graph_id=graph_id,
                scope=scope,
                database_=database,
            )
