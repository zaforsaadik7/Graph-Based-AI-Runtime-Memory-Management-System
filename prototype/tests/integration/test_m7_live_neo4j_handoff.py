"""Run the M7 offline candidate handoff from an actual M5 Neo4j receipt."""

import os
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from neo4j import GraphDatabase

from memory_service.core.contracts import IntakeState, Operation, Provenance
from memory_service.core.extraction.evidence import EvidenceVerificationService
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.source_intake import IntakeDeniedError, SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore

from .test_m7_evidence_verification import _turn
from .test_m7_offline_extraction import _FACT, _body, _fact_payload, _propose
from .test_m7_provider_recovery import _recovery, _response
from .test_neo4j_source_intake import _caller


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("NEO4J_PASSWORD"),
    reason="requires the Windows parser and the configured local Neo4j environment",
)
def test_m7_handoff_from_live_neo4j_preserves_source_and_stops_before_graph_writes(tmp_path):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    assert is_local_bolt_uri(uri), "M7 integration only permits the approved local endpoint"
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    scope = f"m7-live-scope-{uuid4().hex}"
    writer = _caller(frozenset({scope}))
    reader = _caller(frozenset({scope}), Operation.RECORD_READ)
    outsider = _caller(frozenset({"unrelated-m7-test-scope"}), Operation.RECORD_READ)
    key = f"m7-live-key-{uuid4().hex}"
    intake_id = stable_application_id(
        "intake",
        writer.principal.issuer,
        writer.principal.principal_id,
        writer.principal.client_id,
        Operation.MEMORY_WRITE.value,
        key,
    )
    source_id = stable_application_id("source", intake_id)
    source_bytes = _turn(_FACT, source_id="saved-turn-1", speaker="মায়া") + b"\r\n"
    digest = sha256(source_bytes).hexdigest()
    store = ContentAddressedFileStore(
        tmp_path / "m7-live-source-store",
        repository_root=Path(__file__).parents[3],
    )
    payload_ref = store.payload_ref(scope, digest)
    calls = []

    def offline_candidate(request, context):
        (unit,) = request.units
        calls.append(unit.unit_id)
        candidate = _propose("fact_claim", _FACT, _fact_payload(), unit_id=unit.unit_id)
        return _response(body=_body(candidate))(request, context)

    with GraphDatabase.driver(
        uri,
        auth=(os.environ.get("NEO4J_USERNAME", "neo4j"), os.environ["NEO4J_PASSWORD"]),
        telemetry_disabled=True,
    ) as driver:
        repository = Neo4jIntakeRepository(driver, database=database)
        intake = SourceIntakeService(store, repository)
        evidence = EvidenceVerificationService(
            intake, ParserService(intake, build_default_registry())
        )
        recovery = _recovery(offline_candidate, evidence=evidence)

        def inventory():
            with driver.session(database=database) as session:
                return (
                    session.run("MATCH (n) RETURN count(n) AS total").single(strict=True)["total"],
                    session.run("MATCH ()-[r]->() RETURN count(r) AS total").single(strict=True)[
                        "total"
                    ],
                )

        try:
            receipt = intake.accept(
                caller=writer,
                scope_id=scope,
                idempotency_key=key,
                stream=BytesIO(source_bytes),
                declared_media_type="application/jsonl",
                provenance=Provenance(kind="m7_handoff_test"),
                source_metadata={"filename": "conversation.jsonl"},
            )
            assert (receipt.intake_id, receipt.source_id) == (intake_id, source_id)
            assert repository.get_receipt(intake_id) == receipt
            before = inventory()
            with pytest.raises(IntakeDeniedError):
                recovery.start(caller=outsider, intake_id=intake_id, scope_id=scope)
            assert not calls

            result = recovery.start(caller=reader, intake_id=intake_id, scope_id=scope)
            assert result.status == "complete" and result.wire_sends == 1
            assert result.handle.parser_run_id == receipt.processing_run_id
            assert (result.handle.source_id, result.handle.source_digest) == (source_id, digest)
            (handoff,) = result.newly_eligible
            (citation,) = handoff.candidate.citations
            start, end = (citation.locator.coordinates[key] for key in ("byte_start", "byte_end"))
            assert source_bytes[start:end] == _FACT.encode("utf-8")
            assert handoff.candidate.canonical_label == "USES"
            readback = intake.read_source(caller=reader, source_id=source_id, scope_id=scope)
            with readback.stream as stream:
                assert stream.read() == source_bytes
            assert readback.item.source_metadata["filename"] == "conversation.jsonl"
            assert readback.item.declared_media_type == "application/jsonl"
            assert repository.get_receipt(intake_id).status == IntakeState.RECEIVED
            assert inventory() == before
        finally:
            driver.execute_query(
                "MATCH (n:IntakeReceipt {intake_id: $intake_id, scope_id: $scope}) DELETE n",
                intake_id=intake_id,
                scope=scope,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:SourceItem {source_id: $source_id, scope_id: $scope}) DELETE n",
                source_id=source_id,
                scope=scope,
                database_=database,
            )
            driver.execute_query(
                "MATCH (n:PayloadLifecycleGuard {payload_ref: $payload_ref}) DELETE n",
                payload_ref=payload_ref,
                database_=database,
            )
