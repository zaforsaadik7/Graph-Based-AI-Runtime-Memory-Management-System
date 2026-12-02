"""Verify Bolt connectivity using a disposable transaction that is rolled back."""

from __future__ import annotations

import os
import sys
import uuid

from neo4j import GraphDatabase

from memory_service.core.neo4j_target import is_local_bolt_uri


def main() -> int:
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    password = os.environ.get("NEO4J_PASSWORD")
    if not is_local_bolt_uri(uri):
        print("The setup check only permits the local Bolt address on port 7687.", file=sys.stderr)
        return 2
    if not password:
        print("Set NEO4J_PASSWORD in prototype/.env before this check.", file=sys.stderr)
        return 2

    marker = str(uuid.uuid4())
    try:
        with GraphDatabase.driver(
            uri,
            auth=(username, password),
            telemetry_disabled=True,
        ) as driver:
            driver.verify_connectivity()
            component = next(
                record
                for record in driver.execute_query(
                    "CALL dbms.components() YIELD name, versions, edition "
                    "RETURN name, versions, edition"
                ).records
                if record["name"] == "Neo4j Kernel"
            )
            if component["versions"][0] != "5.26.34" or component["edition"] != "community":
                raise RuntimeError(
                    "The running database does not match the approved local version."
                )
            with driver.session() as session:
                transaction = session.begin_transaction()
                transaction.run(
                    "CREATE (:PrototypeConnectivityCheck {marker: $marker})",
                    marker=marker,
                ).consume()
                created = transaction.run(
                    "MATCH (n:PrototypeConnectivityCheck {marker: $marker}) "
                    "RETURN n.marker AS marker",
                    marker=marker,
                ).single()
                if created is None or created["marker"] != marker:
                    transaction.rollback()
                    raise RuntimeError("The disposable transaction read did not match its write.")
                transaction.rollback()
                remaining = session.run(
                    "MATCH (n:PrototypeConnectivityCheck {marker: $marker}) "
                    "RETURN count(n) AS count",
                    marker=marker,
                ).single()
                if remaining is None or remaining["count"] != 0:
                    raise RuntimeError("The rollback left a disposable record behind.")
        print(
            "Neo4j Community 5.26.34 connection, transactional write/read, rollback, "
            "and cleanup check passed."
        )
        return 0
    except Exception as error:  # Keep authentication values out of diagnostic output.
        print(f"Neo4j connectivity check failed ({type(error).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
