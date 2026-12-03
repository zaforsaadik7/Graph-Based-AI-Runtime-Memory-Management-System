"""Tests for reviewed, clock-independent source cleanup manifests."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from threading import Lock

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
from memory_service.core.source_reconciliation import CleanupManifest, SourceReconciler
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
    from datetime import UTC, datetime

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
        evaluated_at=datetime.now(UTC),
        reason_code="test_allow",
    )
    return CallerContext(request_id="reconcile-test", principal=principal, access=access)


def make_store(tmp_path):
    return ContentAddressedFileStore(
        tmp_path / "source-store",
        repository_root=REPOSITORY_ROOT,
        max_source_bytes=1024,
    )


def test_plan_lists_only_unreferenced_objects_and_abandoned_staging(tmp_path):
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
    orphan = store.publish(store.stage("scope:a", BytesIO(b"orphan")))
    abandoned = store.stage("scope:a", BytesIO(b"abandoned"))
    abandoned.lease.__exit__(None, None, None)
    os.utime(abandoned.staging_path, (1, 1))
    orphan_path = store.root / orphan.payload_ref.split("/")[2] / orphan.digest[:2] / orphan.digest
    os.utime(orphan_path, (2_000_000_000, 2_000_000_000))

    result = SourceReconciler(store, repository).create_manifest()
    manifest = result.manifest

    assert result.candidates_checked == 2
    assert result.referenced_kept == 1
    assert [item.payload_ref for item in manifest.objects] == [orphan.payload_ref]
    assert [item.name for item in manifest.staging_files] == [abandoned.staging_path.name]
    assert repository.get_source(saved.source_id, "scope:a") is not None
    assert orphan_path.exists()
    assert abandoned.staging_path.exists()
    assert store.verify("scope:a", repository.sources[saved.source_id].content_digest.value) == 4
    assert CleanupManifest.from_json(manifest.to_json()) == manifest


def test_apply_deletes_only_candidates_in_reviewed_manifest(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    orphan = store.publish(store.stage("scope:a", BytesIO(b"delete me")))
    staged = store.stage("scope:a", BytesIO(b"staging delete me"))
    staged.lease.__exit__(None, None, None)
    unrelated = store.publish(store.stage("scope:a", BytesIO(b"not in plan")))

    reconciler = SourceReconciler(store, repository)
    manifest = reconciler.create_manifest().manifest
    selected_manifest = CleanupManifest(
        plan_id=manifest.plan_id,
        store_id=manifest.store_id,
        objects=tuple(item for item in manifest.objects if item.payload_ref == orphan.payload_ref),
        staging_files=manifest.staging_files,
    )
    result = reconciler.apply_manifest(selected_manifest)

    assert result.objects_deleted == 1
    assert result.staging_files_deleted == 1
    assert result.changed_or_missing_objects_skipped == 0
    assert not store.inspect_object(orphan.payload_ref)
    assert store.inspect_object(unrelated.payload_ref)
    assert not staged.staging_path.exists()

    replayed = reconciler.apply_manifest(selected_manifest)
    assert replayed.objects_deleted == 0
    assert replayed.changed_or_missing_objects_skipped == 1
    assert replayed.staging_files_deleted == 0
    assert replayed.changed_or_missing_staging_skipped == 1


def test_apply_rechecks_reference_and_preserves_object_registered_after_review(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    payload = b"registered after plan"
    orphan = store.publish(store.stage("scope:a", BytesIO(payload)))
    reconciler = SourceReconciler(store, repository)
    manifest = reconciler.create_manifest().manifest
    assert [candidate.payload_ref for candidate in manifest.objects] == [orphan.payload_ref]

    SourceIntakeService(store, repository).accept(
        caller=caller(),
        scope_id="scope:a",
        idempotency_key="register-after-review",
        stream=BytesIO(payload),
        declared_media_type="text/plain",
        provenance=Provenance(kind="test"),
    )
    result = reconciler.apply_manifest(manifest)

    assert result.referenced_objects_kept == 1
    assert result.objects_deleted == 0
    assert store.inspect_object(orphan.payload_ref) is not None


def test_apply_skips_changed_or_missing_files_since_review(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    changed = store.publish(store.stage("scope:a", BytesIO(b"changed source")))
    missing = store.publish(store.stage("scope:a", BytesIO(b"missing source")))
    staged_changed = store.stage("scope:a", BytesIO(b"old staging bytes"))
    staged_missing = store.stage("scope:a", BytesIO(b"missing staging bytes"))
    staged_changed.lease.__exit__(None, None, None)
    staged_missing.lease.__exit__(None, None, None)
    reconciler = SourceReconciler(store, repository)
    manifest = reconciler.create_manifest().manifest
    changed_path = (
        store.root / changed.payload_ref.split("/")[2] / changed.digest[:2] / changed.digest
    )
    changed_path.write_bytes(b"modified")
    missing_path = (
        store.root / missing.payload_ref.split("/")[2] / missing.digest[:2] / missing.digest
    )
    missing_path.unlink()
    staged_changed.staging_path.write_bytes(b"new staging bytes")
    staged_missing.staging_path.unlink()

    result = reconciler.apply_manifest(manifest)

    assert result.objects_deleted == 0
    assert result.changed_or_missing_objects_skipped == 2
    assert result.staging_files_deleted == 0
    assert result.changed_or_missing_staging_skipped == 2


def test_manifest_rejects_invalid_paths_unknown_fields_duplicates_and_other_stores(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    orphan = store.publish(store.stage("scope:a", BytesIO(b"manifest checks")))
    reconciler = SourceReconciler(store, repository)
    manifest = reconciler.create_manifest().manifest
    data = json.loads(manifest.to_json())

    bad_path = json.loads(manifest.to_json())
    bad_path["objects"][0]["payload_ref"] = "filecas://../../outside"
    with pytest.raises(ValueError, match="payload reference"):
        CleanupManifest.from_json(json.dumps(bad_path))

    unknown = json.loads(manifest.to_json())
    unknown["unexpected"] = "field"
    with pytest.raises(ValueError, match="unsupported structure"):
        CleanupManifest.from_json(json.dumps(unknown))

    duplicate = json.loads(manifest.to_json())
    duplicate["objects"].append(duplicate["objects"][0])
    with pytest.raises(ValueError, match="duplicate"):
        CleanupManifest.from_json(json.dumps(duplicate))

    data["store_id"] = "0" * 64
    with pytest.raises(ValueError, match="different source store"):
        reconciler.apply_manifest(CleanupManifest.from_json(json.dumps(data)))
    assert store.inspect_object(orphan.payload_ref) is not None


def test_plan_and_apply_serialize_with_intake_on_the_object_lock(tmp_path):
    store = make_store(tmp_path)
    repository = MemoryIntakeRepository()
    payload = b"same object"
    digest = hashlib.sha256(payload).hexdigest()
    payload_ref = store.payload_ref("scope:a", digest)
    store.publish(store.stage("scope:a", BytesIO(payload)))
    checked_reference = __import__("threading").Event()
    permit_reference_check = __import__("threading").Event()
    original_has_reference = repository.has_payload_reference

    def paused_has_reference(ref):
        checked_reference.set()
        assert permit_reference_check.wait(timeout=5)
        return original_has_reference(ref)

    repository.has_payload_reference = paused_has_reference
    reconciler = SourceReconciler(store, repository)

    def make_plan():
        return reconciler.create_manifest().manifest

    with ThreadPoolExecutor(max_workers=2) as executor:
        plan_future = executor.submit(make_plan)
        assert checked_reference.wait(timeout=5)
        intake_future = executor.submit(
            SourceIntakeService(store, repository).accept,
            caller=caller(),
            scope_id="scope:a",
            idempotency_key="reconcile-race",
            stream=BytesIO(payload),
            declared_media_type="text/plain",
            provenance=Provenance(kind="test"),
        )
        permit_reference_check.set()
        manifest = plan_future.result(timeout=10)
        receipt = intake_future.result(timeout=10)

    assert payload_ref in {candidate.payload_ref for candidate in manifest.objects}
    result = reconciler.apply_manifest(manifest)
    assert result.referenced_objects_kept == 1
    source = repository.get_source(receipt.source_id, "scope:a")
    assert source is not None
    assert store.verify("scope:a", digest) == len(payload)


def test_staging_candidate_scan_waits_for_live_writer_and_excludes_published_file(tmp_path):
    store = make_store(tmp_path)
    staged = store.stage("scope:a", BytesIO(b"active stage"))
    prototype_root = REPOSITORY_ROOT / "prototype"
    child_code = (
        "import sys; "
        "from memory_service.core.source_store import ContentAddressedFileStore; "
        "store = ContentAddressedFileStore(sys.argv[1], repository_root=sys.argv[2]); "
        "print(len(list(store.iter_staging_candidates())), flush=True)"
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
        time.sleep(0.2)
        assert process.poll() is None
        store.publish(staged)
        stdout, stderr = process.communicate(timeout=5)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
    assert process.returncode == 0, stderr
    assert stdout.strip() == "0"


def test_failed_database_registration_can_be_planned_and_reviewed(tmp_path):
    store = make_store(tmp_path)

    class FailingRepository(MemoryIntakeRepository):
        def save_receipt_and_source(self, receipt, source):
            raise RuntimeError("simulated database outage")

    service = SourceIntakeService(store, FailingRepository())
    with pytest.raises(RuntimeError, match="database outage"):
        service.accept(
            caller=caller(),
            scope_id="scope:a",
            idempotency_key="db-failure",
            stream=BytesIO(b"orphan after failed commit"),
            declared_media_type="text/plain",
            provenance=Provenance(kind="test"),
        )

    reconciler = SourceReconciler(store, FailingRepository())
    manifest = reconciler.create_manifest().manifest
    assert len(manifest.objects) == 1
    result = reconciler.apply_manifest(manifest)
    assert result.objects_deleted == 1
    assert not list(store.iter_objects())


@pytest.mark.parametrize("crash_point", ["after_stage", "after_publish"])
def test_abrupt_process_exit_leaves_only_reviewable_recovery_candidates(tmp_path, crash_point):
    store = make_store(tmp_path)
    prototype_root = REPOSITORY_ROOT / "prototype"
    payload = b"abrupt process recovery"
    child_code = (
        "import os, sys; from io import BytesIO; "
        "from memory_service.core.source_store import ContentAddressedFileStore; "
        "store = ContentAddressedFileStore(sys.argv[1], repository_root=sys.argv[2]); "
        "staged = store.stage('scope:crash', BytesIO(b'abrupt process recovery')); "
        "exec(\"if sys.argv[3] == 'after_publish':\\n store.publish(staged)\"); "
        "print('crash-point-reached', flush=True); os._exit(73)"
    )
    child_environment = os.environ.copy()
    child_environment["PYTHONPATH"] = str(prototype_root / "src")
    process = subprocess.run(
        [sys.executable, "-c", child_code, str(store.root), str(REPOSITORY_ROOT), crash_point],
        capture_output=True,
        text=True,
        env=child_environment,
        timeout=20,
    )

    assert process.returncode == 73
    assert process.stdout.strip() == "crash-point-reached"
    reconciler = SourceReconciler(store, MemoryIntakeRepository())
    manifest = reconciler.create_manifest().manifest
    applied = reconciler.apply_manifest(manifest)
    if crash_point == "after_stage":
        assert len(manifest.staging_files) == 1
        assert not manifest.objects
        assert applied.staging_files_deleted == 1
    else:
        expected_ref = store.payload_ref("scope:crash", hashlib.sha256(payload).hexdigest())
        assert len(manifest.objects) == 1
        assert manifest.objects[0].payload_ref == expected_ref
        assert applied.objects_deleted == 1
    assert not list(store.iter_staging_candidates())
    assert not list(store.iter_objects())
