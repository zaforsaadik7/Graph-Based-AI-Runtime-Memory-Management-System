"""Immutable, scope-partitioned local storage for original source bytes."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Protocol

CHUNK_SIZE = 1024 * 1024
S3_SINGLE_PUT_LIMIT = 5 * 1024 * 1024 * 1024
LOCK_SHARDS = 257
STAGING_LOCK_SHARDS = 4093


class SourceStoreError(RuntimeError):
    """Base error for source payload persistence failures."""


class SourceTooLargeError(SourceStoreError):
    """Raised when a streamed source exceeds the configured byte limit."""


class SourceIntegrityError(SourceStoreError):
    """Raised when persisted bytes do not match their recorded digest."""


@dataclass(frozen=True)
class StagedSource:
    """A complete, hashed source in a private staging file, not yet published."""

    staging_path: Path
    scope_id: str
    digest: str
    size_bytes: int
    lease: _AdvisoryFileLock = field(repr=False, compare=False)


@dataclass(frozen=True)
class StoredSource:
    """An immutable source object and its safe, opaque reference."""

    payload_ref: str
    digest: str
    size_bytes: int


@dataclass(frozen=True)
class FileIdentity:
    """Stable local-file identity captured for a reviewed cleanup plan."""

    size_bytes: int
    device_id: int
    file_id: int


@dataclass(frozen=True)
class SourceObjectCandidate(FileIdentity):
    """A content-addressed source object found during cleanup planning."""

    payload_ref: str
    etag: str | None = None
    version_id: str | None = None


@dataclass(frozen=True)
class StagingFileCandidate(FileIdentity):
    """A staged file found after obtaining its writer/cleanup lock."""

    name: str
    content_sha256: str
    staging_store_id: str


class SourceStore(Protocol):
    """Backend-neutral contract for writing and verifying original input bytes."""

    root: Path
    cleanup_plan_root: Path

    def stage(self, scope_id: str, stream: BinaryIO) -> StagedSource: ...

    def publish(self, staged: StagedSource) -> StoredSource: ...

    def discard(self, staged: StagedSource) -> None: ...

    def verify(self, scope_id: str, digest: str) -> int: ...

    def open(self, scope_id: str, digest: str) -> BinaryIO: ...

    def object_lock(self, payload_ref: str) -> object: ...

    @property
    def store_id(self) -> str: ...

    def iter_objects(self) -> Iterator[SourceObjectCandidate]: ...

    def inspect_object(self, payload_ref: str) -> SourceObjectCandidate | None: ...

    def delete_object(
        self, payload_ref: str, *, expected: SourceObjectCandidate | None = None
    ) -> bool: ...

    def iter_staging_candidates(self) -> Iterator[StagingFileCandidate]: ...

    def delete_staging_candidate(self, candidate: StagingFileCandidate) -> bool: ...

    def payload_ref(self, scope_id: str, digest: str) -> str: ...


class ContentAddressedFileStore:
    """Local prototype adapter; files are immutable and isolated by memory scope."""

    def __init__(
        self,
        root: str | Path,
        *,
        repository_root: str | Path,
        max_source_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        if max_source_bytes <= 0:
            raise ValueError("max_source_bytes must be positive")
        configured_root = Path(root).expanduser()
        if configured_root.is_symlink():
            raise ValueError("source store root cannot be a symbolic link")
        self.root = configured_root.resolve()
        repo = Path(repository_root).expanduser().resolve()
        if self.root == repo or repo in self.root.parents or self.root in repo.parents:
            raise ValueError("source store root must be outside the repository")
        self.max_source_bytes = max_source_bytes
        self.case_insensitive_paths = os.name == "nt"
        store_root = str(self.root).casefold() if self.case_insensitive_paths else str(self.root)
        self.store_id = hashlib.sha256(store_root.encode("utf-8")).hexdigest()
        self.staging_root = self.root / ".staging"
        self.lock_root = self.root / ".locks"
        self.cleanup_plan_root = self.root / ".cleanup-plans"
        self.root.mkdir(parents=True, exist_ok=True)
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.lock_root.mkdir(parents=True, exist_ok=True)
        self.cleanup_plan_root.mkdir(parents=True, exist_ok=True)
        if self.staging_root.is_symlink():
            raise ValueError("source store staging directory cannot be a symbolic link")
        if self.lock_root.is_symlink():
            raise ValueError("source store lock directory cannot be a symbolic link")
        if self.cleanup_plan_root.is_symlink():
            raise ValueError("source store cleanup-plan directory cannot be a symbolic link")

    @classmethod
    def from_environment(cls, *, repository_root: str | Path) -> ContentAddressedFileStore:
        root = os.environ.get("SOURCE_STORE_ROOT", "").strip()
        if not root:
            raise ValueError("SOURCE_STORE_ROOT must point to a directory outside the repository")
        max_source_bytes = int(os.environ.get("SOURCE_STORE_MAX_BYTES", str(100 * 1024 * 1024)))
        return cls(root, repository_root=repository_root, max_source_bytes=max_source_bytes)

    def stage(self, scope_id: str, stream: BinaryIO) -> StagedSource:
        if not scope_id.strip():
            raise ValueError("scope_id cannot be empty")
        digest = hashlib.sha256()
        size_bytes = 0
        # Acquire the cleanup lease before making the file visible. Otherwise a
        # concurrent cleanup could see the new file before its writer locks it.
        while True:
            staging_path = self.staging_root / f"source-{secrets.token_hex(16)}.part"
            lease = self._staging_lock(staging_path.name)
            lease.__enter__()
            try:
                descriptor = os.open(
                    staging_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
                break
            except FileExistsError:
                lease.__exit__(None, None, None)
            except BaseException:
                lease.__exit__(None, None, None)
                raise
        try:
            with os.fdopen(descriptor, "wb") as destination:
                while chunk := stream.read(CHUNK_SIZE):
                    if not isinstance(chunk, bytes):
                        raise TypeError("source stream must return bytes")
                    size_bytes += len(chunk)
                    if size_bytes > self.max_source_bytes:
                        raise SourceTooLargeError(
                            f"source exceeds configured limit of {self.max_source_bytes} bytes"
                        )
                    digest.update(chunk)
                    destination.write(chunk)
                destination.flush()
                os.fsync(destination.fileno())
            return StagedSource(
                staging_path=staging_path,
                scope_id=scope_id,
                digest=digest.hexdigest(),
                size_bytes=size_bytes,
                lease=lease,
            )
        except BaseException:
            staging_path.unlink(missing_ok=True)
            lease.__exit__(None, None, None)
            raise

    def discard(self, staged: StagedSource) -> None:
        self._check_staging_path(staged)
        try:
            staged.staging_path.unlink(missing_ok=True)
        finally:
            staged.lease.__exit__(None, None, None)

    def publish(self, staged: StagedSource) -> StoredSource:
        self._check_staging_path(staged)
        namespace = hashlib.sha256(staged.scope_id.encode("utf-8")).hexdigest()
        target_dir = self.root / namespace / staged.digest[:2]
        target_dir.mkdir(parents=True, exist_ok=True)
        target_dir = target_dir.resolve()
        if self.root not in target_dir.parents:
            raise ValueError("source store object directory escaped the configured root")
        target = target_dir / staged.digest

        try:
            if target.exists():
                if target.is_symlink():
                    raise SourceIntegrityError("source object cannot be a symbolic link")
                self._verify_path(target, staged.digest, staged.size_bytes)
                staged.staging_path.unlink(missing_ok=True)
            else:
                try:
                    _publish_no_replace(staged.staging_path, target)
                except OSError:
                    if not target.exists():
                        raise
                    self._verify_path(target, staged.digest, staged.size_bytes)
                    staged.staging_path.unlink(missing_ok=True)
                self._verify_path(target, staged.digest, staged.size_bytes)
        finally:
            staged.lease.__exit__(None, None, None)

        payload_ref = f"filecas://{namespace}/{staged.digest}"
        return StoredSource(
            payload_ref=payload_ref,
            digest=staged.digest,
            size_bytes=staged.size_bytes,
        )

    def verify(self, scope_id: str, digest: str) -> int:
        path = self._object_path(scope_id, digest)
        try:
            size_bytes = path.stat().st_size
        except FileNotFoundError as error:
            raise SourceIntegrityError("source object is missing") from error
        self._verify_path(path, digest, size_bytes)
        return size_bytes

    def open(self, scope_id: str, digest: str) -> BinaryIO:
        path = self._object_path(scope_id, digest)
        try:
            source = path.open("rb")
        except FileNotFoundError as error:
            raise SourceIntegrityError("source object is missing") from error
        try:
            self._verify_stream(source, digest)
            source.seek(0)
            return source
        except BaseException:
            source.close()
            raise

    def _object_path(self, scope_id: str, digest: str) -> Path:
        if not scope_id.strip() or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("scope and SHA-256 digest are invalid")
        namespace = hashlib.sha256(scope_id.encode("utf-8")).hexdigest()
        path = (self.root / namespace / digest[:2] / digest).resolve()
        if self.root not in path.parents:
            raise ValueError("source reference escaped the configured store")
        return path

    def payload_ref(self, scope_id: str, digest: str) -> str:
        if not scope_id.strip() or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("scope and SHA-256 digest are invalid")
        namespace = hashlib.sha256(scope_id.encode("utf-8")).hexdigest()
        return f"filecas://{namespace}/{digest}"

    def object_lock(self, payload_ref: str):
        namespace, digest = _parse_payload_ref(payload_ref)
        shard = int(hashlib.sha256(f"{namespace}:{digest}".encode()).hexdigest()[:8], 16)
        return _AdvisoryFileLock(self.lock_root / f"object-{shard % LOCK_SHARDS:03d}.lock")

    def _staging_lock(self, staging_name: str):
        shard = int(hashlib.sha256(staging_name.encode()).hexdigest()[:8], 16)
        return _AdvisoryFileLock(self.lock_root / f"staging-{shard % STAGING_LOCK_SHARDS:04d}.lock")

    def iter_objects(self) -> Iterator[SourceObjectCandidate]:
        for namespace_dir in self.root.iterdir():
            if not namespace_dir.is_dir() or namespace_dir.is_symlink():
                continue
            if not re.fullmatch(r"[0-9a-f]{64}", namespace_dir.name):
                continue
            for prefix_dir in namespace_dir.iterdir():
                if not prefix_dir.is_dir() or prefix_dir.is_symlink():
                    continue
                for path in prefix_dir.iterdir():
                    if path.is_symlink() or not path.is_file():
                        continue
                    if not re.fullmatch(r"[0-9a-f]{64}", path.name):
                        continue
                    try:
                        stat = path.stat()
                    except FileNotFoundError:
                        continue
                    if path.parent.name == path.name[:2]:
                        yield SourceObjectCandidate(
                            payload_ref=f"filecas://{namespace_dir.name}/{path.name}",
                            size_bytes=stat.st_size,
                            device_id=stat.st_dev,
                            file_id=stat.st_ino,
                        )

    def inspect_object(self, payload_ref: str) -> SourceObjectCandidate | None:
        namespace, digest = _parse_payload_ref(payload_ref)
        path = self.root / namespace / digest[:2] / digest
        if path.is_symlink() or not path.is_file():
            return None
        if self.root not in path.resolve().parents:
            raise ValueError("source reference escaped the configured store")
        stat = path.stat()
        return SourceObjectCandidate(
            payload_ref=payload_ref,
            size_bytes=stat.st_size,
            device_id=stat.st_dev,
            file_id=stat.st_ino,
        )

    def delete_object(
        self, payload_ref: str, *, expected: SourceObjectCandidate | None = None
    ) -> bool:
        namespace, digest = _parse_payload_ref(payload_ref)
        path = (self.root / namespace / digest[:2] / digest).resolve()
        if self.root not in path.parents:
            raise ValueError("source reference escaped the configured store")
        if path.is_symlink():
            raise SourceIntegrityError("source object cannot be a symbolic link")
        try:
            current = self.inspect_object(payload_ref)
            if current is None or (expected is not None and current != expected):
                return False
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def iter_staging_candidates(self) -> Iterator[StagingFileCandidate]:
        for path in self.staging_root.glob("source-*.part"):
            if (
                not re.fullmatch(r"source-[0-9a-f]{32}\.part", path.name)
                or path.is_symlink()
                or not path.is_file()
            ):
                continue
            with self._staging_lock(path.name):
                try:
                    if path.is_file() and not path.is_symlink():
                        stat = path.stat()
                        yield StagingFileCandidate(
                            name=path.name,
                            size_bytes=stat.st_size,
                            device_id=stat.st_dev,
                            file_id=stat.st_ino,
                            content_sha256=self._hash_file(path),
                            staging_store_id=self.store_id,
                        )
                except FileNotFoundError:
                    continue

    def delete_staging_candidate(self, candidate: StagingFileCandidate) -> bool:
        if not re.fullmatch(r"source-[0-9a-f]{32}\.part", candidate.name):
            raise ValueError("invalid staging candidate name")
        if candidate.staging_store_id != self.store_id:
            return False
        path = self.staging_root / candidate.name
        if path.is_symlink():
            return False
        with self._staging_lock(path.name):
            try:
                stat = path.stat()
            except FileNotFoundError:
                return False
            if (
                not path.is_file()
                or stat.st_size != candidate.size_bytes
                or stat.st_dev != candidate.device_id
                or stat.st_ino != candidate.file_id
                or self._hash_file(path) != candidate.content_sha256
            ):
                return False
            path.unlink()
            return True

    @staticmethod
    def _hash_file(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(CHUNK_SIZE):
                digest.update(chunk)
        return digest.hexdigest()

    def _check_staging_path(self, staged: StagedSource) -> None:
        path = staged.staging_path.resolve()
        if path.parent != self.staging_root.resolve() or not path.name.endswith(".part"):
            raise ValueError("staged source is outside the store's staging directory")

    @staticmethod
    def _verify_path(path: Path, expected_digest: str, expected_size: int) -> None:
        digest = hashlib.sha256()
        size_bytes = 0
        with path.open("rb") as source:
            while chunk := source.read(CHUNK_SIZE):
                size_bytes += len(chunk)
                digest.update(chunk)
        if size_bytes != expected_size or digest.hexdigest() != expected_digest:
            raise SourceIntegrityError("stored source does not match its expected size and digest")

    @staticmethod
    def _verify_stream(source: BinaryIO, expected_digest: str) -> None:
        digest = hashlib.sha256()
        while chunk := source.read(CHUNK_SIZE):
            digest.update(chunk)
        if digest.hexdigest() != expected_digest:
            raise SourceIntegrityError("stored source does not match its expected digest")


class _AdvisoryFileLock:
    """Cross-process advisory lock backed by standard-library OS primitives."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._file: BinaryIO | None = None

    def __enter__(self) -> _AdvisoryFileLock:
        self._file = self.path.open("a+b")
        try:
            self._file.seek(0, os.SEEK_END)
            if self._file.tell() == 0:
                self._file.write(b"\0")
                self._file.flush()
            deadline = time.monotonic() + 60
            while True:
                try:
                    if sys.platform == "win32":
                        import msvcrt

                        self._file.seek(0)
                        msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    return self
                except (OSError, BlockingIOError) as error:
                    if time.monotonic() >= deadline:
                        raise TimeoutError(
                            f"timed out acquiring source-store lock {self.path.name}"
                        ) from error
                    time.sleep(0.05)
        except BaseException:
            self._file.close()
            self._file = None
            raise

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        if self._file is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt

                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_UN)
        finally:
            self._file.close()
            self._file = None


