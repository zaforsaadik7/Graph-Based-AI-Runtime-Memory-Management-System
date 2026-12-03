"""Reviewable, clock-independent cleanup plans for source-store files."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from memory_service.core.source_intake import IntakeRepository, payload_lifecycle_lock
from memory_service.core.source_store import (
    SourceObjectCandidate,
    SourceStore,
    StagingFileCandidate,
)

MAX_CLEANUP_CANDIDATES = 50_000
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
PAYLOAD_REF_PATTERN = re.compile(r"(?:filecas|s3cas)://[0-9a-f]{64}/[0-9a-f]{64}")
STAGING_NAME_PATTERN = re.compile(r"source-[0-9a-f]{32}\.part")


@dataclass(frozen=True)
class CleanupManifest:
    """Exact file identities approved for review before deletion is attempted."""

    plan_id: str
    store_id: str
    objects: tuple[SourceObjectCandidate, ...]
    staging_files: tuple[StagingFileCandidate, ...]
    schema_version: int = 1

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True) + "\n"

    @classmethod
    def from_json(cls, content: str) -> CleanupManifest:
        if len(content.encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError("cleanup manifest exceeds the size limit")
        try:
            data = json.loads(content)
        except json.JSONDecodeError as error:
            raise ValueError("cleanup manifest is not valid JSON") from error
        if not isinstance(data, dict) or set(data) != {
            "plan_id",
            "schema_version",
            "store_id",
            "objects",
            "staging_files",
        }:
            raise ValueError("cleanup manifest has an unsupported structure")
        if type(data["schema_version"]) is not int or data["schema_version"] != 1:
            raise ValueError("cleanup manifest schema version is unsupported")
        try:
            uuid.UUID(data["plan_id"])
        except (ValueError, TypeError, AttributeError) as error:
            raise ValueError("cleanup manifest plan ID is invalid") from error
        if not isinstance(data["store_id"], str) or not re.fullmatch(
            r"[0-9a-f]{64}", data["store_id"]
        ):
            raise ValueError("cleanup manifest store ID is invalid")
        if not isinstance(data["objects"], list) or not isinstance(data["staging_files"], list):
            raise ValueError("cleanup manifest candidate lists are invalid")
        if len(data["objects"]) + len(data["staging_files"]) > MAX_CLEANUP_CANDIDATES:
            raise ValueError("cleanup manifest contains too many candidates")

        objects = tuple(
            _parse_candidate(SourceObjectCandidate, item, "object") for item in data["objects"]
        )
        staging_files = tuple(
            _parse_candidate(StagingFileCandidate, item, "staging file")
            for item in data["staging_files"]
        )
        object_refs = [candidate.payload_ref for candidate in objects]
        staging_names = [candidate.name for candidate in staging_files]
        if len(set(object_refs)) != len(object_refs) or len(set(staging_names)) != len(
            staging_names
        ):
            raise ValueError("cleanup manifest contains duplicate candidates")
        return cls(
            plan_id=data["plan_id"],
            store_id=data["store_id"],
            objects=objects,
            staging_files=staging_files,
        )


def _parse_candidate(candidate_type: type, item: Any, label: str):
    if not isinstance(item, dict):
        raise ValueError(f"cleanup manifest {label} candidate is invalid")
    expected = {"size_bytes", "device_id", "file_id"}
    identity: dict[str, int] = {}
    for key in expected:
        value = item.get(key)
        if type(value) is not int or value < 0:
            raise ValueError(f"cleanup manifest {label} identity is invalid")
        identity[key] = value
    if candidate_type is SourceObjectCandidate:
        allowed_fields = expected | {"payload_ref", "etag", "version_id"}
        if (
            not expected.issubset(item)
            or not {"payload_ref"}.issubset(item)
            or set(item) - allowed_fields
        ):
            raise ValueError("cleanup manifest object candidate has unknown fields")
        payload_ref = item["payload_ref"]
        if not isinstance(payload_ref, str) or not PAYLOAD_REF_PATTERN.fullmatch(payload_ref):
            raise ValueError("cleanup manifest payload reference is invalid")
        etag = item.get("etag")
        if etag is not None and (not isinstance(etag, str) or len(etag) > 256):
            raise ValueError("cleanup manifest object ETag is invalid")
        version_id = item.get("version_id")
        if version_id is not None and (
            not isinstance(version_id, str) or not version_id or len(version_id) > 1024
        ):
            raise ValueError("cleanup manifest object version ID is invalid")
        return SourceObjectCandidate(
            payload_ref=payload_ref,
            etag=etag,
            version_id=version_id,
            **identity,
        )
    if set(item) not in (
        expected | {"name", "content_sha256"},
        expected | {"name", "content_sha256", "staging_store_id"},
    ):
        raise ValueError("cleanup manifest staging candidate has unknown fields")
    name = item["name"]
    if not isinstance(name, str) or not STAGING_NAME_PATTERN.fullmatch(name):
        raise ValueError("cleanup manifest staging filename is invalid")
    content_sha256 = item.get("content_sha256")
    if not isinstance(content_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", content_sha256):
        raise ValueError("cleanup manifest staging digest is invalid")
    staging_store_id = item.get("staging_store_id", "")
    if not isinstance(staging_store_id, str) or (
        staging_store_id and not re.fullmatch(r"[0-9a-f]{64}", staging_store_id)
    ):
        raise ValueError("cleanup manifest staging-store identity is invalid")
    return StagingFileCandidate(
        name=name,
        content_sha256=content_sha256,
        staging_store_id=staging_store_id,
        **identity,
    )


@dataclass(frozen=True)
class CleanupPlanResult:
    """Counts and the immutable manifest produced by the review pass."""

    manifest: CleanupManifest
    candidates_checked: int
    referenced_kept: int


@dataclass(frozen=True)
class CleanupApplyResult:
    """Outcome of applying a reviewed manifest after fresh safety checks."""

    plan_id: str
    object_candidates: int
    objects_deleted: int
    referenced_objects_kept: int
    changed_or_missing_objects_skipped: int
    staging_candidates: int
    staging_files_deleted: int
    changed_or_missing_staging_skipped: int


class SourceReconciler:
    """Plan file cleanup and apply it only after review and fresh lock checks."""

    def __init__(self, source_store: SourceStore, repository: IntakeRepository) -> None:
        self.source_store = source_store
        self.repository = repository
        self.store_id = source_store.store_id

    def create_manifest(self) -> CleanupPlanResult:
        """List unreferenced object and abandoned staging identities; never delete."""
        objects: list[SourceObjectCandidate] = []
        staging_files: list[StagingFileCandidate] = []
        checked = 0
        referenced = 0
        for candidate in self.source_store.iter_objects():
            with payload_lifecycle_lock(
                self.source_store, self.repository, candidate.payload_ref
            ) as locked_repository:
                current = self.source_store.inspect_object(candidate.payload_ref)
                if current is None:
                    continue
                checked += 1
                if locked_repository.has_payload_reference(candidate.payload_ref):
                    referenced += 1
                else:
                    objects.append(current)
                    self._check_candidate_limit(objects, staging_files)
        for candidate in self.source_store.iter_staging_candidates():
            staging_files.append(candidate)
            self._check_candidate_limit(objects, staging_files)
        manifest = CleanupManifest(
            plan_id=str(uuid.uuid4()),
            store_id=self.store_id,
            objects=tuple(objects),
            staging_files=tuple(staging_files),
        )
        return CleanupPlanResult(
            manifest=manifest,
            candidates_checked=checked,
            referenced_kept=referenced,
        )

    def apply_manifest(self, manifest: CleanupManifest) -> CleanupApplyResult:
        """Delete only listed file identities that still pass live safety checks."""
        if manifest.store_id != self.store_id:
            raise ValueError("cleanup manifest belongs to a different source store")
        deleted = 0
        referenced = 0
        changed_or_missing = 0
        for candidate in manifest.objects:
            with payload_lifecycle_lock(
                self.source_store, self.repository, candidate.payload_ref
            ) as locked_repository:
                current = self.source_store.inspect_object(candidate.payload_ref)
                if current != candidate:
                    changed_or_missing += 1
                    continue
                if locked_repository.has_payload_reference(candidate.payload_ref):
                    referenced += 1
                    continue
                if self.source_store.delete_object(candidate.payload_ref, expected=candidate):
                    deleted += 1
                else:
                    changed_or_missing += 1

        staging_deleted = 0
        staging_skipped = 0
        for candidate in manifest.staging_files:
            if self.source_store.delete_staging_candidate(candidate):
                staging_deleted += 1
            else:
                staging_skipped += 1
        return CleanupApplyResult(
            plan_id=manifest.plan_id,
            object_candidates=len(manifest.objects),
            objects_deleted=deleted,
            referenced_objects_kept=referenced,
            changed_or_missing_objects_skipped=changed_or_missing,
            staging_candidates=len(manifest.staging_files),
            staging_files_deleted=staging_deleted,
            changed_or_missing_staging_skipped=staging_skipped,
        )

    @staticmethod
    def _check_candidate_limit(
        objects: list[SourceObjectCandidate], staging_files: list[StagingFileCandidate]
    ) -> None:
        if len(objects) + len(staging_files) > MAX_CLEANUP_CANDIDATES:
            raise ValueError(
                f"cleanup plan exceeds the {MAX_CLEANUP_CANDIDATES:,}-candidate limit; "
                "use a future bounded cleanup workflow"
            )
