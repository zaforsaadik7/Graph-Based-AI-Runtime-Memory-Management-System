"""Requires the approved local Neo4j instance and applied M4 migrations."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
from neo4j import GraphDatabase

from memory_service.core.contracts import (
    EvidenceRef,
    GraphDirectoryEntry,
    LifecycleState,
    MemoryRecord,
    ProcessingRun,
    ProcessingState,
    Provenance,
    SourceItem,
    ValidationState,
    ValidTime,
)
from memory_service.core.neo4j_storage import (
    NodeLabel,
    RegistryChangeRecord,
    RegistryKind,
    directory_entry_from_properties,
    directory_entry_properties,
    memory_record_from_properties,
    memory_record_properties,
    processing_run_from_properties,
    processing_run_properties,
    registry_change_properties,
    registry_snapshot_properties,
    source_item_from_properties,
    source_item_properties,
)
from memory_service.core.relation_registry import DEFAULT_RELATION_REGISTRY

pytestmark = pytest.mark.skipif(
    not os.environ.get("NEO4J_PASSWORD"),
    reason="M4 database integration needs the local Neo4j environment",
)


def test_m4_constraints_indexes_and_record_round_trip_are_consistent():
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    now = datetime.now(UTC)
    graph_id = f"m4-{uuid.uuid4().hex}"
    scope_id = f"scope-{uuid.uuid4().hex}"
    source_id = f"source-{uuid.uuid4().hex}"
    memory_id = f"memory-{uuid.uuid4().hex}"
    run_id = f"run-{uuid.uuid4().hex}"
    entity_id = f"entity-{uuid.uuid4().hex}"

    entry = GraphDirectoryEntry(
        graph_id=graph_id,
        scope_id=scope_id,
        topic_label="M4 round-trip fixture",
        summary="Transaction-local test record",
        time_coverage=ValidTime(precision="unknown"),
        lifecycle_state=LifecycleState.ACTIVE,
        generation=1,
        updated_at=now,
    )
    source = SourceItem(
        source_id=source_id,
        scope_id=scope_id,
        payload={"text": "The original statement remains the evidence."},
        declared_media_type="text/plain",
        recorded_at=now,
        provenance=Provenance(kind="m4-test"),
    )
    run = ProcessingRun(
        run_id=run_id,
        source_id=source_id,
        tool_name="fixture-parser",
        tool_version="1",
        configuration_version="m4-test",
        started_at=now,
        finished_at=now,
        status=ProcessingState.COMPLETE,
        output_ids=(memory_id,),
    )
    record = MemoryRecord(
        memory_id=memory_id,
        record_type="generic",
        schema_version="1.0.0",
        payload={
            "reason": "unsupported_type",
            "candidate_type": "m4_fixture",
            "interpreted_content": {"source_only": True},
            "processing_notes": ["transaction-local"],
        },
        source_refs=(EvidenceRef(source_id=source_id),),
        interpretation_kind="direct",
        recorded_at=now,
        valid_time=ValidTime(precision="unknown"),
        validation_state=ValidationState.CANDIDATE,
        lifecycle_state=LifecycleState.ACTIVE,
        scope_id=scope_id,
    )
    graph_properties = {
        "graph_id": graph_id,
        "scope_id": scope_id,
        "topic_key": "m4-round-trip",
        "lifecycle_state": "ACTIVE",
        "directory_generation": 1,
    }
    entity_properties = {
        "entity_id": entity_id,
        "scope_id": scope_id,
        "graph_id": graph_id,
        "canonical_name": "M4 fixture entity",
        "aliases": ["fixture"],
        "resolution_state": "unresolved",
    }
    snapshot_properties = registry_snapshot_properties(
        DEFAULT_RELATION_REGISTRY, kind=RegistryKind.RELATION
    )
    change_properties = registry_change_properties(
        RegistryChangeRecord(
            change_id=f"change-{uuid.uuid4().hex}",
            registry_kind=RegistryKind.RELATION,
            action="propose",
            prior_version="1.0.0",
            new_version="1.1.0",
            proposer_id="m4-test-proposer",
            approver_id="m4-test-reviewer",
            evidence_refs=(source_id,),
            validator_versions={"schema": "1.0.0"},
            occurred_at=now,
        )
    )

    with GraphDatabase.driver(
        uri,
        auth=(username, os.environ["NEO4J_PASSWORD"]),
        telemetry_disabled=True,
    ) as driver:
        driver.verify_connectivity()
        constraints = {
            row["name"]
            for row in driver.execute_query("SHOW CONSTRAINTS YIELD name RETURN name").records
        }
        indexes = {
            row["name"]
            for row in driver.execute_query("SHOW INDEXES YIELD name RETURN name").records
        }
        assert "memory_record_id_unique" in constraints
        assert "source_id_unique" in constraints
        assert "directory_graph_id_unique" in constraints
        assert "memory_scope_graph_state_time" in indexes
        assert "directory_scope_lifecycle" in indexes

        with driver.session() as session:
            tx = session.begin_transaction()
            try:
                tx.run("CREATE (n:MemoryGraph) SET n = $properties", properties=graph_properties)
                tx.run(
                    "CREATE (n:GraphDirectoryEntry) SET n = $properties",
                    properties=directory_entry_properties(entry),
                )
                tx.run(
                    "CREATE (n:SourceItem) SET n = $properties",
                    properties=source_item_properties(source),
                )
                tx.run(
                    "CREATE (n:ProcessingRun) SET n = $properties",
                    properties=processing_run_properties(run),
                )
                tx.run(
                    "CREATE (n:MemoryRecord) SET n = $properties",
                    properties=memory_record_properties(record, graph_id=graph_id),
                )
                tx.run("CREATE (n:Entity) SET n = $properties", properties=entity_properties)
                tx.run(
                    "CREATE (n:RegistrySnapshot) SET n = $properties",
                    properties=snapshot_properties,
                )
                tx.run(
                    "CREATE (n:RegistryChange) SET n = $properties",
                    properties=change_properties,
                )
                tx.run(
                    "MATCH (g:MemoryGraph {graph_id: $graph_id}), "
                    "(d:GraphDirectoryEntry {graph_id: $graph_id}) "
                    "CREATE (g)-[:HAS_DIRECTORY_ENTRY]->(d)",
                    graph_id=graph_id,
                )
                tx.run(
                    "MATCH (r:MemoryRecord {memory_id: $memory_id}), "
                    "(s:SourceItem {source_id: $source_id}) "
                    "CREATE (r)-[:SUPPORTED_BY]->(s)",
                    memory_id=memory_id,
                    source_id=source_id,
                )

                stored_record = tx.run(
                    "MATCH (n:MemoryRecord {memory_id: $memory_id}) RETURN properties(n) AS p",
                    memory_id=memory_id,
                ).single()
                stored_directory = tx.run(
                    "MATCH (n:GraphDirectoryEntry {graph_id: $graph_id}) RETURN properties(n) AS p",
                    graph_id=graph_id,
                ).single()
                stored_source = tx.run(
                    "MATCH (n:SourceItem {source_id: $source_id}) RETURN properties(n) AS p",
                    source_id=source_id,
                ).single()
                stored_run = tx.run(
                    "MATCH (n:ProcessingRun {run_id: $run_id}) RETURN properties(n) AS p",
                    run_id=run_id,
                ).single()
                assert stored_record is not None
                assert stored_directory is not None
                assert stored_source is not None
                assert stored_run is not None
                stored_change = tx.run(
                    "MATCH (n:RegistryChange {registry_change_id: $change_id}) "
                    "RETURN properties(n) AS p",
                    change_id=change_properties["registry_change_id"],
                ).single()
                assert stored_change is not None
                assert stored_change["p"] == change_properties
                assert memory_record_from_properties(stored_record["p"]) == record
                assert directory_entry_from_properties(stored_directory["p"]) == entry
                assert source_item_from_properties(stored_source["p"]) == source
                assert processing_run_from_properties(stored_run["p"]) == run

                scope_path = tx.run(
                    "MATCH (g:MemoryGraph {graph_id: $graph_id, scope_id: $scope_id})"
                    "-[:HAS_DIRECTORY_ENTRY]->"
                    "(d:GraphDirectoryEntry {graph_id: $graph_id, scope_id: $scope_id}) "
                    "RETURN count(d) AS count",
                    graph_id=graph_id,
                    scope_id=scope_id,
                ).single()
                assert scope_path is not None and scope_path["count"] == 1
            finally:
                tx.rollback()

        for label, key, value in (
            (NodeLabel.MEMORY_GRAPH.value, "graph_id", graph_id),
            (NodeLabel.GRAPH_DIRECTORY_ENTRY.value, "graph_id", graph_id),
            (NodeLabel.SOURCE_ITEM.value, "source_id", source_id),
            (NodeLabel.PROCESSING_RUN.value, "run_id", run_id),
            (NodeLabel.MEMORY_RECORD.value, "memory_id", memory_id),
            (NodeLabel.ENTITY.value, "entity_id", entity_id),
            (NodeLabel.REGISTRY_SNAPSHOT.value, "registry_snapshot_id", "relation:1.0.0"),
            (
                NodeLabel.REGISTRY_CHANGE.value,
                "registry_change_id",
                change_properties["registry_change_id"],
            ),
        ):
            count = driver.execute_query(
                f"MATCH (n:{label} {{{key}: $value}}) RETURN count(n) AS count",
                value=value,
            ).records[0]["count"]
            assert count == 0
