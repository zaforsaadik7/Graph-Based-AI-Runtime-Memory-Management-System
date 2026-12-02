import hashlib
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Event, Lock

import pytest

from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    EffectiveAccess,
    Operation,
    PrincipalContext,
    Provenance,
)
from memory_service.core.source_intake import SourceIntakeService
from memory_service.core.source_reconciliation import SourceReconciler
from memory_service.core.source_store import ContentAddressedFileStore

REPOSITORY_ROOT = Path(__file__).parents[3]


class MemoryIntakeRepository:
    def __init__(self):
        self.receipts = {}
        self.sources = {}
        self.lock = Lock()

    def get_receipt(self, intake_id):
        with self.lock:
            return self.receipts.get(intake_id)

    def save_receipt_and_source(self, receipt, source):
        with self.lock:
            self.receipts[receipt.intake_id] = receipt
            self.sources[source.source_id] = source
            return receipt

    def get_source(self, source_id, scope_id):
        with self.lock:
            source = self.sources.get(source_id)
        return source if source is not None and source.scope_id == scope_id else None

    def has_payload_reference(self, payload_ref):
        with self.lock:
            return any(source.payload_ref == payload_ref for source in self.sources.values())


def caller():
    principal = PrincipalContext(
        principal_id="reconciliation-user",
        client_id="reconciliation-client",
        issuer="https://identity.example.test",
    )
    access = EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=principal,
        operation=Operation.MEMORY_WRITE,
        allowed_scope_ids=frozenset({"scope:a"}),
        policy_version="test-policy",
        grant_epoch="test-grant",
        evaluated_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
        reason_code="test_allow",
    )
    return CallerContext(request_id="reconcile-test", principal=principal, access=access)


def make_store(tmp_path):
    return ContentAddressedFileStore(
        tmp_path / "source-store",
        repository_root=REPOSITORY_ROOT,
        max_source_bytes=1024,
    )


