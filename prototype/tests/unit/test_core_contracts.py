from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel, ValidationError

from memory_service.core import contracts
from memory_service.core.contracts import (
    AuthorizationOutcome,
    CallerContext,
    EffectiveAccess,
    EntityKey,
    EvidenceRef,
    GraphDirectoryEntry,
    LifecycleState,
    MemoryRecord,
    Operation,
    OperationState,
    OperationStatus,
    PrincipalContext,
    ProcessingRun,
    ProcessingState,
    Provenance,
    SourceItem,
    TimePrecision,
    ValidationResult,
    ValidationState,
    ValidTime,
    directory_entries_for_access,
    record_scope_matches_sources,
)

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def principal() -> PrincipalContext:
    return PrincipalContext(
        principal_id="user:issuer-a:42",
        client_id="assistant-app",
        issuer="https://identity.example.test",
    )


def allow_access(
    operation: Operation = Operation.DIRECTORY_SEARCH,
    scopes: frozenset[str] = frozenset({"scope:private"}),
) -> EffectiveAccess:
    return EffectiveAccess(
        outcome=AuthorizationOutcome.ALLOW,
        principal=principal(),
        operation=operation,
        allowed_scope_ids=scopes,
        policy_version="policy:v1",
        grant_epoch="grant:v7",
        evaluated_at=NOW,
        reason_code="explicit_grant",
    )


def test_source_requires_exactly_one_payload_form() -> None:
    common = {
        "source_id": "source:1",
        "scope_id": "scope:private",
        "declared_media_type": "application/octet-stream",
        "recorded_at": NOW,
        "provenance": Provenance(kind="upload"),
    }

    inline = SourceItem(**common, payload={"unknown": [1, True, None]})
    referenced = SourceItem(**common, payload_ref="blob://opaque/object-1")
    explicit_null = SourceItem(**common, payload=None)

    assert inline.payload == {"unknown": [1, True, None]}
    assert referenced.payload_ref == "blob://opaque/object-1"
    assert explicit_null.payload is None
    with pytest.raises(ValidationError, match="exactly one"):
        SourceItem(**common)
    with pytest.raises(ValidationError, match="exactly one"):
        SourceItem(**common, payload="text", payload_ref="blob://object")


def test_source_requires_timezone_and_preserves_extensions() -> None:
    source = SourceItem(
        source_id="source:2",
        scope_id="scope:private",
        payload="hello",
        recorded_at=NOW,
        provenance=Provenance(kind="conversation_turn", details={"channel": "chat"}),
        source_metadata={"vendor_field": {"nested": "preserved"}},
    )
    assert source.source_metadata["vendor_field"] == {"nested": "preserved"}

    with pytest.raises(ValidationError, match="timezone"):
        SourceItem(
            source_id="source:3",
            scope_id="scope:private",
            payload="hello",
            recorded_at=datetime(2026, 12, 2),
            provenance=Provenance(kind="conversation_turn"),
        )

    with pytest.raises(ValidationError):
        SourceItem(
            source_id="source:non-json-number",
            scope_id="scope:private",
            payload={"number": float("nan")},
            recorded_at=NOW,
            provenance=Provenance(kind="conversation_turn"),
        )


def test_immutable_source_and_unknown_top_level_fields_are_rejected() -> None:
    source = SourceItem(
        source_id="source:4",
        scope_id="scope:private",
        payload={"nested": [{"value": "original"}]},
        recorded_at=NOW,
        provenance=Provenance(kind="conversation_turn", details={"channel": "chat"}),
        source_metadata={"filename": "original.txt"},
    )
    with pytest.raises(ValidationError):
        source.scope_id = "scope:other"
    with pytest.raises(TypeError, match="immutable"):
        source.payload["nested"][0]["value"] = "changed"
    with pytest.raises(TypeError, match="immutable"):
        source.payload["nested"].append({"value": "changed"})
    with pytest.raises(TypeError, match="immutable"):
        source.provenance.details["channel"] = "changed"
    with pytest.raises(TypeError, match="immutable"):
        source.source_metadata["filename"] = "changed.txt"

    restored = SourceItem.model_validate_json(source.model_dump_json())
    assert restored == source
    assert restored.payload["nested"][0]["value"] == "original"

    with pytest.raises(ValidationError, match="extra"):
        SourceItem(
            source_id="source:5",
            scope_id="scope:private",
            payload="original",
            recorded_at=NOW,
            provenance=Provenance(kind="conversation_turn"),
            unexpected_authority="admin",
        )


