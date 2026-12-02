"""Immutable, scope-partitioned local storage for original source bytes."""

from __future__ import annotations

import hashlib
import math
import os
import re
import secrets
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Protocol

CHUNK_SIZE = 1024 * 1024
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
class SourceObjectCandidate:
    """A source object old enough to be considered by safe reconciliation."""

    payload_ref: str
    modified_at: float
    size_bytes: int


class SourceStore(Protocol):
    """Backend-neutral contract for writing and verifying original input bytes."""

    def stage(self, scope_id: str, stream: BinaryIO) -> StagedSource: ...

    def publish(self, staged: StagedSource) -> StoredSource: ...

    def verify(self, scope_id: str, digest: str) -> int: ...

    def open(self, scope_id: str, digest: str) -> BinaryIO: ...

    def object_lock(self, payload_ref: str) -> object: ...

    def iter_objects_older_than(self, cutoff: float) -> Iterator[SourceObjectCandidate]: ...

    def object_is_older_than(self, payload_ref: str, cutoff: float) -> bool: ...

    def delete_object(self, payload_ref: str) -> bool: ...

    def mark_orphan_candidate(self, payload_ref: str, *, at: float) -> float: ...

    def orphan_marked_at(self, payload_ref: str) -> float | None: ...

    def clear_orphan_marker(self, payload_ref: str) -> None: ...

    def cleanup_staging(self, cutoff: float) -> int: ...

    def count_staging_older_than(self, cutoff: float) -> int: ...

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
        self.staging_root = self.root / ".staging"
        self.lock_root = self.root / ".locks"
        self.orphan_root = self.root / ".orphans"
        self.root.mkdir(parents=True, exist_ok=True)
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self.lock_root.mkdir(parents=True, exist_ok=True)
        self.orphan_root.mkdir(parents=True, exist_ok=True)
        if self.staging_root.is_symlink():
            raise ValueError("source store staging directory cannot be a symbolic link")
        if self.lock_root.is_symlink():
            raise ValueError("source store lock directory cannot be a symbolic link")
        if self.orphan_root.is_symlink():
            raise ValueError("source store orphan marker directory cannot be a symbolic link")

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

    def mark_orphan_candidate(self, payload_ref: str, *, at: float) -> float:
        namespace, digest = _parse_payload_ref(payload_ref)
        marker = self._orphan_marker_path(namespace, digest)
        marker.parent.mkdir(parents=True, exist_ok=True)
        if marker.is_symlink():
            raise SourceIntegrityError("orphan marker cannot be a symbolic link")
        try:
            marked_at = float(marker.read_text(encoding="ascii"))
            if math.isfinite(marked_at) and marked_at >= 0:
                return marked_at
            raise ValueError("orphan marker timestamp is outside the valid range")
        except FileNotFoundError:
            pass
        except ValueError:
            marker.unlink(missing_ok=True)
        try:
            with marker.open("x", encoding="ascii") as stream:
                stream.write(f"{at:.6f}")
                stream.flush()
                os.fsync(stream.fileno())
            return at
        except FileExistsError:
            return float(marker.read_text(encoding="ascii"))

    def orphan_marked_at(self, payload_ref: str) -> float | None:
        namespace, digest = _parse_payload_ref(payload_ref)
        marker = self._orphan_marker_path(namespace, digest)
        if marker.is_symlink():
            raise SourceIntegrityError("orphan marker cannot be a symbolic link")
        try:
            marked_at = float(marker.read_text(encoding="ascii"))
            if not math.isfinite(marked_at) or marked_at < 0:
                raise ValueError("orphan marker timestamp is outside the valid range")
            return marked_at
        except FileNotFoundError:
            return None
        except ValueError as error:
            raise SourceIntegrityError("orphan marker timestamp is invalid") from error

    def clear_orphan_marker(self, payload_ref: str) -> None:
        namespace, digest = _parse_payload_ref(payload_ref)
        marker = self._orphan_marker_path(namespace, digest)
        if marker.is_symlink():
            raise SourceIntegrityError("orphan marker cannot be a symbolic link")
        marker.unlink(missing_ok=True)

    def _orphan_marker_path(self, namespace: str, digest: str) -> Path:
        path = self.orphan_root / namespace / f"{digest}.orphaned-at"
        if self.orphan_root not in path.resolve().parents:
            raise ValueError("orphan marker path escaped the configured store")
        return path

    def object_lock(self, payload_ref: str):
        namespace, digest = _parse_payload_ref(payload_ref)
        shard = int(hashlib.sha256(f"{namespace}:{digest}".encode()).hexdigest()[:8], 16)
        return _AdvisoryFileLock(self.lock_root / f"object-{shard % LOCK_SHARDS:03d}.lock")

    def _staging_lock(self, staging_name: str):
        shard = int(hashlib.sha256(staging_name.encode()).hexdigest()[:8], 16)
        return _AdvisoryFileLock(self.lock_root / f"staging-{shard % STAGING_LOCK_SHARDS:04d}.lock")

    def iter_objects_older_than(self, cutoff: float) -> Iterator[SourceObjectCandidate]:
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
                    if stat.st_mtime <= cutoff and path.parent.name == path.name[:2]:
                        yield SourceObjectCandidate(
                            payload_ref=f"filecas://{namespace_dir.name}/{path.name}",
                            modified_at=stat.st_mtime,
                            size_bytes=stat.st_size,
                        )

    def object_is_older_than(self, payload_ref: str, cutoff: float) -> bool:
        namespace, digest = _parse_payload_ref(payload_ref)
        path = (self.root / namespace / digest[:2] / digest).resolve()
        if self.root not in path.parents or path.is_symlink() or not path.is_file():
            return False
        return path.stat().st_mtime <= cutoff

    def delete_object(self, payload_ref: str) -> bool:
        namespace, digest = _parse_payload_ref(payload_ref)
        path = (self.root / namespace / digest[:2] / digest).resolve()
        if self.root not in path.parents:
            raise ValueError("source reference escaped the configured store")
        if path.is_symlink():
            raise SourceIntegrityError("source object cannot be a symbolic link")
        try:
            path.unlink()
            self.clear_orphan_marker(payload_ref)
            return True
        except FileNotFoundError:
            return False

    def cleanup_staging(self, cutoff: float) -> int:
        removed = 0
        for path in self.staging_root.glob("source-*.part"):
            if path.is_symlink() or not path.is_file():
                continue
            with self._staging_lock(path.name):
                if path.is_file() and path.stat().st_mtime <= cutoff:
                    try:
                        path.unlink()
                        removed += 1
                    except FileNotFoundError:
                        continue
        return removed

    def count_staging_older_than(self, cutoff: float) -> int:
        count = 0
        for path in self.staging_root.glob("source-*.part"):
            if path.is_symlink() or not path.is_file():
                continue
            with self._staging_lock(path.name):
                try:
                    if path.is_file() and path.stat().st_mtime <= cutoff:
                        count += 1
                except FileNotFoundError:
                    continue
        return count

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
