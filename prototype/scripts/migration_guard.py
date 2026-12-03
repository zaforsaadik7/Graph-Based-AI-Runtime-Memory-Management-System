"""Validate the pinned local migration target before and after Liquibase runs."""

from __future__ import annotations

import os
import sys
import time

from neo4j import GraphDatabase

from memory_service.core.neo4j_target import is_local_bolt_uri

EXPECTED_CONSTRAINTS = {
    "memory_graph_id_unique",
    "directory_graph_id_unique",
    "source_id_unique",
    "processing_run_id_unique",
    "memory_record_id_unique",
    "entity_id_unique",
    "registry_snapshot_id_unique",
    "registry_change_id_unique",
    "typed_value_id_unique",
    "intake_receipt_id_unique",
    "payload_lifecycle_guard_ref_unique",
}
EXPECTED_INDEXES = {
    "memory_graph_scope_lifecycle",
    "directory_scope_lifecycle",
    "source_scope_recorded",
    "memory_scope_graph_state_time",
    "entity_scope_name",
    "processing_source_started",
    "registry_kind_version",
    "registry_change_time",
    "entity_graph_name",
    "intake_scope_status_received",
    "source_payload_ref",
}
EXPECTED_CHANGESETS = [
    "m4-001-identity-constraints",
    "m4-002-routing-and-state-indexes",
    "m4-003-typed-values-and-graph-local-entities",
    "m5-001-durable-intake-receipts",
    "m5-002-source-reference-index",
    "m5-003-payload-lifecycle-guard",
]
APPLICATION_LABELS = [
    "MemoryGraph",
    "GraphDirectoryEntry",
    "SourceItem",
    "ProcessingRun",
    "MemoryRecord",
    "Entity",
    "RegistrySnapshot",
    "RegistryChange",
    "TypedValue",
    "IntakeReceipt",
    "PayloadLifecycleGuard",
]


def validate_history(rows: list[dict[str, str]], *, complete: bool) -> None:
    ids = [row["id"] for row in rows]
    expected = EXPECTED_CHANGESETS if complete else EXPECTED_CHANGESETS[: len(ids)]
    if ids != expected:
        raise ValueError(
            "Liquibase history is not the expected ordered project changeset sequence; "
            "inspect the target database before continuing"
        )
    if any(row.get("execType") != "EXECUTED" for row in rows):
        raise ValueError("Liquibase history contains a changeset that was not fully executed")


def _connection():
    uri = os.environ.get("NEO4J_URI", "")
    if not is_local_bolt_uri(uri):
        raise ValueError("target must be the configured loopback Bolt endpoint")
    database = os.environ.get("NEO4J_DATABASE", "").strip()
    version = os.environ.get("EXPECTED_NEO4J_VERSION", "").strip()
    password = os.environ.get("NEO4J_PASSWORD", "")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    if not database or not version or not password:
        raise ValueError("database name, expected version, and password are required")
    driver = GraphDatabase.driver(uri, auth=(username, password), telemetry_disabled=True)
    return driver, database, version


def _verify_target(driver, database: str, expected_version: str) -> None:
    driver.verify_connectivity()
    session = driver.session(database=database)
    try:
        component = session.run(
            "CALL dbms.components() YIELD name, versions, edition RETURN name, versions, edition"
        ).data()
        kernel = next(row for row in component if row["name"] == "Neo4j Kernel")
        if kernel["versions"][0] != expected_version or kernel["edition"] != "community":
            raise ValueError("server version or edition does not match the reviewed target")
        database_row = session.run(
            "SHOW DATABASES YIELD name, currentStatus WHERE name = $database RETURN currentStatus",
            database=database,
        ).single()
        if database_row is None or database_row["currentStatus"] != "online":
            raise ValueError("the explicitly selected Neo4j database is not online")
    finally:
        session.close()


def preflight(driver, database: str, expected_version: str) -> None:
    _verify_target(driver, database, expected_version)
    with driver.session(database=database) as session:
        history = session.run(
            "MATCH (n:__LiquibaseChangeSet) RETURN n.id AS id, n.execType AS execType ORDER BY n.id"
        ).data()
        validate_history(history, complete=False)
        row = session.run(
            "MATCH (n) WHERE any(label IN labels(n) WHERE label IN $labels) "
            "RETURN count(n) AS count",
            labels=APPLICATION_LABELS,
        ).single()
        application_nodes = 0 if row is None else row["count"]
    if application_nodes and os.environ.get("BACKUP_VERIFIED") != "1":
        raise ValueError(
            "application data exists; verify a restorable backup, then rerun with -BackupVerified"
        )


def postflight(driver, database: str, expected_version: str) -> None:
    _verify_target(driver, database, expected_version)
    with driver.session(database=database) as session:
        history = session.run(
            "MATCH (n:__LiquibaseChangeSet) RETURN n.id AS id, n.execType AS execType ORDER BY n.id"
        ).data()
        validate_history(history, complete=True)
        constraints = {
            row["name"] for row in session.run("SHOW CONSTRAINTS YIELD name RETURN name").data()
        }
        if missing_constraints := EXPECTED_CONSTRAINTS - constraints:
            raise ValueError(f"postflight constraints are missing: {sorted(missing_constraints)}")
        deadline = time.monotonic() + 60
        indexes: dict[str, str] = {}
        while time.monotonic() < deadline:
            indexes = {
                row["name"]: row["state"]
                for row in session.run("SHOW INDEXES YIELD name, state RETURN name, state").data()
            }
            if EXPECTED_INDEXES.issubset(indexes) and all(
                indexes[name] == "ONLINE" for name in EXPECTED_INDEXES
            ):
                break
            time.sleep(0.5)
    missing_constraints = EXPECTED_CONSTRAINTS - constraints
    missing_indexes = EXPECTED_INDEXES - indexes.keys()
    offline_indexes = {name for name in EXPECTED_INDEXES if indexes.get(name) != "ONLINE"}
    if missing_constraints or missing_indexes or offline_indexes:
        raise ValueError(
            "postflight structures incomplete: "
            f"constraints={sorted(missing_constraints)}, "
            f"indexes_missing={sorted(missing_indexes)}, "
            f"indexes_not_online={sorted(offline_indexes)}"
        )


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in {"preflight", "postflight"}:
        print("usage: migration_guard.py preflight|postflight", file=sys.stderr)
        return 2
    try:
        driver, database, expected_version = _connection()
        try:
            if sys.argv[1] == "preflight":
                preflight(driver, database, expected_version)
                print(f"Preflight passed for Neo4j {expected_version}, database {database}.")
            else:
                postflight(driver, database, expected_version)
                print("Postflight passed: expected constraints exist and indexes are online.")
        finally:
            driver.close()
    except Exception as error:
        print(f"Migration {sys.argv[1]} failed ({type(error).__name__}): {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