def test_processing_attempt_requires_valid_time_order() -> None:
    run = ProcessingRun(
        run_id="run:1",
        source_id="source:1",
        tool_name="parser",
        tool_version="1.2",
        configuration_version="cfg:4",
        started_at=NOW,
        status=ProcessingState.COMPLETE,
        finished_at=NOW + timedelta(seconds=1),
    )
    assert run.status == ProcessingState.COMPLETE

    with pytest.raises(ValidationError, match="cannot precede"):
        ProcessingRun(
            run_id="run:2",
            source_id="source:1",
            tool_name="parser",
            tool_version="1.2",
            configuration_version="cfg:4",
            started_at=NOW,
            finished_at=NOW - timedelta(seconds=1),
            status=ProcessingState.FAILED,
        )


def test_memory_record_requires_source_evidence_and_explicit_time() -> None:
    record = MemoryRecord(
        memory_id="memory:1",
        record_type="Fact",
        schema_version="1.0",
        payload={"opaque_until_m3": {"meaning": "not interpreted here"}},
        source_refs=(EvidenceRef(source_id="source:1"),),
        interpretation_kind="direct",
        recorded_at=NOW,
        valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
        validation_state=ValidationState.CANDIDATE,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id="scope:private",
    )
    assert record.payload["opaque_until_m3"] == {"meaning": "not interpreted here"}

    with pytest.raises(ValidationError):
        MemoryRecord(
            memory_id="memory:2",
            record_type="GenericRecord",
            schema_version="1.0",
            payload="raw fallback",
            source_refs=(),
            interpretation_kind="direct",
            recorded_at=NOW,
            valid_time=ValidTime(precision=TimePrecision.UNKNOWN),
            validation_state=ValidationState.CANDIDATE,
            lifecycle_state=LifecycleState.ACTIVE,
            scope_id="scope:private",
        )


def test_valid_time_rejects_guessed_or_reversed_boundaries() -> None:
    with pytest.raises(ValidationError, match="unknown valid time"):
        ValidTime(start=NOW, precision=TimePrecision.UNKNOWN)
    with pytest.raises(ValidationError, match="cannot precede"):
        ValidTime(start=NOW, end=NOW - timedelta(days=1), precision=TimePrecision.EXACT)


def test_allow_requires_server_computed_scope_and_is_operation_specific() -> None:
    access = allow_access()
    assert access.permits(Operation.DIRECTORY_SEARCH, "scope:private")
    assert not access.permits(Operation.RECORD_READ, "scope:private")
    assert not access.permits(Operation.DIRECTORY_SEARCH, "scope:other")
    caller = CallerContext(request_id="request:1", principal=principal(), access=access)
    assert caller.access.permits(Operation.DIRECTORY_SEARCH, "scope:private")

    with pytest.raises(ValidationError, match="must match"):
        CallerContext(
            request_id="request:2",
            principal=PrincipalContext(
                principal_id="user:other",
                client_id="assistant-app",
                issuer="https://identity.example.test",
            ),
            access=access,
        )

    with pytest.raises(ValidationError, match="verified principal"):
        EffectiveAccess(
            outcome=AuthorizationOutcome.ALLOW,
            principal=None,
            operation=Operation.DIRECTORY_SEARCH,
            allowed_scope_ids=frozenset({"scope:private"}),
            policy_version="policy:v1",
            grant_epoch="grant:v1",
            evaluated_at=NOW,
            reason_code="allow",
        )


