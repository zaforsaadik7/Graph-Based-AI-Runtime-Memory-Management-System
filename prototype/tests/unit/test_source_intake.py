from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path
from threading import Lock

import pytest

from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    EffectiveAccess,
    IntakeReceipt,
    IntakeState,
    Operation,
    PrincipalContext,
    Provenance,
    SourceItem,
)
from memory_service.core.neo4j_storage import (
    intake_receipt_from_properties,
    intake_receipt_properties,
)
from memory_service.core.source_intake import (
    IdempotencyConflictError,
    IntakeDeniedError,
    IntakeIntegrityError,
    SourceIntakeService,
)
from memory_service.core.source_store import ContentAddressedFileStore

REPOSITORY_ROOT = Path(__file__).parents[3]
NOW = datetime(2026, 12, 3, tzinfo=UTC)


class MemoryIntakeRepository:
    def __init__(self):
        self.receipts: dict[str, IntakeReceipt] = {}
        self.sources: dict[str, SourceItem] = {}
        self.lock = Lock()

    def get_receipt(self, intake_id):
        with self.lock:
            return self.receipts.get(intake_id)

    def save_receipt_and_source(self, receipt, source):
        with self.lock:
            existing = self.receipts.get(receipt.intake_id)
            if existing is not None:
                if (
                    existing.scope_id != receipt.scope_id
                    or existing.request_fingerprint != receipt.request_fingerprint
                ):
                    raise IdempotencyConflictError("different request")
                return existing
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


def caller(*, scopes=frozenset({"scope:a", "scope:b"}), operation=Operation.MEMORY_WRITE):
    principal = PrincipalContext(
        principal_id="user:42",
        client_id="assistant-client",
        issuer="https://identity.example.test",
    )
    access = EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=principal,
        operation=operation,
        allowed_scope_ids=scopes,
        policy_version="policy:v1",
        grant_epoch="grant:v1",
        evaluated_at=NOW,
        reason_code="test_allow",
    )
    return CallerContext(request_id="request:test", principal=principal, access=access)


def service(tmp_path, repository=None):
    store = ContentAddressedFileStore(
        tmp_path / "source-store",
        repository_root=REPOSITORY_ROOT,
        max_source_bytes=1024,
    )
    return SourceIntakeService(store, repository or MemoryIntakeRepository()), store


def accept(
    service,
    *,
    key="key-1",
    payload=b"hello",
    scope="scope:a",
    metadata=None,
    media_type="text/plain",
    provenance=None,
):
    return service.accept(
        caller=caller(),
        scope_id=scope,
        idempotency_key=key,
        stream=BytesIO(payload),
        declared_media_type=media_type,
        provenance=provenance or Provenance(kind="conversation_turn", conversation_id="chat-1"),
        source_metadata=metadata,
    )


def test_accept_creates_durable_receipt_and_immutable_source_before_processing(tmp_path):
    intake, _ = service(tmp_path)
    receipt = accept(intake)

    assert receipt.status == IntakeState.RECEIVED
    assert receipt.source_id
    assert receipt.processing_run_id
    assert intake.repository.get_receipt(receipt.intake_id) == receipt
    source = intake.repository.get_source(receipt.source_id, "scope:a")
    assert source is not None
    assert source.payload is None
    assert source.payload_ref.startswith("filecas://")
    assert source.content_digest is not None
    assert intake.repository.sources[source.source_id] == source
    assert intake_receipt_from_properties(intake_receipt_properties(receipt)) == receipt

    start = receipt.status_updated_at
    processing = receipt.transition(IntakeState.PROCESSING, at=start + timedelta(seconds=1))
    retryable = processing.transition(IntakeState.RETRYABLE, at=start + timedelta(seconds=2))
    complete = retryable.transition(IntakeState.PROCESSING, at=start + timedelta(seconds=3))
    complete = complete.transition(IntakeState.COMPLETE, at=start + timedelta(seconds=4))
    with pytest.raises(ValueError, match="invalid intake state transition"):
        complete.transition(IntakeState.PROCESSING, at=start + timedelta(seconds=5))
    with pytest.raises(ValueError, match="cannot move backward"):
        receipt.transition(
            IntakeState.PROCESSING,
            at=receipt.status_updated_at - timedelta(seconds=1),
        )


