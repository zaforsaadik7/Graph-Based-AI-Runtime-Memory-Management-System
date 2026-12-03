"""Neo4j persistence for M5 intake receipts and immutable source metadata."""

from __future__ import annotations

from contextlib import contextmanager

from neo4j import Driver
from neo4j.exceptions import Neo4jError

from memory_service.core.contracts import IntakeReceipt, SourceItem
from memory_service.core.neo4j_storage import (
    intake_receipt_from_properties,
    intake_receipt_properties,
    source_item_from_properties,
    source_item_properties,
)
from memory_service.core.source_intake import IdempotencyConflictError, IntakeIntegrityError


class Neo4jIntakeRepository:
    """Store each source and its request receipt in one Neo4j transaction."""

    def __init__(self, driver: Driver, *, database: str) -> None:
        if not database.strip():
            raise ValueError("database cannot be empty")
        self.driver = driver
        self.database = database

    def get_receipt(self, intake_id: str) -> IntakeReceipt | None:
        with self.driver.session(database=self.database) as session:
            record = session.run(
                "MATCH (n:IntakeReceipt {intake_id: $intake_id}) "
                "RETURN properties(n) AS properties",
                intake_id=intake_id,
            ).single()
        return None if record is None else intake_receipt_from_properties(record["properties"])

    def save_receipt_and_source(self, receipt: IntakeReceipt, source: SourceItem) -> IntakeReceipt:
        if receipt.source_id != source.source_id or receipt.scope_id != source.scope_id:
            raise IntakeIntegrityError("receipt and source must have the same source ID and scope")
        source_properties = source_item_properties(source)
        receipt_properties = intake_receipt_properties(receipt)
        try:
            with self.driver.session(database=self.database) as session:
                return session.execute_write(
                    self._create_receipt_and_source,
                    receipt_properties,
                    source_properties,
                )
        except Neo4jError as error:
            if not _is_uniqueness_conflict(error):
                raise
            existing = self.get_receipt(receipt.intake_id)
            if existing is None:
                raise
            saved_source = self.get_source(existing.source_id, existing.scope_id)
            return self._validate_replay(existing, receipt, source, saved_source)

    @staticmethod
    def _create_receipt_and_source(tx, receipt_properties, source_properties):
        intake_id = receipt_properties["intake_id"]
        existing = tx.run(
            "MATCH (n:IntakeReceipt {intake_id: $intake_id}) RETURN properties(n) AS properties",
            intake_id=intake_id,
        ).single()
        if existing is not None:
            receipt = intake_receipt_from_properties(existing["properties"])
            if (
                receipt.scope_id != receipt_properties["scope_id"]
                or receipt.request_fingerprint != receipt_properties["request_fingerprint"]
            ):
                raise IdempotencyConflictError(
                    "idempotency key was already used for a different source request"
                )
            source_result = tx.run(
                "MATCH (n:SourceItem {source_id: $source_id, scope_id: $scope_id}) "
                "RETURN properties(n) AS properties",
                source_id=receipt.source_id,
                scope_id=receipt.scope_id,
            ).single()
            if source_result is None:
                raise IntakeIntegrityError("durable intake receipt has no source node")
            saved_source = source_item_from_properties(source_result["properties"])
            proposed_source = source_item_from_properties(source_properties)
            if not _same_source_content(saved_source, proposed_source):
                raise IntakeIntegrityError("receipt source does not match its stored metadata")
            return receipt

        tx.run(
            "CREATE (s:SourceItem) SET s = $properties",
            properties=source_properties,
        ).consume()
        result = tx.run(
            "CREATE (n:IntakeReceipt) SET n = $properties RETURN properties(n) AS properties",
            properties=receipt_properties,
        ).single()
        if result is None:
            raise IntakeIntegrityError("Neo4j did not return the newly stored intake receipt")
        return intake_receipt_from_properties(result["properties"])

    def get_source(self, source_id: str, scope_id: str) -> SourceItem | None:
        with self.driver.session(database=self.database) as session:
            record = session.run(
                "MATCH (n:SourceItem {source_id: $source_id, scope_id: $scope_id}) "
                "RETURN properties(n) AS properties",
                source_id=source_id,
                scope_id=scope_id,
            ).single()
        return None if record is None else source_item_from_properties(record["properties"])

    def has_payload_reference(self, payload_ref: str) -> bool:
        """Return whether any source record still points at this immutable object."""
        with self.driver.session(database=self.database) as session:
            record = session.run(
                "MATCH (n:SourceItem {payload_ref: $payload_ref}) "
                "RETURN n.source_id AS source_id LIMIT 1",
                payload_ref=payload_ref,
            ).single()
        return record is not None

    @contextmanager
    def payload_lifecycle_lock(self, payload_ref: str):
        """Hold a shared per-object Neo4j write lock across storage and graph work.

        This is an explicit transaction, not a retryable managed callback. It keeps
        intake publication/registration and cleanup's reference-check/delete window
        mutually exclusive across processes that share this database.
        """
        with self.driver.session(database=self.database) as session:
            transaction = session.begin_transaction()
            locked_repository = _LockedIntakeRepository(self, transaction)
            try:
                transaction.run(
                    "MERGE (guard:PayloadLifecycleGuard {payload_ref: $payload_ref}) "
                    "ON CREATE SET guard.lock_version = 0 "
                    "SET guard.lock_version = guard.lock_version + 1 "
                    "RETURN guard.payload_ref AS payload_ref",
                    payload_ref=payload_ref,
                ).consume()
                yield locked_repository
                transaction.commit()
            except Neo4jError as error:
                transaction.rollback()
                if _is_uniqueness_conflict(error) and locked_repository.attempted is not None:
                    proposed_receipt, proposed_source = locked_repository.attempted
                    existing = self.get_receipt(proposed_receipt.intake_id)
                    if existing is not None:
                        saved_source = self.get_source(existing.source_id, existing.scope_id)
                        _LockedIntakeRepository._validate_replay(
                            existing, proposed_receipt, proposed_source, saved_source
                        )
                        return
                raise
            except BaseException:
                transaction.rollback()
                raise


