"""Measure indexed SourceItem payload-reference lookup at increasing graph sizes.

Load the approved local environment first with ``scripts/load-local-env.ps1``.
The script creates only uniquely named benchmark SourceItem nodes and removes
those exact nodes in a ``finally`` block.
"""

from __future__ import annotations

import argparse
import os
import statistics
import time
import uuid

from neo4j import GraphDatabase

from memory_service.core.neo4j_target import is_local_bolt_uri

LOOKUP_QUERY = (
    "MATCH (n:SourceItem {payload_ref: $payload_ref}) RETURN n.source_id AS source_id LIMIT 1"
)


def _operators(plan: dict) -> set[str]:
    operator = plan.get("operatorType")
    result = {operator} if isinstance(operator, str) else set()
    for child in plan.get("children", []):
        result.update(_operators(child))
    return result


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--sizes",
        nargs="+",
        type=int,
        default=[100, 1_000, 10_000],
        help="cumulative benchmark node counts (default: 100 1000 10000)",
    )
    parser.add_argument(
        "--lookups", type=int, default=50, help="timed lookups per size (default: 50)"
    )
    args = parser.parse_args()
    if any(size <= 0 for size in args.sizes) or sorted(set(args.sizes)) != args.sizes:
        parser.error("sizes must be positive, unique, and in increasing order")
    if args.lookups < 5:
        parser.error("lookups must be at least 5 to report a median")
    return args


def main() -> None:
    args = _parse_args()
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    password = os.environ.get("NEO4J_PASSWORD")
    if not password:
        raise SystemExit("NEO4J_PASSWORD is required; load the local environment first")
    if not is_local_bolt_uri(uri):
        raise SystemExit("benchmark writes fixtures; NEO4J_URI must be a loopback Bolt endpoint")

    run_id = uuid.uuid4().hex
    source_prefix = f"m5bench-{run_id}-"
    payload_prefix = f"m5bench://{run_id}/"
    max_count = args.sizes[-1]
    payload_refs = [f"{payload_prefix}{index}" for index in range(max_count)]

    with GraphDatabase.driver(
        uri,
        auth=(username, password),
        database=database,
        telemetry_disabled=True,
    ) as driver:
        driver.verify_connectivity()
        session = driver.session(database=database)
        try:
            index = session.run(
                "SHOW INDEXES YIELD name, state WHERE name = 'source_payload_ref' RETURN state"
            ).single()
            if index is None or index["state"] != "ONLINE":
                raise SystemExit("source_payload_ref index is missing or not ONLINE")

            plan = (
                session.run("EXPLAIN " + LOOKUP_QUERY, payload_ref=payload_refs[-1]).consume().plan
            )
            operators = _operators(plan)
            if not any("NodeIndexSeek" in operator for operator in operators):
                raise SystemExit(f"lookup plan does not use an index seek: {operators}")

            previous_size = 0
            print(f"Neo4j lookup benchmark run: {run_id}")
            print("nodes\tmedian_ms\tlookups\tplan")
            for size in args.sizes:
                rows = [
                    {"source_id": f"{source_prefix}{index}", "payload_ref": payload_refs[index]}
                    for index in range(previous_size, size)
                ]
                session.run(
                    "UNWIND $rows AS row "
                    "CREATE (:SourceItem {source_id: row.source_id, payload_ref: row.payload_ref})",
                    rows=rows,
                ).consume()

                samples = []
                for _ in range(args.lookups):
                    started = time.perf_counter_ns()
                    record = session.run(LOOKUP_QUERY, payload_ref=payload_refs[size - 1]).single()
                    samples.append((time.perf_counter_ns() - started) / 1_000_000)
                    if record is None or record["source_id"] != f"{source_prefix}{size - 1}":
                        raise RuntimeError("benchmark lookup returned the wrong source item")

                print(f"{size}\t{statistics.median(samples):.3f}\t{args.lookups}\tNodeIndexSeek")
                previous_size = size
        finally:
            session.run(
                "MATCH (n:SourceItem) WHERE n.source_id STARTS WITH $source_prefix DETACH DELETE n",
                source_prefix=source_prefix,
            ).consume()
            session.close()


if __name__ == "__main__":
    main()
