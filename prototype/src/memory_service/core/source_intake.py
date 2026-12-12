"""Durable, authorized intake of immutable source material."""

from __future__ import annotations

import hashlib
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO, Protocol

from memory_service.core.contracts import (
    CallerContext,
    ContentDigest,
    IntakeReceipt,
    Operation,
    Provenance,
    SourceItem,
)
from memory_service.core.neo4j_storage import canonical_json, stable_application_id
from memory_service.core.source_store import SourceStore


class IntakeDeniedError(PermissionError):
    """Raised when the trusted caller cannot write or read the requested scope."""


class IdempotencyConflictError(ValueError):
    """Raised when one caller reuses an idempotency key for a different request."""


class IntakeIntegrityError(RuntimeError):
    """Raised when stored request/source records violate their shared contract."""


class IntakeRepository(Protocol):
    """Durable request/source operations supplied by the graph database adapter."""

    def get_receipt(self, intake_id: str) -> IntakeReceipt | None: ...

    def save_receipt_and_source(
        self, receipt: IntakeReceipt, source: SourceItem
    ) -> IntakeReceipt: ...

    def get_source(self, source_id: str, scope_id: str) -> SourceItem | None: ...

    def has_payload_reference(self, payload_ref: str) -> bool: ...

    def payload_lifecycle_lock(self, payload_ref: str): ...


@dataclass(frozen=True)
class SourceRead:
    """Verified source metadata plus a stream for the preserved original bytes."""

    item: SourceItem
    stream: BinaryIO


class SourceIntakeService:
    """Preserve and register source bytes before parser/model work begins."""

    def __init__(self, source_store: SourceStore, repository: IntakeRepository) -> None:
        self.source_store = source_store
        self.repository = repository

    def accept(
        self,
        *,
        caller: CallerContext,
        scope_id: str,
        idempotency_key: str,
        stream: BinaryIO,
        declared_media_type: str,
        provenance: Provenance,
        source_metadata: dict[str, object] | None = None,
    ) -> IntakeReceipt:
        """Save a source and receipt; no parser, model, or graph-memory write is run."""
        _require_access(caller, Operation.MEMORY_WRITE, scope_id)
        _validate_idempotency_key(idempotency_key)
        _validate_media_type(declared_media_type)
        metadata = source_metadata or {}

        staged = self.source_store.stage(scope_id, stream)
        try:
            fingerprint = _request_fingerprint(
                scope_id=scope_id,
                digest=staged.digest,
                declared_media_type=declared_media_type,
                provenance=provenance,
                source_metadata=metadata,
            )
            principal = caller.principal
            if principal is None:
                raise IntakeDeniedError("trusted principal is required for source intake")
            intake_id = stable_application_id(
                "intake",
                principal.issuer,
                principal.principal_id,
                principal.client_id,
                Operation.MEMORY_WRITE.value,
                idempotency_key,
            )
            payload_ref = self.source_store.payload_ref(scope_id, staged.digest)
            existing = self.repository.get_receipt(intake_id)
            if existing is not None:
                with payload_lifecycle_lock(
                    self.source_store, self.repository, payload_ref
                ) as locked_repository:
                    if existing.scope_id != scope_id or existing.request_fingerprint != fingerprint:
                        raise IdempotencyConflictError(
                            "idempotency key was already used for a different source request"
                        )
                    self._verify_existing_source(existing, repository=locked_repository)
                    return existing
            with payload_lifecycle_lock(
                self.source_store, self.repository, payload_ref
            ) as locked_repository:
                existing = locked_repository.get_receipt(intake_id)
                if existing is not None:
                    if existing.scope_id != scope_id or existing.request_fingerprint != fingerprint:
                        raise IdempotencyConflictError(
                            "idempotency key was already used for a different source request"
                        )
                    self._verify_existing_source(existing, repository=locked_repository)
                    return existing

                stored = self.source_store.publish(staged)
                staged = None
                now = datetime.now(UTC)
                source_id = stable_application_id("source", intake_id)
                processing_run_id = stable_application_id("processing-run", intake_id)
                source = SourceItem(
                    source_id=source_id,
                    scope_id=scope_id,
                    payload_ref=stored.payload_ref,
                    declared_media_type=declared_media_type,
                    recorded_at=now,
                    provenance=provenance,
                    content_digest=ContentDigest(algorithm="sha256", value=stored.digest),
                    source_metadata=metadata,
                )
                receipt = IntakeReceipt(
                    intake_id=intake_id,
                    source_id=source_id,
                    processing_run_id=processing_run_id,
                    scope_id=scope_id,
                    request_fingerprint=fingerprint,
                    received_at=now,
                    status_updated_at=now,
                )
                result = locked_repository.save_receipt_and_source(receipt, source)
                if (
                    result.request_fingerprint != fingerprint
                    or result.scope_id != scope_id
                    or result.intake_id != intake_id
                    or result.processing_run_id != processing_run_id
                ):
                    raise IdempotencyConflictError(
                        "idempotency key was concurrently used for a different source request"
                    )
                if result.source_id != source.source_id:
                    raise IntakeIntegrityError("intake receipt points to a different source")
                return result
        finally:
            if staged is not None:
                self.source_store.discard(staged)

    def read_receipt(
        self,
        *,
        caller: CallerContext,
        intake_id: str,
        scope_id: str,
    ) -> IntakeReceipt:
        """Read a stored receipt under the same scope permission as its source."""
        _require_access(caller, Operation.RECORD_READ, scope_id)
        receipt = self.repository.get_receipt(intake_id)
        if receipt is None or receipt.scope_id != scope_id:
            raise LookupError("intake receipt not found in the authorized scope")
        if receipt.intake_id != intake_id:
            raise IntakeIntegrityError("stored intake receipt has a different identity")
        return receipt

    def read_source(self, *, caller: CallerContext, source_id: str, scope_id: str) -> SourceRead:
        """Read original bytes only after validating access and the recorded digest."""
        _require_access(caller, Operation.RECORD_READ, scope_id)
        source = self.repository.get_source(source_id, scope_id)
        if source is None:
            raise LookupError("source not found in the authorized scope")
        if source.content_digest is None or source.payload_ref is None:
            raise IntakeIntegrityError("intake source is missing its external digest/reference")
        return SourceRead(
            item=source,
            stream=self.source_store.open(scope_id, source.content_digest.value),
        )

    def read_receipted_source(self, *, caller: CallerContext, receipt: IntakeReceipt) -> SourceRead:
        """Read the original and bind its immutable metadata to the stored intake receipt."""
        current = self.read_receipt(
            caller=caller, intake_id=receipt.intake_id, scope_id=receipt.scope_id
        )
        if current != receipt:
            raise IntakeIntegrityError("intake receipt changed during source readback")
        source = self.read_source(
            caller=caller, source_id=receipt.source_id, scope_id=receipt.scope_id
        )
        try:
            _check_receipt_source(receipt, source.item)
        except IntakeIntegrityError:
            source.stream.close()
            raise
        return source

    def _verify_existing_source(self, receipt: IntakeReceipt, *, repository=None) -> None:
        source_repository = repository or self.repository
        source = source_repository.get_source(receipt.source_id, receipt.scope_id)
        self.source_store.verify(receipt.scope_id, _check_receipt_source(receipt, source))


