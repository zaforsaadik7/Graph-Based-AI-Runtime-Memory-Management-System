"""Requires the approved local Neo4j instance and the M5 migration."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from threading import Event, Lock, Thread

import pytest
from neo4j import GraphDatabase
from neo4j.exceptions import Neo4jError

import memory_service.core.parsing.service as parser_service_module
from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    EffectiveAccess,
    IntakeState,
    Operation,
    PrincipalContext,
    ProcessingState,
    Provenance,
)
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.parsing import isolated
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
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


def _caller(scopes: frozenset[str], operation: Operation = Operation.MEMORY_WRITE) -> CallerContext:
    principal = PrincipalContext(
        principal_id="m5-integration-user",
        client_id="m5-integration-client",
        issuer="https://identity.example.test",
    )
    access = EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=principal,
        operation=operation,
        allowed_scope_ids=scopes,
        policy_version="m5-test-policy",
        grant_epoch="m5-test-grant",
        evaluated_at=datetime.now(UTC),
        reason_code="m5_test_allow",
    )
    return CallerContext(
        request_id=f"request-{uuid.uuid4().hex}", principal=principal, access=access
    )


def test_m5_receipt_source_commit_replay_conflict_and_rollback(tmp_path):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    repository_root = Path(__file__).parents[3]
    scope_id = f"m5-scope-{uuid.uuid4().hex}"
    other_scope_id = f"m5-scope-{uuid.uuid4().hex}"
    payload = b"exact original source\x00\xff"
    orphan_payload = b"orphan candidate"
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
        assert "payload_lifecycle_guard_ref_unique" in constraints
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

            racing_service = SourceIntakeService(store, repository)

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

            orphan = store.publish(store.stage(scope_id, BytesIO(orphan_payload)))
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
            driver.execute_query(
                "MATCH (n:PayloadLifecycleGuard) WHERE n.payload_ref IN $payload_refs DELETE n",
                payload_refs=[
                    store.payload_ref(scope_id, hashlib.sha256(payload).hexdigest()),
                    store.payload_ref(other_scope_id, hashlib.sha256(payload).hexdigest()),
                    store.payload_ref(scope_id, hashlib.sha256(orphan_payload).hexdigest()),
                ],
                database=database,
            )


def test_cleanup_cli_requires_and_applies_a_reviewed_manifest(tmp_path, request):
    source_root = tmp_path / "external-source-store"
    store = ContentAddressedFileStore(
        source_root,
        repository_root=Path(__file__).parents[3],
        max_source_bytes=1024,
    )
    scope_id = f"cleanup-cli-scope-{uuid.uuid4().hex}"
    orphan = store.publish(store.stage(scope_id, BytesIO(b"CLI orphan")))

    def cleanup_cli_guard():
        with GraphDatabase.driver(
            os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687"),
            auth=(os.environ.get("NEO4J_USERNAME", "neo4j"), os.environ["NEO4J_PASSWORD"]),
            telemetry_disabled=True,
        ) as driver:
            driver.execute_query(
                "MATCH (n:PayloadLifecycleGuard {payload_ref: $payload_ref}) DELETE n",
                payload_ref=orphan.payload_ref,
                database_=os.environ.get("NEO4J_DATABASE", "neo4j"),
            )

    request.addfinalizer(cleanup_cli_guard)
    abandoned = store.stage(scope_id, BytesIO(b"CLI abandoned stage"))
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


def test_payload_lifecycle_guard_serializes_separate_database_clients():
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    payload_ref = f"s3cas://{uuid.uuid4().hex:0<64}/{uuid.uuid4().hex:0<64}"
    attempted = Event()
    acquired = Event()

    with (
        GraphDatabase.driver(uri, auth=(username, password), telemetry_disabled=True) as driver_a,
        GraphDatabase.driver(uri, auth=(username, password), telemetry_disabled=True) as driver_b,
    ):
        first = Neo4jIntakeRepository(driver_a, database=database)
        second = Neo4jIntakeRepository(driver_b, database=database)

        def acquire_from_other_client():
            attempted.set()
            with second.payload_lifecycle_lock(payload_ref):
                acquired.set()

        with ThreadPoolExecutor(max_workers=1) as executor:
            with first.payload_lifecycle_lock(payload_ref):
                result = executor.submit(acquire_from_other_client)
                assert attempted.wait(timeout=5)
                time.sleep(0.2)
                assert not acquired.is_set()
            assert result.result(timeout=10) is None
        assert acquired.is_set()
        driver_a.execute_query(
            "MATCH (n:PayloadLifecycleGuard {payload_ref: $payload_ref}) DELETE n",
            payload_ref=payload_ref,
            database=database,
        )


def test_process_exit_after_committed_intake_preserves_source_for_retry(tmp_path):
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    scope_id = f"m5-crash-scope-{uuid.uuid4().hex}"
    key = f"m5-crash-key-{uuid.uuid4().hex}"
    principal_id = f"m5-crash-user-{uuid.uuid4().hex}"
    payload = b"committed before simulated lost response\x00\xff"
    intake_id = stable_application_id(
        "intake",
        "https://identity.example.test",
        principal_id,
        "m5-crash-client",
        Operation.MEMORY_WRITE.value,
        key,
    )
    source_root = tmp_path / "crash-recovery-store"
    environment = os.environ.copy()
    environment["SOURCE_STORE_ROOT"] = str(source_root)
    code = f"""
