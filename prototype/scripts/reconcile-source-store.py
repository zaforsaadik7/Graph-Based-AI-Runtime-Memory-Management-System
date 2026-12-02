"""Reconcile aged source-store objects against authoritative Neo4j references."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from neo4j import GraphDatabase

from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.neo4j_target import is_local_bolt_uri
from memory_service.core.source_reconciliation import SourceReconciler
from memory_service.core.source_store import ContentAddressedFileStore


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="report cleanup candidates without deleting files",
    )
    mode.add_argument(
        "--apply",
        action="store_true",
        help="delete eligible files; without this flag the command only previews",
    )
    parser.add_argument(
        "--grace-seconds",
        type=int,
        default=int(os.environ.get("SOURCE_STORE_ORPHAN_GRACE_SECONDS", "86400")),
        help="minimum object/staging age before cleanup (default: 24 hours)",
    )
    args = parser.parse_args()
    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    password = os.environ.get("NEO4J_PASSWORD", "")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    if not is_local_bolt_uri(uri):
        print("Source-store reconciliation only permits the local Neo4j endpoint.", file=sys.stderr)
        return 2
    if not password or not database:
        print("Set NEO4J_PASSWORD and NEO4J_DATABASE in prototype/.env.", file=sys.stderr)
        return 2

    try:
        store = ContentAddressedFileStore.from_environment(
            repository_root=Path(__file__).parents[2]
        )
        with GraphDatabase.driver(
            uri,
            auth=(username, password),
            telemetry_disabled=True,
        ) as driver:
            driver.verify_connectivity()
            repository = Neo4jIntakeRepository(driver, database=database)
            result = SourceReconciler(
                store,
                repository,
                grace_period_seconds=args.grace_seconds,
            ).run(dry_run=not args.apply)
        mode = "Dry run" if result.dry_run else "Cleanup"
        print(
            f"{mode} complete: checked {result.candidates_checked} old objects, "
            f"kept {result.referenced_kept} referenced objects, found "
            f"{result.orphan_candidates_pending} orphan candidates still within their "
            f"observation grace period, found {result.orphaned_eligible} eligible orphans, "
            f"removed {result.orphaned_deleted}; found "
            f"{result.staging_files_eligible} aged staging files and removed "
            f"{result.staging_files_deleted} abandoned staging files."
        )
        return 0
    except Exception as error:
        print(f"Source-store reconciliation failed ({type(error).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