def test_same_key_same_request_replays_receipt_and_changed_request_conflicts(tmp_path):
    intake, store = service(tmp_path)
    first = accept(intake)
    replay = accept(intake)
    assert replay == first

    with pytest.raises(IdempotencyConflictError, match="different source request"):
        accept(intake, payload=b"changed")
    with pytest.raises(IdempotencyConflictError, match="different source request"):
        accept(intake, scope="scope:b")
    with pytest.raises(IdempotencyConflictError, match="different source request"):
        accept(intake, metadata={"channel": "different"})
    with pytest.raises(IdempotencyConflictError, match="different source request"):
        accept(intake, media_type="application/json")
    with pytest.raises(IdempotencyConflictError, match="different source request"):
        accept(
            intake,
            provenance=Provenance(kind="conversation_turn", conversation_id="chat-2"),
        )

    assert len(intake.repository.receipts) == 1
    assert len(intake.repository.sources) == 1
    assert (
        store.verify("scope:a", intake.repository.sources[first.source_id].content_digest.value)
        == 5
    )


def test_replay_detects_source_metadata_changed_after_receipt_creation(tmp_path):
    intake, _ = service(tmp_path)
    receipt = accept(intake)
    source = intake.repository.sources[receipt.source_id]
    intake.repository.sources[receipt.source_id] = source.model_copy(
        update={"source_metadata": {"tampered": True}}
    )

    with pytest.raises(IntakeIntegrityError, match="does not match its intake receipt"):
        accept(intake)


def test_same_bytes_with_a_different_key_remain_distinct_requests(tmp_path):
    intake, _ = service(tmp_path)
    first = accept(intake, key="key-1")
    second = accept(intake, key="key-2")

    assert first.intake_id != second.intake_id
    assert first.source_id != second.source_id
    assert len(intake.repository.receipts) == 2
    assert len(intake.repository.sources) == 2


def test_same_key_from_different_principals_is_a_distinct_request(tmp_path):
    intake, _ = service(tmp_path)
    first = accept(intake, key="shared-client-key")
    other_principal = caller().model_copy(
        update={
            "principal": caller().principal.model_copy(update={"principal_id": "user:99"}),
            "access": caller().access.model_copy(
                update={
                    "principal": caller().principal.model_copy(update={"principal_id": "user:99"})
                }
            ),
        }
    )
    second = intake.accept(
        caller=other_principal,
        scope_id="scope:a",
        idempotency_key="shared-client-key",
        stream=BytesIO(b"hello"),
        declared_media_type="text/plain",
        provenance=Provenance(kind="conversation_turn", conversation_id="chat-1"),
    )

    assert first.intake_id != second.intake_id
    assert first.source_id != second.source_id
    assert len(intake.repository.receipts) == 2


def test_authorization_is_checked_before_reading_the_input(tmp_path):
    intake, _ = service(tmp_path)

    class UnreadableStream:
        def read(self, _size):
            raise AssertionError("unauthorized request read the input")

    with pytest.raises(IntakeDeniedError):
        intake.accept(
            caller=caller(operation=Operation.DIRECTORY_SEARCH),
            scope_id="scope:a",
            idempotency_key="key-1",
            stream=UnreadableStream(),
            declared_media_type="application/octet-stream",
            provenance=Provenance(kind="upload"),
        )
    assert not intake.repository.receipts


def test_source_read_requires_read_permission_and_verifies_original_bytes(tmp_path):
    intake, _ = service(tmp_path)
    receipt = accept(intake, payload=b"\x00text\xff")
    read_access = caller(operation=Operation.RECORD_READ)
    with intake.read_source(
        caller=read_access, source_id=receipt.source_id, scope_id="scope:a"
    ).stream as source:
        assert source.read() == b"\x00text\xff"

    with pytest.raises(IntakeDeniedError):
        intake.read_source(caller=caller(), source_id=receipt.source_id, scope_id="scope:a")
    with pytest.raises(LookupError, match="authorized scope"):
        intake.read_source(
            caller=caller(operation=Operation.RECORD_READ),
            source_id=receipt.source_id,
            scope_id="scope:b",
        )


def test_concurrent_duplicate_requests_return_one_receipt(tmp_path):
    intake, _ = service(tmp_path)

    def submit(_):
        return accept(intake)

    with ThreadPoolExecutor(max_workers=6) as executor:
        receipts = list(executor.map(submit, range(6)))

    assert all(receipt == receipts[0] for receipt in receipts)
    assert len(intake.repository.receipts) == 1
    assert len(intake.repository.sources) == 1