def _parse_payload_ref(payload_ref: str) -> tuple[str, str]:
    match = re.fullmatch(r"filecas://([0-9a-f]{64})/([0-9a-f]{64})", payload_ref)
    if match is None:
        raise ValueError("source payload reference is invalid")
    return match.group(1), match.group(2)


class S3ContentAddressedSourceStore:
    """Shared AWS S3 adapter with local worker staging and conditional writes."""

    def __init__(
        self,
        *,
        bucket: str,
        staging_root: str | Path,
        repository_root: str | Path,
        client,
        key_prefix: str = "graph-memory/sources",
        max_source_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        if not re.fullmatch(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]", bucket):
            raise ValueError("S3 bucket name is invalid")
        if max_source_bytes <= 0 or max_source_bytes > S3_SINGLE_PUT_LIMIT:
            raise ValueError("S3 source limit must be positive and at most 5 GiB")
        normalized_prefix = key_prefix.strip("/")
        if not normalized_prefix or any(
            part in {".", ".."} for part in normalized_prefix.split("/")
        ):
            raise ValueError("S3 key prefix is invalid")
        self.bucket = bucket
        self.key_prefix = normalized_prefix
        self.client = client
        self._ensure_versioning_enabled()
        self._staging = ContentAddressedFileStore(
            staging_root,
            repository_root=repository_root,
            max_source_bytes=max_source_bytes,
        )
        self.root = self._staging.root
        self.cleanup_plan_root = self._staging.cleanup_plan_root
        self.staging_root = self._staging.staging_root
        self.case_insensitive_paths = self._staging.case_insensitive_paths
        self.max_source_bytes = max_source_bytes
        client_meta = getattr(client, "meta", None)
        endpoint = getattr(client_meta, "endpoint_url", None) or "https://s3.amazonaws.com"
        store_binding = f"{endpoint}|s3://{bucket}/{normalized_prefix}/"
        self.store_id = hashlib.sha256(store_binding.encode("utf-8")).hexdigest()

    @classmethod
    def from_environment(cls, *, repository_root: str | Path) -> S3ContentAddressedSourceStore:
        import boto3
        from botocore.config import Config

        bucket = os.environ.get("SOURCE_STORE_BUCKET", "").strip()
        staging_root = os.environ.get("SOURCE_STORE_STAGING_ROOT", "").strip()
        if not bucket or not staging_root:
            raise ValueError(
                "S3 storage requires SOURCE_STORE_BUCKET and SOURCE_STORE_STAGING_ROOT"
            )
        client = boto3.client(
            "s3",
            region_name=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"),
            endpoint_url=os.environ.get("SOURCE_STORE_S3_ENDPOINT_URL") or None,
            config=Config(
                connect_timeout=5,
                read_timeout=60,
                retries={"mode": "standard", "max_attempts": 3},
            ),
        )
        return cls(
            bucket=bucket,
            staging_root=staging_root,
            repository_root=repository_root,
            client=client,
            key_prefix=os.environ.get("SOURCE_STORE_S3_PREFIX", "graph-memory/sources"),
            max_source_bytes=int(os.environ.get("SOURCE_STORE_MAX_BYTES", str(100 * 1024 * 1024))),
        )

    def stage(self, scope_id: str, stream: BinaryIO) -> StagedSource:
        return self._staging.stage(scope_id, stream)

    def discard(self, staged: StagedSource) -> None:
        self._staging.discard(staged)

    def payload_ref(self, scope_id: str, digest: str) -> str:
        if not scope_id.strip() or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("scope and SHA-256 digest are invalid")
        namespace = hashlib.sha256(scope_id.encode("utf-8")).hexdigest()
        return f"s3cas://{namespace}/{digest}"

    def _parse_ref(self, payload_ref: str) -> tuple[str, str]:
        match = re.fullmatch(r"s3cas://([0-9a-f]{64})/([0-9a-f]{64})", payload_ref)
        if match is None:
            raise ValueError("S3 payload reference is invalid")
        return match.group(1), match.group(2)

    def _key(self, payload_ref: str) -> str:
        namespace, digest = self._parse_ref(payload_ref)
        return f"{self.key_prefix}/{namespace}/{digest[:2]}/{digest}"

    def _ensure_versioning_enabled(self) -> None:
        response = self.client.get_bucket_versioning(Bucket=self.bucket)
        if response.get("Status") != "Enabled":
            raise ValueError("shared S3 storage requires bucket versioning to be Enabled")

    def publish(self, staged: StagedSource) -> StoredSource:
        try:
            self._ensure_versioning_enabled()
            payload_ref = self.payload_ref(staged.scope_id, staged.digest)
            key = self._key(payload_ref)
            for attempt in range(3):
                try:
                    with staged.staging_path.open("rb") as body:
                        self.client.put_object(
                            Bucket=self.bucket,
                            Key=key,
                            Body=body,
                            IfNoneMatch="*",
                            Metadata={
                                "sha256": staged.digest,
                                "size-bytes": str(staged.size_bytes),
                            },
                        )
                    break
                except Exception as error:
                    code = _s3_error_code(error)
                    if code in {"PreconditionFailed", "412"}:
                        self.verify(staged.scope_id, staged.digest)
                        break
                    if code not in {"ConditionalRequestConflict", "409"} or attempt == 2:
                        raise
            self.verify(staged.scope_id, staged.digest)
            return StoredSource(
                payload_ref=payload_ref, digest=staged.digest, size_bytes=staged.size_bytes
            )
        finally:
            self.discard(staged)

    def verify(self, scope_id: str, digest: str) -> int:
        payload_ref = self.payload_ref(scope_id, digest)
        response = self.client.get_object(Bucket=self.bucket, Key=self._key(payload_ref))
        actual = hashlib.sha256()
        size = 0
        body = response["Body"]
        try:
            while chunk := body.read(CHUNK_SIZE):
                actual.update(chunk)
                size += len(chunk)
        finally:
            body.close()
        metadata = response.get("Metadata", {})
        if not response.get("VersionId") or response["VersionId"] == "null":
            raise SourceIntegrityError("S3 object is not protected by an immutable version ID")
        if actual.hexdigest() != digest or metadata.get("sha256") != digest:
            raise SourceIntegrityError("stored S3 object does not match its expected digest")
        if size != int(metadata.get("size-bytes", "-1")):
            raise SourceIntegrityError("stored S3 object does not match its expected size")
        return size

    def open(self, scope_id: str, digest: str) -> BinaryIO:
        payload_ref = self.payload_ref(scope_id, digest)
        response = self.client.get_object(Bucket=self.bucket, Key=self._key(payload_ref))
        temporary = tempfile.TemporaryFile(mode="w+b")
        actual = hashlib.sha256()
        size = 0
        body = response["Body"]
        try:
            while chunk := body.read(CHUNK_SIZE):
                actual.update(chunk)
                size += len(chunk)
                temporary.write(chunk)
        except BaseException:
            temporary.close()
            raise
        finally:
            body.close()
        metadata = response.get("Metadata", {})
        if not response.get("VersionId") or response["VersionId"] == "null":
            temporary.close()
            raise SourceIntegrityError("S3 object is not protected by an immutable version ID")
        if actual.hexdigest() != digest or metadata.get("sha256") != digest:
            temporary.close()
            raise SourceIntegrityError("stored S3 object does not match its expected digest")
        if size != int(metadata.get("size-bytes", "-1")):
            temporary.close()
            raise SourceIntegrityError("stored S3 object does not match its expected size")
        temporary.seek(0)
        return temporary

    def object_lock(self, payload_ref: str):
        self._parse_ref(payload_ref)
        return nullcontext()

    def iter_objects(self) -> Iterator[SourceObjectCandidate]:
        paginator = self.client.get_paginator("list_objects_v2")
        prefix = f"{self.key_prefix}/"
        for page in paginator.paginate(Bucket=self.bucket, Prefix=prefix):
            for item in page.get("Contents", []):
                key = item["Key"]
                suffix = key[len(prefix) :] if key.startswith(prefix) else ""
                match = re.fullmatch(r"([0-9a-f]{64})/[0-9a-f]{2}/([0-9a-f]{64})", suffix)
                if match is None:
                    continue
                namespace, digest = match.groups()
                if digest[:2] != key.rsplit("/", 2)[-2]:
                    continue
                ref = f"s3cas://{namespace}/{digest}"
                candidate = self.inspect_object(ref)
                if candidate is not None:
                    yield candidate

    def inspect_object(self, payload_ref: str) -> SourceObjectCandidate | None:
        key = self._key(payload_ref)
        try:
            response = self.client.head_object(Bucket=self.bucket, Key=key)
        except Exception as error:
            if _s3_error_code(error) in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise
        return SourceObjectCandidate(
            payload_ref=payload_ref,
            size_bytes=int(response["ContentLength"]),
            device_id=0,
            file_id=0,
            etag=response.get("ETag"),
            version_id=response.get("VersionId"),
        )

    def delete_object(
        self, payload_ref: str, *, expected: SourceObjectCandidate | None = None
    ) -> bool:
        candidate = expected or self.inspect_object(payload_ref)
        if candidate is None:
            return False
        if candidate.payload_ref != payload_ref:
            raise ValueError("cleanup candidate does not match the requested object")
        if not candidate.version_id or candidate.version_id == "null":
            return False
        self._ensure_versioning_enabled()
        try:
            self.client.delete_object(
                Bucket=self.bucket,
                Key=self._key(payload_ref),
                VersionId=candidate.version_id,
            )
            return True
        except Exception as error:
            if _s3_error_code(error) in {
                "404",
                "NoSuchKey",
                "NotFound",
                "PreconditionFailed",
                "412",
                "ConditionalRequestConflict",
                "409",
            }:
                return False
            raise

    def iter_staging_candidates(self) -> Iterator[StagingFileCandidate]:
        return self._staging.iter_staging_candidates()

    def delete_staging_candidate(self, candidate: StagingFileCandidate) -> bool:
        return self._staging.delete_staging_candidate(candidate)


def _s3_error_code(error: Exception) -> str | None:
    response = getattr(error, "response", None)
    if not isinstance(response, dict):
        return None
    code = response.get("Error", {}).get("Code")
    return None if code is None else str(code)


def source_store_from_environment(*, repository_root: str | Path) -> SourceStore:
    backend = os.environ.get("SOURCE_STORE_BACKEND", "file").strip().lower()
    if backend == "file":
        return ContentAddressedFileStore.from_environment(repository_root=repository_root)
    if backend == "s3":
        return S3ContentAddressedSourceStore.from_environment(repository_root=repository_root)
    raise ValueError("SOURCE_STORE_BACKEND must be 'file' or 's3'")


def _publish_no_replace(source: Path, target: Path) -> None:
    """Publish atomically without replacing; request write-through on Windows."""
    if sys.platform == "win32":
        import ctypes

        move_file_ex = ctypes.windll.kernel32.MoveFileExW
        move_file_ex.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_ulong]
        move_file_ex.restype = ctypes.c_int
        if not move_file_ex(str(source), str(target), 0x00000008):  # MOVEFILE_WRITE_THROUGH
            raise ctypes.WinError()
        return
    os.link(source, target)
    source.unlink()