def test_deny_and_indeterminate_cannot_carry_accessible_scopes() -> None:
    for outcome in (AuthorizationOutcome.DENY, AuthorizationOutcome.INDETERMINATE):
        access = EffectiveAccess(
            outcome=outcome,
            principal=None,
            operation=Operation.RECORD_READ,
            evaluated_at=NOW,
            reason_code="no_verified_access",
        )
        assert not access.permits(Operation.RECORD_READ, "scope:private")

        with pytest.raises(ValidationError, match="cannot carry usable scopes"):
            EffectiveAccess(
                outcome=outcome,
                principal=None,
                operation=Operation.RECORD_READ,
                allowed_scope_ids=frozenset({"scope:private"}),
                evaluated_at=NOW,
                reason_code="invalid_allow",
            )


def test_directory_filter_is_scope_and_operation_gated() -> None:
    entries = (
        GraphDirectoryEntry(
            graph_id="graph:private",
            scope_id="scope:private",
            topic_label="Research",
            key_entities=(EntityKey(canonical_name="Project Atlas"),),
            relation_labels=("USES",),
            time_coverage=ValidTime(precision=TimePrecision.UNKNOWN),
            lifecycle_state=LifecycleState.ACTIVE,
            generation=1,
            updated_at=NOW,
        ),
        GraphDirectoryEntry(
            graph_id="graph:other",
            scope_id="scope:other",
            topic_label="Other",
            time_coverage=ValidTime(precision=TimePrecision.UNKNOWN),
            lifecycle_state=LifecycleState.ACTIVE,
            generation=2,
            updated_at=NOW,
        ),
    )
    assert directory_entries_for_access(entries, allow_access()) == (entries[0],)

    wrong_operation = allow_access(operation=Operation.RECORD_READ)
    assert directory_entries_for_access(entries, wrong_operation) == ()

    denied = EffectiveAccess(
        outcome=AuthorizationOutcome.DENY,
        principal=None,
        operation=Operation.DIRECTORY_SEARCH,
        evaluated_at=NOW,
        reason_code="denied",
    )
    assert directory_entries_for_access(entries, denied) == ()


def test_record_scope_cannot_widen_or_union_source_scopes() -> None:
    assert record_scope_matches_sources("scope:a", ("scope:a",))
    assert record_scope_matches_sources("scope:a", ("scope:a", "scope:a"))
    assert not record_scope_matches_sources("scope:b", ("scope:a",))
    assert not record_scope_matches_sources("scope:a", ("scope:a", "scope:b"))
    assert not record_scope_matches_sources("scope:a", ())


def test_delegation_fields_must_be_complete() -> None:
    with pytest.raises(ValidationError, match="supplied together"):
        PrincipalContext(
            principal_id="agent:1",
            client_id="agent-client",
            issuer="https://identity.example.test",
            delegated_by_principal_id="user:1",
        )


def test_operation_status_and_validation_result_round_trip() -> None:
    status = OperationStatus(
        request_id="request:1",
        state=OperationState.PARTIAL,
        created_at=NOW,
        updated_at=NOW + timedelta(seconds=1),
        result_ids=("source:1",),
        reason_code="unsupported_attachment",
    )
    validation = ValidationResult(
        valid=False,
        code="source_reference_missing",
        message="A referenced source does not exist.",
        field_path="source_refs[0].source_id",
    )
    assert OperationStatus.model_validate_json(status.model_dump_json()) == status
    assert ValidationResult.model_validate_json(validation.model_dump_json()) == validation


def test_source_envelope_round_trips_json_without_changing_scalar_types() -> None:
    source = SourceItem(
        source_id="source:round-trip",
        scope_id="scope:private",
        payload={"string": "1", "integer": 1, "decimal": 1.25, "boolean": True},
        recorded_at=NOW,
        provenance=Provenance(kind="structured_record"),
    )
    restored = SourceItem.model_validate_json(source.model_dump_json())

    assert restored == source
    assert restored.payload["string"] == "1"
    assert restored.payload["integer"] == 1
    assert restored.payload["boolean"] is True


def test_every_contract_model_generates_a_json_schema() -> None:
    models = [
        value
        for value in vars(contracts).values()
        if isinstance(value, type)
        and issubclass(value, BaseModel)
        and value.__module__ == contracts.__name__
    ]

    assert models
    for model in models:
        assert model.model_json_schema()["title"] == model.__name__
