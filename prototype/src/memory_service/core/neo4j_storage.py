"""Neo4j-safe storage mappings for the approved logical graph layout."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from memory_service.core.contracts import (
    ContractModel,
    GraphDirectoryEntry,
    MemoryRecord,
    NonEmpty,
    ProcessingRun,
    SourceItem,
    ValidTime,
)
from memory_service.core.record_schemas import parse_memory_record
from memory_service.core.relation_registry import (
    EventKindRegistrySnapshot,
    RelationRegistrySnapshot,
    ResolutionState,
)


class NodeLabel(StrEnum):
    MEMORY_GRAPH = "MemoryGraph"
    GRAPH_DIRECTORY_ENTRY = "GraphDirectoryEntry"
    SOURCE_ITEM = "SourceItem"
    PROCESSING_RUN = "ProcessingRun"
    MEMORY_RECORD = "MemoryRecord"
    ENTITY = "Entity"
    REGISTRY_SNAPSHOT = "RegistrySnapshot"
    REGISTRY_CHANGE = "RegistryChange"


class StructuralRelationship(StrEnum):
    HAS_DIRECTORY_ENTRY = "HAS_DIRECTORY_ENTRY"
    CONTAINS_SOURCE = "CONTAINS_SOURCE"
    PRODUCED = "PRODUCED"
    SUPPORTED_BY = "SUPPORTED_BY"
    MENTIONS = "MENTIONS"
    HAS_ROLE = "HAS_ROLE"
    UPDATES = "UPDATES"
    EXTENDS = "EXTENDS"


class RegistryKind(StrEnum):
    RELATION = "relation"
    EVENT_KIND = "event_kind"


def new_application_id(kind: str) -> str:
    """Create an external ID; callers persist it before relying on it for retries."""
    prefix = kind.strip().lower().replace(" ", "-")
    if not prefix or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in prefix):
        raise ValueError(
            "ID kind must contain only lowercase letters, digits, hyphens, or underscores"
        )
    return f"{prefix}_{uuid.uuid4().hex}"


def semantic_relationship_type(
    predicate_label: str, registry: RelationRegistrySnapshot
) -> str | None:
    """Return only a reviewed canonical Neo4j type, never a raw model-provided label."""
    result = registry.resolve(predicate_label)
    return result.canonical_name if result.state is ResolutionState.RESOLVED else None


def memory_record_properties(record: MemoryRecord, *, graph_id: str) -> dict[str, Any]:
    """Map one validated record to Neo4j scalar properties and canonical JSON text.

    `schema_id` is the persisted physical name for M2's stable `record_type` field;
    no second, independently editable schema identifier is introduced.
    """
    if not graph_id.strip():
        raise ValueError("graph_id cannot be empty")
    parse_memory_record(record)
    values: dict[str, Any] = {
        "memory_id": record.memory_id,
        "scope_id": record.scope_id,
        "graph_id": graph_id,
        "schema_id": record.record_type,
        "schema_version": record.schema_version,
        "interpretation_kind": record.interpretation_kind.value,
        "recorded_at": _iso(record.recorded_at),
        "valid_time_precision": record.valid_time.precision.value,
        "validation_state": record.validation_state.value,
        "lifecycle_state": record.lifecycle_state.value,
        "source_refs_json": canonical_json(
            [source.model_dump(mode="json") for source in record.source_refs]
        ),
        "payload_json": canonical_json(record.payload),
    }
    _add_time_fields(values, "valid_time", record.valid_time)
    if record.confidence is not None:
        values["confidence"] = record.confidence
    return values


def memory_record_from_properties(properties: dict[str, Any]) -> MemoryRecord:
    """Decode and revalidate stored JSON; unknown schemas fail closed in M3."""
    source_refs = json.loads(_required_string(properties, "source_refs_json"))
    payload = json.loads(_required_string(properties, "payload_json"))
    record = MemoryRecord(
        memory_id=_required_string(properties, "memory_id"),
        record_type=_required_string(properties, "schema_id"),
        schema_version=_required_string(properties, "schema_version"),
        payload=payload,
        source_refs=source_refs,
        interpretation_kind=_required_string(properties, "interpretation_kind"),
        recorded_at=_parse_datetime(_required_string(properties, "recorded_at")),
        valid_time=ValidTime(
            start=_parse_optional_datetime(properties.get("valid_time_start")),
            end=_parse_optional_datetime(properties.get("valid_time_end")),
            precision=_required_string(properties, "valid_time_precision"),
        ),
        validation_state=_required_string(properties, "validation_state"),
        confidence=properties.get("confidence"),
        lifecycle_state=_required_string(properties, "lifecycle_state"),
        scope_id=_required_string(properties, "scope_id"),
    )
    parse_memory_record(record)
    return record


def source_item_properties(source: SourceItem) -> dict[str, Any]:
    """Preserve small inline input or its external reference without storing maps."""
    values: dict[str, Any] = {
        "source_id": source.source_id,
        "scope_id": source.scope_id,
        "declared_media_type": source.declared_media_type,
        "recorded_at": _iso(source.recorded_at),
        "provenance_json": canonical_json(source.provenance.model_dump(mode="json")),
        "source_metadata_json": canonical_json(source.source_metadata),
    }
    if source.payload_ref is not None:
        values["payload_ref"] = source.payload_ref
    else:
        values["payload_json"] = canonical_json(source.payload)
    if source.content_digest is not None:
        values["digest_algorithm"] = source.content_digest.algorithm
        values["digest_value"] = source.content_digest.value
    if source.parent_source_id is not None:
        values["parent_source_id"] = source.parent_source_id
    if source.container_locator is not None:
        values["container_locator_json"] = canonical_json(
            source.container_locator.model_dump(mode="json")
        )
    if source.supersedes_source_id is not None:
        values["supersedes_source_id"] = source.supersedes_source_id
    return values


def source_item_from_properties(properties: dict[str, Any]) -> SourceItem:
    """Restore a source envelope without confusing its payload with an interpretation."""
    digest = None
    if properties.get("digest_algorithm") is not None or properties.get("digest_value") is not None:
        digest = {
            "algorithm": _required_string(properties, "digest_algorithm"),
            "value": _required_string(properties, "digest_value"),
        }
    payload_ref = properties.get("payload_ref")
    kwargs: dict[str, Any] = {
        "source_id": _required_string(properties, "source_id"),
        "scope_id": _required_string(properties, "scope_id"),
        "declared_media_type": _required_string(properties, "declared_media_type"),
        "recorded_at": _parse_datetime(_required_string(properties, "recorded_at")),
        "provenance": json.loads(_required_string(properties, "provenance_json")),
        "content_digest": digest,
        "source_metadata": json.loads(_required_string(properties, "source_metadata_json")),
        "payload_ref": payload_ref,
    }
    if payload_ref is None:
        kwargs["payload"] = json.loads(_required_string(properties, "payload_json"))
    if properties.get("parent_source_id") is not None:
        kwargs["parent_source_id"] = properties["parent_source_id"]
    if properties.get("container_locator_json") is not None:
        kwargs["container_locator"] = json.loads(properties["container_locator_json"])
    if properties.get("supersedes_source_id") is not None:
        kwargs["supersedes_source_id"] = properties["supersedes_source_id"]
    return SourceItem(**kwargs)


def processing_run_properties(run: ProcessingRun) -> dict[str, Any]:
    values: dict[str, Any] = {
        "run_id": run.run_id,
        "source_id": run.source_id,
        "tool_name": run.tool_name,
        "tool_version": run.tool_version,
        "configuration_version": run.configuration_version,
        "started_at": _iso(run.started_at),
        "status": run.status.value,
        "warnings": list(run.warnings),
        "output_ids": list(run.output_ids),
    }
    if run.finished_at is not None:
        values["finished_at"] = _iso(run.finished_at)
    return values


def processing_run_from_properties(properties: dict[str, Any]) -> ProcessingRun:
    kwargs: dict[str, Any] = {
        "run_id": _required_string(properties, "run_id"),
        "source_id": _required_string(properties, "source_id"),
        "tool_name": _required_string(properties, "tool_name"),
        "tool_version": _required_string(properties, "tool_version"),
        "configuration_version": _required_string(properties, "configuration_version"),
        "started_at": _parse_datetime(_required_string(properties, "started_at")),
        "status": _required_string(properties, "status"),
        "warnings": properties.get("warnings", []),
        "output_ids": properties.get("output_ids", []),
    }
    if properties.get("finished_at") is not None:
        kwargs["finished_at"] = _parse_datetime(properties["finished_at"])
    return ProcessingRun(**kwargs)


def directory_entry_properties(entry: GraphDirectoryEntry) -> dict[str, Any]:
    values: dict[str, Any] = {
        "graph_id": entry.graph_id,
        "scope_id": entry.scope_id,
        "topic_label": entry.topic_label,
        "summary": entry.summary,
        "key_entities_json": canonical_json(
            [entity.model_dump(mode="json") for entity in entry.key_entities]
        ),
        "relation_labels": list(entry.relation_labels),
        "topic_labels": list(entry.topic_labels),
        "time_coverage_precision": entry.time_coverage.precision.value,
        "lifecycle_state": entry.lifecycle_state.value,
        "generation": entry.generation,
        "updated_at": _iso(entry.updated_at),
    }
    _add_time_fields(values, "time_coverage", entry.time_coverage)
    return values


def directory_entry_from_properties(properties: dict[str, Any]) -> GraphDirectoryEntry:
    return GraphDirectoryEntry(
        graph_id=_required_string(properties, "graph_id"),
        scope_id=_required_string(properties, "scope_id"),
        topic_label=_required_string(properties, "topic_label"),
        summary=properties.get("summary", ""),
        key_entities=json.loads(_required_string(properties, "key_entities_json")),
        relation_labels=properties.get("relation_labels", []),
        topic_labels=properties.get("topic_labels", []),
        time_coverage=ValidTime(
            start=_parse_optional_datetime(properties.get("time_coverage_start")),
            end=_parse_optional_datetime(properties.get("time_coverage_end")),
            precision=_required_string(properties, "time_coverage_precision"),
        ),
        lifecycle_state=_required_string(properties, "lifecycle_state"),
        generation=properties.get("generation"),
        updated_at=_parse_datetime(_required_string(properties, "updated_at")),
    )


def registry_snapshot_properties(
    registry: RelationRegistrySnapshot | EventKindRegistrySnapshot,
    *,
    kind: RegistryKind,
) -> dict[str, Any]:
    version = registry.registry_version
    return {
        "registry_snapshot_id": f"{kind.value}:{version}",
        "registry_kind": kind.value,
        "registry_version": version,
        "snapshot_json": canonical_json(registry.model_dump(mode="json")),
    }


class RegistryChangeRecord(ContractModel):
    """Append-only registry governance event shape persisted by the M15 service."""

    change_id: NonEmpty
    registry_kind: RegistryKind
    action: NonEmpty
    prior_version: NonEmpty | None = None
    new_version: NonEmpty | None = None
    proposer_id: NonEmpty
    approver_id: NonEmpty | None = None
    evidence_refs: tuple[NonEmpty, ...]
    validator_versions: dict[str, str]
    occurred_at: datetime


def registry_change_properties(change: RegistryChangeRecord) -> dict[str, Any]:
    if change.occurred_at.utcoffset() is None:
        raise ValueError("registry change time must include a timezone")
    values: dict[str, Any] = {
        "registry_change_id": change.change_id,
        "registry_kind": change.registry_kind.value,
        "action": change.action,
        "proposer_id": change.proposer_id,
        "evidence_refs": list(change.evidence_refs),
        "validator_versions_json": canonical_json(change.validator_versions),
        "occurred_at": _iso(change.occurred_at),
    }
    for key in ("prior_version", "new_version", "approver_id"):
        value = getattr(change, key)
        if value is not None:
            values[key] = value
    return values


def canonical_json(value: Any) -> str:
    """Serialize nested values into deterministic JSON text accepted by Neo4j."""
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def _add_time_fields(properties: dict[str, Any], prefix: str, value: ValidTime) -> None:
    if value.start is not None:
        properties[f"{prefix}_start"] = _iso(value.start)
    if value.end is not None:
        properties[f"{prefix}_end"] = _iso(value.end)


def _iso(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("stored datetimes must include a timezone")
    return value.isoformat()


def _parse_datetime(value: Any) -> datetime:
    if not isinstance(value, str):
        raise ValueError("stored datetime property must be text")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.utcoffset() is None:
        raise ValueError("stored datetime must include a timezone")
    return parsed


def _parse_optional_datetime(value: Any) -> datetime | None:
    return None if value is None else _parse_datetime(value)


def _required_string(properties: dict[str, Any], key: str) -> str:
    value = properties.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"stored property {key!r} must be non-empty text")
    return value