import os
from datetime import UTC, datetime
from io import BytesIO
from neo4j import GraphDatabase
from memory_service.core.contracts import (
    AuthorizationOutcome, CallerContext, EffectiveAccess, Operation,
    PrincipalContext, Provenance,
)
from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.source_intake import SourceIntakeService
from memory_service.core.source_store import ContentAddressedFileStore
principal = PrincipalContext(
    principal_id={principal_id!r}, client_id='m5-crash-client',
    issuer='https://identity.example.test',
)
access = EffectiveAccess(
    outcome=AuthorizationOutcome.ALLOW, principal=principal,
    operation=Operation.MEMORY_WRITE,
    allowed_scope_ids=frozenset({{{scope_id!r}}}),
    policy_version='crash-test', grant_epoch='crash-test',
    evaluated_at=datetime.now(UTC), reason_code='test',
)
caller = CallerContext(request_id='crash-test', principal=principal, access=access)
driver = GraphDatabase.driver(
    os.environ['NEO4J_URI'],
    auth=(os.environ['NEO4J_USERNAME'], os.environ['NEO4J_PASSWORD']),
    telemetry_disabled=True,
)
repository = Neo4jIntakeRepository(driver, database=os.environ['NEO4J_DATABASE'])
store = ContentAddressedFileStore(
    os.environ['SOURCE_STORE_ROOT'], repository_root={str(Path(__file__).parents[3])!r},
)
SourceIntakeService(store, repository).accept(
    caller=caller, scope_id={scope_id!r}, idempotency_key={key!r},
    stream=BytesIO({payload!r}), declared_media_type='application/octet-stream',
    provenance=Provenance(kind='crash-test'),
)
os._exit(74)
"""
    environment["PYTHONPATH"] = str(Path(__file__).parents[2] / "src")
    process = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
    )
    assert process.returncode == 74, process.stderr

    with GraphDatabase.driver(
        uri,
        auth=(username, password),
        telemetry_disabled=True,
    ) as driver:
        repository = Neo4jIntakeRepository(driver, database=database)
        receipt = repository.get_receipt(intake_id)
        assert receipt is not None
        source = repository.get_source(receipt.source_id, scope_id)
        assert source is not None
        store = ContentAddressedFileStore(source_root, repository_root=Path(__file__).parents[3])
        with store.open(scope_id, source.content_digest.value) as reopened:
            assert reopened.read() == payload
        replay_principal = PrincipalContext(
            principal_id=principal_id,
            client_id="m5-crash-client",
            issuer="https://identity.example.test",
        )
        replay_access = EffectiveAccess(
            outcome=AuthorizationOutcome.ALLOW,
            principal=replay_principal,
            operation=Operation.MEMORY_WRITE,
            allowed_scope_ids=frozenset({scope_id}),
            policy_version="crash-test",
            grant_epoch="crash-test",
            evaluated_at=datetime.now(UTC),
            reason_code="test",
        )
        replay = SourceIntakeService(store, repository).accept(
            caller=CallerContext(
                request_id="retry-after-lost-response",
                principal=replay_principal,
                access=replay_access,
            ),
            scope_id=scope_id,
            idempotency_key=key,
            stream=BytesIO(payload),
            declared_media_type="application/octet-stream",
            provenance=Provenance(kind="crash-test"),
        )
        assert replay == receipt
        assert list(store.iter_staging_candidates()) == []
        driver.execute_query(
            "MATCH (n) WHERE n.intake_id = $intake_id OR n.source_id = $source_id DETACH DELETE n",
            intake_id=intake_id,
            source_id=receipt.source_id,
            database=database,
        )
        driver.execute_query(
            "MATCH (n:PayloadLifecycleGuard {payload_ref: $payload_ref}) DELETE n",
            payload_ref=source.payload_ref,
            database=database,
        )


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer parser worker")
def test_m6_parser_concurrent_capacity_and_neo4j_service_headroom(tmp_path, monkeypatch, request):
    """Exercise two actual M6 workers, immediate overload, and a live Neo4j heartbeat."""
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    password = os.environ["NEO4J_PASSWORD"]
    scope_id = f"m6-concurrency-scope-{uuid.uuid4().hex}"
    write_caller = _caller(frozenset({scope_id}))
    read_caller = _caller(frozenset({scope_id}), Operation.RECORD_READ)
    repository_root = Path(__file__).parents[3]
    source_root = tmp_path / "m6-concurrency-source-store"
    payload = (b"parser concurrency headroom probe\n" * 65_536)[: 2 * 1024 * 1024]

    with GraphDatabase.driver(
        uri, auth=(username, password), database=database, telemetry_disabled=True
    ) as driver:
        driver.verify_connectivity()
        repository = Neo4jIntakeRepository(driver, database=database)
        store = ContentAddressedFileStore(
            source_root, repository_root=repository_root, max_source_bytes=8 * 1024 * 1024
        )
        intake = SourceIntakeService(store, repository)
        receipts = [
            intake.accept(
                caller=write_caller,
                scope_id=scope_id,
                idempotency_key=f"m6-concurrent-{index}-{uuid.uuid4().hex}",
                stream=BytesIO(payload),
                declared_media_type="text/plain",
                provenance=Provenance(kind="m6-concurrency-test"),
                source_metadata={"filename": f"concurrent-{index}.txt"},
            )
            for index in range(3)
        ]

        def cleanup_test_records():
            with GraphDatabase.driver(
                uri, auth=(username, password), database=database, telemetry_disabled=True
            ) as cleanup_driver:
                cleanup_driver.execute_query(
                    "MATCH (n) WHERE n.intake_id IN $intake_ids OR n.source_id IN $source_ids "
                    "DETACH DELETE n",
                    intake_ids=[receipt.intake_id for receipt in receipts],
                    source_ids=[receipt.source_id for receipt in receipts],
                    database=database,
                )
                cleanup_driver.execute_query(
                    "MATCH (n:PayloadLifecycleGuard) WHERE n.payload_ref IN $payload_refs DELETE n",
                    payload_refs=[store.payload_ref(scope_id, hashlib.sha256(payload).hexdigest())],
                    database=database,
                )

        request.addfinalizer(cleanup_test_records)
        service = ParserService(intake, build_default_registry())

        both_inside_parser = Event()
        release_workers = Event()
        count_lock = Lock()
        arrived = 0
        real_parse = parser_service_module.parse_source_isolated

        def gate_then_parse(*args, **kwargs):
            nonlocal arrived
            with count_lock:
                arrived += 1
                if arrived == 2:
                    both_inside_parser.set()
            if not release_workers.wait(20):
                raise TimeoutError("concurrency test release gate timed out")
            return real_parse(*args, **kwargs)

        monkeypatch.setattr(parser_service_module, "parse_source_isolated", gate_then_parse)

        workers = []
        worker_lock = Lock()
        real_create_worker = isolated.create_worker_process
        approved_executable = (Path(sys.base_prefix) / "pythonw.exe").resolve()

        def record_worker(*args, **kwargs):
            assert kwargs["executable"] == approved_executable
            assert kwargs["sandbox_level"] == "appcontainer"
            worker = real_create_worker(*args, **kwargs)
            with worker_lock:
                workers.append(worker)
            return worker

        monkeypatch.setattr(isolated, "create_worker_process", record_worker)

        memory = {"max_active_workers": 0, "peak_aggregate_worker_working_set": 0}
        neo4j_health = {"checks": 0, "max_latency_ms": 0.0, "errors": []}
        monitor_stop = Event()

        class _ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        get_memory = psapi.GetProcessMemoryInfo
        get_memory.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_ProcessMemoryCounters),
            ctypes.c_ulong,
        ]
        get_memory.restype = ctypes.c_int

        def working_set(process_handle):
            counters = _ProcessMemoryCounters()
            counters.cb = ctypes.sizeof(counters)
            if not get_memory(process_handle, ctypes.byref(counters), counters.cb):
                return 0
            return int(counters.WorkingSetSize)

        def monitor_load():
            while not monitor_stop.is_set():
                with worker_lock:
                    snapshot = tuple(workers)
                active = []
                aggregate = 0
                for worker in snapshot:
                    try:
                        if not worker.wait(0):
                            active.append(worker)
                            aggregate += working_set(worker.process)
                    except Exception:
                        continue
                memory["max_active_workers"] = max(memory["max_active_workers"], len(active))
                memory["peak_aggregate_worker_working_set"] = max(
                    memory["peak_aggregate_worker_working_set"], aggregate
                )
                started = time.perf_counter()
                try:
                    record = driver.execute_query("RETURN 1 AS healthy", database=database)
                    assert record.records[0]["healthy"] == 1
                    neo4j_health["checks"] += 1
                    neo4j_health["max_latency_ms"] = max(
                        neo4j_health["max_latency_ms"],
                        (time.perf_counter() - started) * 1000,
                    )
                except Exception as exc:  # recorded and asserted after the worker run
                    neo4j_health["errors"].append(type(exc).__name__)
                monitor_stop.wait(0.05)

        monitor = Thread(target=monitor_load, daemon=True)
        monitor.start()
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(
                service.parse_accepted_source,
                caller=read_caller,
                receipt=receipts[0],
                scope_id=scope_id,
            )
            second = executor.submit(
                service.parse_accepted_source,
                caller=read_caller,
                receipt=receipts[1],
                scope_id=scope_id,
            )
            try:
                assert both_inside_parser.wait(15), "two requests did not reach the parser together"
                overload_started = time.perf_counter()
                with pytest.raises(ParserCapacityError, match="capacity is full"):
                    service.parse_accepted_source(
                        caller=read_caller,
                        receipt=receipts[2],
                        scope_id=scope_id,
                    )
                overload_ms = (time.perf_counter() - overload_started) * 1000
                assert overload_ms < 500, (
                    f"third request was not rejected immediately: {overload_ms:.1f}ms"
                )
            finally:
                release_workers.set()
            results = [first.result(timeout=90), second.result(timeout=90)]

        retried = service.parse_accepted_source(
            caller=read_caller, receipt=receipts[2], scope_id=scope_id
        )
        monitor_stop.set()
        monitor.join(timeout=3)
        duration_seconds = time.perf_counter() - start

        assert all(result.processing_run.status == ProcessingState.COMPLETE for result in results)
        assert retried.processing_run.status == ProcessingState.COMPLETE
        assert memory["max_active_workers"] == 2, memory
        assert memory["peak_aggregate_worker_working_set"] > 0, memory
        assert len(workers) == 3, (
            f"expected two workers plus the released-slot retry, got {len(workers)}"
        )
        assert neo4j_health["checks"] > 0, neo4j_health
        assert not neo4j_health["errors"], neo4j_health
        print(
            "M6 concurrency/headroom evidence:",
            json.dumps(
                {
                    "windows_build": list(sys.getwindowsversion()),
                    "accepted_concurrent_workers": memory["max_active_workers"],
                    "peak_aggregate_worker_working_set_bytes": memory[
                        "peak_aggregate_worker_working_set"
                    ],
                    "workers_started_including_retry": len(workers),
                    "third_request_rejection_ms": round(overload_ms, 2),
                    "neo4j_health_queries": neo4j_health["checks"],
                    "neo4j_max_query_latency_ms": round(neo4j_health["max_latency_ms"], 2),
                    "total_seconds": round(duration_seconds, 2),
                },
                sort_keys=True,
            ),
        )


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
