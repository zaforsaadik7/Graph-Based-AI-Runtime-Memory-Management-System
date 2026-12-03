from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError

from memory_service.core.source_reconciliation import CleanupManifest, SourceReconciler
from memory_service.core.source_store import S3ContentAddressedSourceStore

REPOSITORY_ROOT = Path(__file__).parents[3]


def make_store(tmp_path):
    client = Mock()
    client.meta.endpoint_url = "https://s3.example.test"
    client.get_bucket_versioning.return_value = {"Status": "Enabled"}
    return S3ContentAddressedSourceStore(
        bucket="research-memory-bucket",
        staging_root=tmp_path / "worker-staging",
        repository_root=REPOSITORY_ROOT,
        client=client,
    )


def test_s3_store_uploads_content_addressed_bytes_with_create_if_absent(tmp_path):
    store = make_store(tmp_path)
    payload = b"source bytes\x00\xff"
    digest = hashlib.sha256(payload).hexdigest()
    store.client.get_object.side_effect = lambda **_kwargs: {
        "Body": BytesIO(payload),
        "Metadata": {"sha256": digest, "size-bytes": str(len(payload))},
        "VersionId": "version-1",
    }

    staged = store.stage("scope:a", BytesIO(payload))
    stored = store.publish(staged)

    assert stored.payload_ref == store.payload_ref("scope:a", digest)
    assert stored.size_bytes == len(payload)
    kwargs = store.client.put_object.call_args.kwargs
    assert kwargs["IfNoneMatch"] == "*"
    assert kwargs["Metadata"] == {"sha256": digest, "size-bytes": str(len(payload))}
    assert kwargs["Body"].closed
    assert store.client.get_object.call_count == 1
    assert list(store.iter_staging_candidates()) == []


def test_s3_existing_object_on_conditional_conflict_is_verified_and_reused(tmp_path):
    store = make_store(tmp_path)
    payload = b"already present"
    digest = hashlib.sha256(payload).hexdigest()
    store.client.put_object.side_effect = ClientError(
        {"Error": {"Code": "PreconditionFailed"}}, "PutObject"
    )
    store.client.get_object.side_effect = lambda **_kwargs: {
        "Body": BytesIO(payload),
        "Metadata": {"sha256": digest, "size-bytes": str(len(payload))},
        "VersionId": "version-1",
    }

    stored = store.publish(store.stage("scope:a", BytesIO(payload)))

    assert stored.digest == digest
    assert store.client.get_object.call_count == 2


def test_s3_conditional_request_conflict_retries_with_a_bounded_attempt(tmp_path):
    store = make_store(tmp_path)
    payload = b"conditional conflict then success"
    digest = hashlib.sha256(payload).hexdigest()
    store.client.put_object.side_effect = [
        ClientError({"Error": {"Code": "ConditionalRequestConflict"}}, "PutObject"),
        {},
    ]
    store.client.get_object.side_effect = lambda **_kwargs: {
        "Body": BytesIO(payload),
        "Metadata": {"sha256": digest, "size-bytes": str(len(payload))},
        "VersionId": "version-1",
    }

    stored = store.publish(store.stage("scope:a", BytesIO(payload)))

    assert stored.digest == digest
    assert store.client.put_object.call_count == 2


def test_s3_cleanup_identity_uses_etag_and_delete_is_conditional(tmp_path):
    store = make_store(tmp_path)
    payload = b"orphan"
    digest = hashlib.sha256(payload).hexdigest()
    payload_ref = store.payload_ref("scope:a", digest)
    store.client.head_object.return_value = {
        "ContentLength": len(payload),
        "ETag": '"content-etag"',
        "VersionId": "version-1",
    }
    candidate = store.inspect_object(payload_ref)
    assert candidate is not None
    assert candidate.etag == '"content-etag"'
    assert candidate.version_id == "version-1"
    manifest = CleanupManifest(
        plan_id="f9e61b2f-a0b4-4a85-8f51-c9cc61e63c12",
        store_id=store.store_id,
        objects=(candidate,),
        staging_files=(),
    )
    assert CleanupManifest.from_json(manifest.to_json()) == manifest

    assert store.delete_object(payload_ref, expected=candidate)
    assert store.client.delete_object.call_args.kwargs["VersionId"] == "version-1"


def test_s3_cleanup_skips_an_object_version_changed_after_review(tmp_path):
    store = make_store(tmp_path)
    payload_ref = store.payload_ref("scope:a", hashlib.sha256(b"same object").hexdigest())
    store.client.head_object.return_value = {
        "ContentLength": len(b"same object"),
        "ETag": '"old-etag"',
        "VersionId": "version-1",
    }
    reviewed = store.inspect_object(payload_ref)
    assert reviewed is not None
    store.client.head_object.return_value = {
        "ContentLength": reviewed.size_bytes,
        "ETag": '"new-etag"',
        "VersionId": "version-2",
    }
    manifest = CleanupManifest(
        plan_id="f9e61b2f-a0b4-4a85-8f51-c9cc61e63c12",
        store_id=store.store_id,
        objects=(reviewed,),
        staging_files=(),
    )

    result = SourceReconciler(store, object()).apply_manifest(manifest)

    assert result.changed_or_missing_objects_skipped == 1
    store.client.delete_object.assert_not_called()


def test_s3_store_rejects_buckets_without_versioning(tmp_path):
    client = Mock()
    client.get_bucket_versioning.return_value = {"Status": "Suspended"}
    with pytest.raises(ValueError, match="versioning to be Enabled"):
        S3ContentAddressedSourceStore(
            bucket="research-memory-bucket",
            staging_root=tmp_path / "stage-unversioned",
            repository_root=REPOSITORY_ROOT,
            client=client,
        )


def test_s3_store_rejects_invalid_bucket_or_key_prefix(tmp_path):
    with pytest.raises(ValueError, match="bucket name"):
        S3ContentAddressedSourceStore(
            bucket="bad_bucket",
            staging_root=tmp_path / "stage",
            repository_root=REPOSITORY_ROOT,
            client=Mock(),
        )


def test_s3_store_identity_is_shared_but_local_stage_identity_is_not(tmp_path):
    first = make_store(tmp_path / "worker-a")
    second = make_store(tmp_path / "worker-b")
    staged = first.stage("scope:a", BytesIO(b"worker-local stage"))
    staged.lease.__exit__(None, None, None)
    candidate = next(first.iter_staging_candidates())
    manifest = CleanupManifest(
        plan_id="f9e61b2f-a0b4-4a85-8f51-c9cc61e63c12",
        store_id=first.store_id,
        objects=(),
        staging_files=(candidate,),
    )

    assert first.store_id == second.store_id
    assert first.root != second.root
    applied = SourceReconciler(second, object()).apply_manifest(
        CleanupManifest.from_json(manifest.to_json())
    )

    assert applied.staging_files_deleted == 0
    assert applied.changed_or_missing_staging_skipped == 1
    assert staged.staging_path.exists()
    with pytest.raises(ValueError, match="key prefix"):
        S3ContentAddressedSourceStore(
            bucket="research-memory-bucket",
            staging_root=tmp_path / "stage2",
            repository_root=REPOSITORY_ROOT,
            client=Mock(),
            key_prefix="../escape",
        )
