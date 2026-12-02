import hashlib
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import pytest

from memory_service.core.source_store import (
    ContentAddressedFileStore,
    SourceIntegrityError,
    SourceTooLargeError,
)

REPOSITORY_ROOT = Path(__file__).parents[3]


def make_store(tmp_path, *, limit=1024):
    return ContentAddressedFileStore(
        tmp_path / "source-store",
        repository_root=REPOSITORY_ROOT,
        max_source_bytes=limit,
    )


def test_content_addressed_store_preserves_arbitrary_bytes_and_verifies_readback(tmp_path):
    store = make_store(tmp_path)
    original = b"\x00conversation\xff\x80\n"

    staged = store.stage("scope:a", BytesIO(original))
    assert staged.digest == hashlib.sha256(original).hexdigest()
    assert staged.size_bytes == len(original)

    stored = store.publish(staged)
    assert stored.digest == staged.digest
    assert stored.size_bytes == len(original)
    assert store.verify("scope:a", stored.digest) == len(original)
    with store.open("scope:a", stored.digest) as source:
        assert source.read() == original


def test_same_content_reuses_object_but_scope_namespaces_are_separate(tmp_path):
    store = make_store(tmp_path)
    original = b"same bytes"
    first = store.publish(store.stage("scope:a", BytesIO(original)))
    duplicate = store.publish(store.stage("scope:a", BytesIO(original)))
    other_scope = store.publish(store.stage("scope:b", BytesIO(original)))

    assert duplicate.payload_ref == first.payload_ref
    assert other_scope.digest == first.digest
    assert other_scope.payload_ref != first.payload_ref
    with pytest.raises(SourceIntegrityError, match="missing"):
        store.verify("scope:b", hashlib.sha256(b"unknown").hexdigest())


def test_oversized_or_text_stream_fails_and_removes_partial_staging_file(tmp_path):
    store = make_store(tmp_path, limit=3)
    with pytest.raises(SourceTooLargeError, match="configured limit"):
        store.stage("scope:a", BytesIO(b"four"))

    class TextStream:
        def read(self, _size):
            return "text"

    with pytest.raises(TypeError, match="return bytes"):
        store.stage("scope:a", TextStream())
    assert list(store.staging_root.iterdir()) == []


def test_large_source_is_read_in_bounded_chunks(tmp_path):
    store = make_store(tmp_path, limit=3 * 1024 * 1024)
    payload = b"a" * (2 * 1024 * 1024 + 17)

    class ChunkCheckingStream(BytesIO):
        def __init__(self, content):
            super().__init__(content)
            self.read_sizes = []

        def read(self, size=-1):
            self.read_sizes.append(size)
            return super().read(size)

    stream = ChunkCheckingStream(payload)
    staged = store.stage("scope:a", stream)

    assert stream.read_sizes == [1024 * 1024] * 4
    assert staged.size_bytes == len(payload)
    stored = store.publish(staged)
    with store.open("scope:a", stored.digest) as source:
        assert source.read() == payload


def test_store_rejects_repository_paths_and_tampered_objects(tmp_path):
    with pytest.raises(ValueError, match="outside the repository"):
        ContentAddressedFileStore(
            REPOSITORY_ROOT / "prototype" / "bad-store",
            repository_root=REPOSITORY_ROOT,
        )

    store = make_store(tmp_path)
    original = b"not mutable"
    stored = store.publish(store.stage("scope:a", BytesIO(original)))
    namespace = hashlib.sha256(b"scope:a").hexdigest()
    path = store.root / namespace / stored.digest[:2] / stored.digest
    path.write_bytes(b"tampered")
    with pytest.raises(SourceIntegrityError, match="expected size and digest"):
        store.verify("scope:a", stored.digest)


def test_concurrent_publication_of_the_same_blob_is_safe(tmp_path):
    store = make_store(tmp_path)
    original = b"concurrent identical payload"

    def publish_one(_):
        return store.publish(store.stage("scope:a", BytesIO(original)))

    with ThreadPoolExecutor(max_workers=4) as executor:
        results = list(executor.map(publish_one, range(4)))

    assert {result.payload_ref for result in results} == {results[0].payload_ref}
    assert all(result.size_bytes == len(original) for result in results)
    assert store.verify("scope:a", results[0].digest) == len(original)