def _check_receipt_source(receipt: IntakeReceipt, source: SourceItem | None) -> str:
    if (
        source is None
        or source.source_id != receipt.source_id
        or source.scope_id != receipt.scope_id
        or source.content_digest is None
        or source.content_digest.algorithm != "sha256"
        or source.payload_ref is None
    ):
        raise IntakeIntegrityError("durable intake receipt has no matching source")
    digest = source.content_digest.value
    source_fingerprint = _request_fingerprint(
        scope_id=source.scope_id,
        digest=digest,
        declared_media_type=source.declared_media_type,
        provenance=source.provenance,
        source_metadata=source.source_metadata,
    )
    if source_fingerprint != receipt.request_fingerprint:
        raise IntakeIntegrityError("stored source metadata does not match its intake receipt")
    return digest


def _require_access(caller: CallerContext, operation: Operation, scope_id: str) -> None:
    if not scope_id or not caller.access.permits(operation, scope_id):
        raise IntakeDeniedError("caller is not authorized for this operation and scope")


@contextmanager
def payload_lifecycle_lock(
    source_store: SourceStore, repository: IntakeRepository, payload_ref: str
):
    """Serialize publication, registration, and cleanup across every worker."""
    database_lock = getattr(repository, "payload_lifecycle_lock", None)
    if database_lock is not None:
        with database_lock(payload_ref) as locked_repository:
            yield locked_repository
    else:
        with source_store.object_lock(payload_ref):
            yield repository


def _validate_idempotency_key(value: str) -> None:
    if (
        not value
        or len(value) > 255
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        raise ValueError("idempotency key must be 1-255 printable characters")


def _validate_media_type(value: str) -> None:
    if (
        not value
        or len(value) > 255
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        raise ValueError("declared media type must be 1-255 printable characters")


def _request_fingerprint(
    *,
    scope_id: str,
    digest: str,
    declared_media_type: str,
    provenance: Provenance,
    source_metadata: dict[str, object],
) -> str:
    fingerprint_input = {
        "scope_id": scope_id,
        "content_digest": digest,
        "declared_media_type": declared_media_type,
        "provenance": provenance.model_dump(mode="json"),
        "source_metadata": source_metadata,
    }
    return hashlib.sha256(canonical_json(fingerprint_input).encode("utf-8")).hexdigest()
