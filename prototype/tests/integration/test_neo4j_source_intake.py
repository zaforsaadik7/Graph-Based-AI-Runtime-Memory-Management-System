"""Requires the approved local Neo4j instance and the M5 migration."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from threading import Barrier, Lock

import pytest
from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError

from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    EffectiveAccess,
    IntakeState,
    Operation,
    PrincipalContext,
    Provenance,
)
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.source_intake import (
    IdempotencyConflictError,
    SourceIntakeService,
)
from memory_service.core.source_reconciliation import SourceReconciler
from memory_service.core.source_store import ContentAddressedFileStore

pytestmark = pytest.mark.skipif(
    not os.environ.get("NEO4J_PASSWORD"),
    reason="M5 database integration needs the local Neo4j environment",
)


def _caller(scopes: frozenset[str]) -> CallerContext:
    principal = PrincipalContext(
        principal_id="m5-integration-user",
        client_id="m5-integration-client",
        issuer="https://identity.example.test",
    )
    access = EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=principal,
        operation=Operation.MEMORY_WRITE,
        allowed_scope_ids=scopes,
        policy_version="m5-test-policy",
        grant_epoch="m5-test-grant",
        evaluated_at=datetime.now(UTC),
        reason_code="m5_test_allow",
    )
    return CallerContext(
        request_id=f"request-{uuid.uuid4().hex}", principal=principal, access=access
    )


class _FirstLookupBarrier:
    def __init__(self, repository, participants: int) -> None:
        self.repository = repository
        self.barrier = Barrier(participants)
        self.participants = participants
        self.count = 0
        self.lock = Lock()

    def get_receipt(self, intake_id):
        with self.lock:
            wait = self.count < self.participants
            self.count += 1
        if wait:
            self.barrier.wait(timeout=20)
        return self.repository.get_receipt(intake_id)

    def save_receipt_and_source(self, receipt, source):
        return self.repository.save_receipt_and_source(receipt, source)

    def get_source(self, source_id, scope_id):
        return self.repository.get_source(source_id, scope_id)


def test_m5_receipt_source_commit_replay_conflict_and_rollback(tmp_path):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    repository_root = Path(__file__).parents[3]
    scope_id = f"m5-scope-{uuid.uuid4().hex}"
    other_scope_id = f"m5-scope-{uuid.uuid4().hex}"
    caller = _caller(frozenset({scope_id, other_scope_id}))
    key = f"m5-key-{uuid.uuid4().hex}"
    racing_key = f"m5-race-{uuid.uuid4().hex}"
    intake_id = stable_application_id(
        "intake",
        caller.principal.issuer,
        caller.principal.principal_id,
        caller.principal.client_id,
        Operation.MEMORY_WRITE.value,
        key,
    )

    with GraphDatabase.driver(
        uri,
        auth=(username, password),
        database=database,
        telemetry_disabled=True,
    ) as driver:
        driver.verify_connectivity()
        constraints = {
            row["name"]
            for row in driver.execute_query(
                "SHOW CONSTRAINTS YIELD name RETURN name", database=database
            ).records
        }
        indexes = {
            row["name"]
            for row in driver.execute_query(
                "SHOW INDEXES YIELD name RETURN name", database=database
            ).records
        }
        assert "intake_receipt_id_unique" in constraints
        assert "intake_scope_status_received" in indexes
        assert "source_payload_ref" in indexes

        query_plan = driver.execute_query(
            "EXPLAIN MATCH (n:SourceItem {payload_ref: $payload_ref}) "
            "RETURN n.source_id AS source_id LIMIT 1",
            payload_ref="filecas://" + "a" * 64 + "/" + "b" * 64,
            database=database,
        ).summary.plan
        operators = _plan_operators(query_plan)
        assert any("NodeIndexSeek" in operator for operator in operators), operators

        repository = Neo4jIntakeRepository(driver, database=database)
        store = ContentAddressedFileStore(
            tmp_path / "source-store",
            repository_root=repository_root,
            max_source_bytes=1024,
        )
        service = SourceIntakeService(store, repository)
        racing_intake_id = stable_application_id(
            "intake",
            caller.principal.issuer,
            caller.principal.principal_id,
            caller.principal.client_id,
            Operation.MEMORY_WRITE.value,
            racing_key,
        )
        payload = b"exact original source\x00\xff"
        try:
            first = service.accept(
                caller=caller,
                scope_id=scope_id,
                idempotency_key=key,
                stream=BytesIO(payload),
                declared_media_type="application/octet-stream",
                provenance=Provenance(kind="m5-integration"),
            )
            replay = service.accept(
                caller=caller,
                scope_id=scope_id,
                idempotency_key=key,
                stream=BytesIO(payload),
                declared_media_type="application/octet-stream",
                provenance=Provenance(kind="m5-integration"),
            )
            assert first == replay
            assert first.status == IntakeState.RECEIVED

            read_access = caller.model_copy(
                update={
                    "access": caller.access.model_copy(update={"operation": Operation.RECORD_READ})
                }
            )
            with service.read_source(
                caller=read_access, source_id=first.source_id, scope_id=scope_id
            ).stream as source_stream:
                assert source_stream.read() == payload

            with pytest.raises(IdempotencyConflictError):
                service.accept(
                    caller=caller,
                    scope_id=scope_id,
                    idempotency_key=key,
                    stream=BytesIO(b"different"),
                    declared_media_type="application/octet-stream",
                    provenance=Provenance(kind="m5-integration"),
                )
            with pytest.raises(IdempotencyConflictError):
                service.accept(
                    caller=caller,
                    scope_id=other_scope_id,
                    idempotency_key=key,
                    stream=BytesIO(payload),
                    declared_media_type="application/octet-stream",
                    provenance=Provenance(kind="m5-integration"),
                )

            racing_service = SourceIntakeService(
                store, _FirstLookupBarrier(repository, participants=4)
            )

            def submit_duplicate(_):
                return racing_service.accept(
                    caller=caller,
                    scope_id=scope_id,
                    idempotency_key=racing_key,
                    stream=BytesIO(payload),
                    declared_media_type="application/octet-stream",
                    provenance=Provenance(kind="m5-race-test"),
                )

            with ThreadPoolExecutor(max_workers=4) as executor:
                racing_receipts = list(executor.map(submit_duplicate, range(4)))
            assert all(item == racing_receipts[0] for item in racing_receipts)

            stored_source = repository.get_source(first.source_id, scope_id)
            assert stored_source is not None
            assert stored_source.content_digest is not None
            assert stored_source.content_digest.value
            assert repository.get_receipt(intake_id) == first

            orphan = store.publish(store.stage(scope_id, BytesIO(b"orphan candidate")))
            orphan_path = (
                store.root / orphan.payload_ref.split("/")[2] / orphan.digest[:2] / orphan.digest
            )
            os.utime(orphan_path, (1, 1))
            abandoned_stage = store.stage(scope_id, BytesIO(b"abandoned stage"))
            abandoned_stage.lease.__exit__(None, None, None)
            os.utime(abandoned_stage.staging_path, (1, 1))
            reconciler = SourceReconciler(store, repository)
            manifest = reconciler.create_manifest().manifest
            assert [item.payload_ref for item in manifest.objects] == [orphan.payload_ref]
            assert [item.name for item in manifest.staging_files] == [
                abandoned_stage.staging_path.name
            ]
            assert repository.has_payload_reference(stored_source.payload_ref)
            applied = reconciler.apply_manifest(manifest)
            assert applied.objects_deleted == 1
            assert applied.staging_files_deleted == 1
            assert not orphan_path.exists()
            assert not abandoned_stage.staging_path.exists()
            assert store.verify(scope_id, stored_source.content_digest.value) == len(payload)

            conflicting_receipt = first.model_copy(
                update={
                    "intake_id": f"conflict-{uuid.uuid4().hex}",
                    "source_id": first.source_id,
                    "request_fingerprint": "a" * 64,
                    "received_at": datetime.now(UTC),
                    "status_updated_at": datetime.now(UTC),
                }
            )
            with pytest.raises(Neo4jError):
                repository.save_receipt_and_source(conflicting_receipt, stored_source)
            assert repository.get_receipt(conflicting_receipt.intake_id) is None
        finally:
            driver.execute_query(
                "MATCH (n) WHERE n.intake_id IN $intake_ids OR n.source_id IN $source_ids "
                "DETACH DELETE n",
                intake_ids=[intake_id, racing_intake_id],
                source_ids=[
                    stable_application_id("source", intake_id),
                    stable_application_id("source", racing_intake_id),
                ],
                database=database,
            )


def test_cleanup_cli_requires_and_applies_a_reviewed_manifest(tmp_path):
    source_root = tmp_path / "external-source-store"
    store = ContentAddressedFileStore(
        source_root,
        repository_root=Path(__file__).parents[3],
        max_source_bytes=1024,
    )
    orphan = store.publish(store.stage("cleanup-cli-scope", BytesIO(b"CLI orphan")))
    abandoned = store.stage("cleanup-cli-scope", BytesIO(b"CLI abandoned stage"))
    abandoned.lease.__exit__(None, None, None)
    environment = os.environ.copy()
    environment["SOURCE_STORE_ROOT"] = str(source_root)
    script = Path(__file__).parents[2] / "scripts" / "reconcile-source-store.py"

    plan = subprocess.run(
        [sys.executable, str(script), "plan", "--output", "reviewed-plan.json"],
        capture_output=True,
        check=True,
        text=True,
        env=environment,
        timeout=20,
    )
    assert "No source-store files were deleted" in plan.stdout
    assert "1 unreferenced objects" in plan.stdout
    assert "1 staging files" in plan.stdout
    assert store.inspect_object(orphan.payload_ref) is not None
    assert abandoned.staging_path.exists()

    applied = subprocess.run(
        [sys.executable, str(script), "apply", "reviewed-plan.json"],
        capture_output=True,
        check=True,
        text=True,
        env=environment,
        timeout=20,
    )
    assert "deleted 1 of 1 listed source objects" in applied.stdout
    assert "deleted 1 of 1 listed staging files" in applied.stdout
    assert store.inspect_object(orphan.payload_ref) is None
    assert not abandoned.staging_path.exists()


def _plan_operators(plan) -> set[str]:
    """Collect operator names from a Neo4j EXPLAIN plan tree."""
    if isinstance(plan, dict):
        operator = plan.get("operatorType", plan.get("operator_type"))
        children = plan.get("children", [])
    else:
        operator = getattr(plan, "operator_type", None)
        children = getattr(plan, "children", [])
    operators = {operator} if operator is not None else set()
    for child in children:
        operators.update(_plan_operators(child))
    return operators