class _LockedIntakeRepository:
    """Intake repository operations bound to the lock-holding transaction."""

    def __init__(self, owner: Neo4jIntakeRepository, transaction) -> None:
        self.owner = owner
        self.transaction = transaction
        self.attempted: tuple[IntakeReceipt, SourceItem] | None = None

    def get_receipt(self, intake_id: str) -> IntakeReceipt | None:
        record = self.transaction.run(
            "MATCH (n:IntakeReceipt {intake_id: $intake_id}) RETURN properties(n) AS properties",
            intake_id=intake_id,
        ).single()
        return None if record is None else intake_receipt_from_properties(record["properties"])

    def get_source(self, source_id: str, scope_id: str) -> SourceItem | None:
        record = self.transaction.run(
            "MATCH (n:SourceItem {source_id: $source_id, scope_id: $scope_id}) "
            "RETURN properties(n) AS properties",
            source_id=source_id,
            scope_id=scope_id,
        ).single()
        return None if record is None else source_item_from_properties(record["properties"])

    def has_payload_reference(self, payload_ref: str) -> bool:
        record = self.transaction.run(
            "MATCH (n:SourceItem {payload_ref: $payload_ref}) "
            "RETURN n.source_id AS source_id LIMIT 1",
            payload_ref=payload_ref,
        ).single()
        return record is not None

    def save_receipt_and_source(self, receipt: IntakeReceipt, source: SourceItem) -> IntakeReceipt:
        self.attempted = (receipt, source)
        if receipt.source_id != source.source_id or receipt.scope_id != source.scope_id:
            raise IntakeIntegrityError("receipt and source must have the same source ID and scope")
        return self.owner._create_receipt_and_source(
            self.transaction,
            intake_receipt_properties(receipt),
            source_item_properties(source),
        )

    @staticmethod
    def _validate_replay(
        existing: IntakeReceipt,
        proposed_receipt: IntakeReceipt,
        proposed_source: SourceItem,
        saved_source: SourceItem | None,
    ) -> IntakeReceipt:
        if (
            existing.scope_id != proposed_receipt.scope_id
            or existing.request_fingerprint != proposed_receipt.request_fingerprint
            or existing.source_id != proposed_receipt.source_id
            or existing.processing_run_id != proposed_receipt.processing_run_id
        ):
            raise IdempotencyConflictError("idempotency key was reused for a different request")
        if saved_source is None:
            raise IntakeIntegrityError("durable intake receipt has no source node")
        if not _same_source_content(saved_source, proposed_source):
            raise IntakeIntegrityError("receipt source does not match its stored metadata")
        return existing


def _same_source_content(saved: SourceItem, proposed: SourceItem) -> bool:
    return (
        saved.source_id == proposed.source_id
        and saved.scope_id == proposed.scope_id
        and saved.payload_ref == proposed.payload_ref
        and saved.content_digest == proposed.content_digest
        and saved.declared_media_type == proposed.declared_media_type
        and saved.provenance == proposed.provenance
        and saved.source_metadata == proposed.source_metadata
    )


def _is_uniqueness_conflict(error: Neo4jError) -> bool:
    return error.code == "Neo.ClientError.Schema.ConstraintValidationFailed"
