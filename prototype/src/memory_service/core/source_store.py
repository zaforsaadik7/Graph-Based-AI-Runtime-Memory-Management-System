"""Immutable, scope-partitioned local storage for original source bytes."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

CHUNK_SIZE = 1024 * 1024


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


@dataclass(frozen=True)
class StoredSource:
    """An immutable source object and its safe, opaque reference."""

    payload_ref: str
    digest: str
    size_bytes: int


class SourceStore(Protocol):
    """Backend-neutral contract for writing and verifying original input bytes."""

    def stage(self, scope_id: str, stream: BinaryIO) -> StagedSource: ...

    def publish(self, staged: StagedSource) -> StoredSource: ...

    def verify(self, scope_id: str, digest: str) -> int: ...

    def open(self, scope_id: str, digest: str) -> BinaryIO: ...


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
        self.staging_root = self.root / ".staging"
        self.root.mkdir(parents=True, exist_ok=True)
        self.staging_root.mkdir(parents=True, exist_ok=True)
        if self.staging_root.is_symlink():
            raise ValueError("source store staging directory cannot be a symbolic link")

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
        descriptor, staging_name = tempfile.mkstemp(
            prefix="source-", suffix=".part", dir=self.staging_root
        )
        staging_path = Path(staging_name)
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
            )
        except BaseException:
            staging_path.unlink(missing_ok=True)
            raise

    def discard(self, staged: StagedSource) -> None:
        self._check_staging_path(staged)
        staged.staging_path.unlink(missing_ok=True)

    def publish(self, staged: StagedSource) -> StoredSource:
        self._check_staging_path(staged)
        namespace = hashlib.sha256(staged.scope_id.encode("utf-8")).hexdigest()
        target_dir = self.root / namespace / staged.digest[:2]
        target_dir.mkdir(parents=True, exist_ok=True)
        target_dir = target_dir.resolve()
        if self.root not in target_dir.parents:
            raise ValueError("source store object directory escaped the configured root")
        target = target_dir / staged.digest

        if target.exists():
            if target.is_symlink():
                raise SourceIntegrityError("source object cannot be a symbolic link")
            self._verify_path(target, staged.digest, staged.size_bytes)
            staged.staging_path.unlink(missing_ok=True)
        else:
            try:
                # A hard link publishes atomically without replacing an existing object.
                # Staging and target share the same root/filesystem by construction.
                os.link(staged.staging_path, target)
            except OSError:
                if not target.exists():
                    raise
                self._verify_path(target, staged.digest, staged.size_bytes)
                staged.staging_path.unlink(missing_ok=True)
            else:
                staged.staging_path.unlink()
            self._verify_path(target, staged.digest, staged.size_bytes)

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