def test_reconciler_deletes_only_old_unreferenced_objects_and_stale_staging(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    service = SourceIntakeService(store, repository)
    saved = service.accept(
        caller=caller(),
        scope_id="scope:a",
        idempotency_key="referenced",
        stream=BytesIO(b"keep"),
        declared_media_type="text/plain",
        provenance=Provenance(kind="test"),
    )
    old_orphan = store.publish(store.stage("scope:a", BytesIO(b"delete")))
    recent_orphan = store.publish(store.stage("scope:a", BytesIO(b"recent")))
    old_stage = store.stage("scope:a", BytesIO(b"abandoned"))
    recent_stage = store.stage("scope:a", BytesIO(b"active-ish"))
    # Simulate files left behind after the operating system releases process locks.
    old_stage.lease.__exit__(None, None, None)
    recent_stage.lease.__exit__(None, None, None)
    assert repository.get_source(saved.source_id, "scope:a") is not None

    namespace = old_orphan.payload_ref.split("/")[2]
    old_path = store.root / namespace / old_orphan.digest[:2] / old_orphan.digest
    recent_namespace = recent_orphan.payload_ref.split("/")[2]
    recent_path = store.root / recent_namespace / recent_orphan.digest[:2] / recent_orphan.digest
    old_path.touch()
    recent_path.touch()
    old_path_time = 100.0
    recent_path_time = 950.0
    saved_source = repository.sources[saved.source_id]
    saved_namespace = saved_source.payload_ref.split("/")[2]
    saved_digest = saved_source.content_digest.value
    saved_path = store.root / saved_namespace / saved_digest[:2] / saved_digest
    os.utime(saved_path, (old_path_time, old_path_time))
    os.utime(old_path, (old_path_time, old_path_time))
    os.utime(recent_path, (recent_path_time, recent_path_time))
    os.utime(old_stage.staging_path, (old_path_time, old_path_time))
    os.utime(recent_stage.staging_path, (recent_path_time, recent_path_time))

    reconciler = SourceReconciler(store, repository, grace_period_seconds=100)
    result = reconciler.run(now=1000)

    assert result.candidates_checked == 2
    assert result.referenced_kept == 1
    assert result.orphan_candidates_pending == 1
    assert result.orphaned_eligible == 0
    assert result.orphaned_deleted == 0
    assert result.staging_files_deleted == 1
    saved_digest = repository.sources[saved.source_id].content_digest.value
    assert store.verify("scope:a", saved_digest) == 4
    assert store.object_is_older_than(old_orphan.payload_ref, 900)
    assert store.object_is_older_than(recent_orphan.payload_ref, 900) is False
    assert not old_stage.staging_path.exists()
    assert recent_stage.staging_path.exists()

    second_result = reconciler.run(now=1100)
    assert second_result.orphaned_eligible == 1
    assert second_result.orphaned_deleted == 1
    assert not old_path.exists()


def test_reconciler_dry_run_does_not_delete_files(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    orphan = store.publish(store.stage("scope:a", BytesIO(b"dry run")))
    path = store.root / orphan.payload_ref.split("/")[2] / orphan.digest[:2] / orphan.digest
    os.utime(path, (10, 10))

    reconciler = SourceReconciler(store, repository, grace_period_seconds=1)
    result = reconciler.run(now=100, dry_run=True)

    assert result.candidates_checked == 1
    assert result.orphan_candidates_pending == 1
    assert result.orphaned_eligible == 0
    assert result.orphaned_deleted == 0
    assert path.exists()
    assert store.orphan_marked_at(orphan.payload_ref) is None

    marked = reconciler.run(now=100)
    assert marked.orphan_candidates_pending == 1
    assert store.orphan_marked_at(orphan.payload_ref) == 100
    deleted = reconciler.run(now=101)
    assert deleted.orphaned_eligible == 1
    assert deleted.orphaned_deleted == 1
    assert not path.exists()


def test_intake_and_reconciler_share_object_lock(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    payload = b"same object"
    digest = hashlib.sha256(payload).hexdigest()
    payload_ref = store.payload_ref("scope:a", digest)
    store.publish(store.stage("scope:a", BytesIO(payload)))
    path = store.root / payload_ref.split("/")[2] / digest[:2] / digest
    os.utime(path, (10, 10))
    service = SourceIntakeService(store, repository)
    checked_reference = Event()
    permit_reference_check = Event()

    original_has_reference = repository.has_payload_reference

    def paused_has_reference(ref):
        checked_reference.set()
        permit_reference_check.wait(timeout=5)
        return original_has_reference(ref)

    repository.has_payload_reference = paused_has_reference
    reconciler = SourceReconciler(store, repository, grace_period_seconds=1)

    def reconcile():
        return reconciler.run(now=100)

    with ThreadPoolExecutor(max_workers=2) as executor:
        cleanup_future = executor.submit(reconcile)
        assert checked_reference.wait(timeout=5)
        intake_future = executor.submit(
            service.accept,
            caller=caller(),
            scope_id="scope:a",
            idempotency_key="reconcile-race",
            stream=BytesIO(payload),
            declared_media_type="text/plain",
            provenance=Provenance(kind="test"),
        )
        permit_reference_check.set()
        cleanup_result = cleanup_future.result(timeout=10)
        receipt = intake_future.result(timeout=10)

    assert cleanup_result.orphan_candidates_pending == 1
    assert cleanup_result.orphaned_deleted == 0
    source = repository.get_source(receipt.source_id, "scope:a")
    assert source is not None
    assert store.orphan_marked_at(payload_ref) is None
    assert store.verify("scope:a", digest) == len(payload)


def test_reconciler_rejects_zero_or_negative_grace_period(tmp_path):
    store = make_store(tmp_path)
    for grace in (0, -1):
        try:
            SourceReconciler(store, MemoryIntakeRepository(), grace_period_seconds=grace)
        except ValueError as error:
            assert "positive" in str(error)
        else:
            raise AssertionError("invalid grace period accepted")


def test_cleanup_waits_for_staged_upload_then_preserves_published_object(tmp_path):
    store = make_store(tmp_path)
    read_started = Event()
    allow_read = Event()

    class SlowStream(BytesIO):
        def read(self, size=-1):
            read_started.set()
            assert allow_read.wait(timeout=5)
            return super().read(size)

    with ThreadPoolExecutor(max_workers=2) as executor:
        staged_future = executor.submit(store.stage, "scope:a", SlowStream(b"live upload"))
        assert read_started.wait(timeout=5)
        staging_path = next(store.staging_root.glob("source-*.part"))
        os.utime(staging_path, (1, 1))
        cleanup_future = executor.submit(store.cleanup_staging, 2)
        time.sleep(0.1)
        assert not cleanup_future.done()
        allow_read.set()
        staged = staged_future.result(timeout=5)
        stored = store.publish(staged)
        assert cleanup_future.result(timeout=5) == 0

    with store.open("scope:a", stored.digest) as source:
        assert source.read() == b"live upload"


def test_stage_releases_cleanup_lease_when_file_creation_fails(tmp_path, monkeypatch):
    store = make_store(tmp_path)

    class TrackingLease:
        entered = False
        exited = False

        def __enter__(self):
            self.entered = True
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            self.exited = True

    lease = TrackingLease()
    monkeypatch.setattr(store, "_staging_lock", lambda _: lease)

    def fail_open(*args, **kwargs):
        raise PermissionError("simulated storage permission failure")

    monkeypatch.setattr(os, "open", fail_open)
    with pytest.raises(PermissionError, match="simulated storage permission failure"):
        store.stage("scope:a", BytesIO(b"cannot be staged"))

    assert lease.entered
    assert lease.exited


def test_failed_database_registration_leaves_collectable_orphan(tmp_path):
    store = make_store(tmp_path)

    class FailingRepository(MemoryIntakeRepository):
        def save_receipt_and_source(self, receipt, source):
            raise RuntimeError("simulated database outage")

    repository = FailingRepository()
    service = SourceIntakeService(store, repository)
    try:
        service.accept(
            caller=caller(),
            scope_id="scope:a",
            idempotency_key="db-failure",
            stream=BytesIO(b"orphan after failed commit"),
            declared_media_type="text/plain",
            provenance=Provenance(kind="test"),
        )
    except RuntimeError as error:
        assert "database outage" in str(error)
    else:
        raise AssertionError("simulated database error did not propagate")

    candidates = list(store.iter_objects_older_than(time.time() + 1))
    assert len(candidates) == 1
    reconciler = SourceReconciler(store, repository, grace_period_seconds=1)
    first_result = reconciler.run(now=time.time() + 10)
    assert first_result.orphan_candidates_pending == 1
    assert first_result.orphaned_deleted == 0
    second_result = reconciler.run(now=time.time() + 11)
    assert second_result.orphaned_deleted == 1
    assert not list(store.iter_objects_older_than(time.time() + 1))


def test_successful_intake_clears_a_previously_marked_orphan(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    payload = b"first observed orphan"
    stored = store.publish(store.stage("scope:a", BytesIO(payload)))
    path = store.root / stored.payload_ref.split("/")[2] / stored.digest[:2] / stored.digest
    os.utime(path, (10, 10))
    reconciler = SourceReconciler(store, repository, grace_period_seconds=10)

    first_pass = reconciler.run(now=100)
    assert first_pass.orphan_candidates_pending == 1
    assert store.orphan_marked_at(stored.payload_ref) == 100

    receipt = SourceIntakeService(store, repository).accept(
        caller=caller(),
        scope_id="scope:a",
        idempotency_key="register-marked-object",
        stream=BytesIO(payload),
        declared_media_type="text/plain",
        provenance=Provenance(kind="test"),
    )
    assert repository.get_source(receipt.source_id, "scope:a") is not None
    assert store.orphan_marked_at(stored.payload_ref) is None

    later_pass = reconciler.run(now=111)
    assert later_pass.referenced_kept == 1
    assert later_pass.orphaned_deleted == 0
    assert path.exists()


def test_reconciliation_resets_corrupt_orphan_marker_grace_period(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    orphan = store.publish(store.stage("scope:a", BytesIO(b"torn marker")))
    path = store.root / orphan.payload_ref.split("/")[2] / orphan.digest[:2] / orphan.digest
    os.utime(path, (10, 10))
    reconciler = SourceReconciler(store, repository, grace_period_seconds=10)

    first_pass = reconciler.run(now=100)
    assert first_pass.orphan_candidates_pending == 1
    marker = store._orphan_marker_path(*orphan.payload_ref.removeprefix("filecas://").split("/"))
    for invalid_marker in ("incomplete", "nan", "-1"):
        marker.write_text(invalid_marker, encoding="ascii")
        recovered_pass = reconciler.run(now=200)
        assert recovered_pass.orphan_candidates_pending == 1
        assert recovered_pass.orphaned_deleted == 0
        assert store.orphan_marked_at(orphan.payload_ref) == 200
    assert path.exists()


def test_staging_cleanup_respects_writer_lease_across_processes(tmp_path):
    store = make_store(tmp_path)
    staged = store.stage("scope:a", BytesIO(b"cross-process active write"))
    os.utime(staged.staging_path, (1, 1))
    prototype_root = REPOSITORY_ROOT / "prototype"
    child_code = (
        "import sys; "
        "from memory_service.core.source_store import ContentAddressedFileStore; "
        "store = ContentAddressedFileStore(sys.argv[1], repository_root=sys.argv[2]); "
        "print('ready', flush=True); "
        "print(store.cleanup_staging(2), flush=True)"
    )
    child_environment = os.environ.copy()
    child_environment["PYTHONPATH"] = str(prototype_root / "src")
    process = subprocess.Popen(
        [sys.executable, "-c", child_code, str(store.root), str(REPOSITORY_ROOT)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=child_environment,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        time.sleep(0.2)
        assert process.poll() is None

        store.publish(staged)
        stdout, stderr = process.communicate(timeout=10)
        assert process.returncode == 0, stderr
        assert stdout.strip() == "0"
        assert not staged.staging_path.exists()
    finally:
        if process.poll() is None:
            process.terminate()
            process.communicate(timeout=10)
        store.discard(staged)
