"""Plan and apply reviewed cleanup of unreferenced source-store files."""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from neo4j import GraphDatabase

from memory_service.core.neo4j_intake import Neo4jIntakeRepository
from memory_service.core.source_reconciliation import CleanupManifest, SourceReconciler
from memory_service.core.source_store import SourceStore, source_store_from_environment


def _manifest_path(store: SourceStore, value: str | None) -> Path:
    raw_path = Path(value) if value else store.cleanup_plan_root / f"cleanup-{uuid.uuid4()}.json"
    base = store.cleanup_plan_root.resolve()
    unresolved_path = base / raw_path if not raw_path.is_absolute() else raw_path
    if unresolved_path.is_symlink():
        raise ValueError("cleanup manifest cannot be a symbolic link")
    path = unresolved_path.resolve()
    if base not in path.parents:
        raise ValueError(
            "cleanup manifest must be inside the source store's .cleanup-plans directory"
        )
    if path.suffix.lower() != ".json":
        raise ValueError("cleanup manifest filename must end in .json")
    return path


def _write_new_manifest(path: Path, content: str) -> None:
    descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _read_manifest(store: SourceStore, value: str) -> CleanupManifest:
    path = _manifest_path(store, value)
    if path.is_symlink() or not path.is_file():
        raise ValueError("cleanup manifest must be an existing regular file")
    if path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("cleanup manifest exceeds the size limit")
    return CleanupManifest.from_json(path.read_text(encoding="utf-8"))


def _is_permitted_database_uri(uri: str) -> bool:
    """Allow local prototype Bolt or verified TLS for a shared Neo4j deployment."""
    try:
        parsed = urlsplit(uri)
    except ValueError:
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.scheme == "bolt" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}:
        return parsed.port == 7687
    return parsed.scheme in {"bolt+s", "neo4j+s"} and parsed.hostname is not None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_parser = commands.add_parser("plan", help="create a reviewable cleanup manifest")
    plan_parser.add_argument(
        "--output", help="manifest filename inside SOURCE_STORE_ROOT/.cleanup-plans"
    )
    apply_parser = commands.add_parser("apply", help="apply one reviewed manifest")
    apply_parser.add_argument("manifest", help="reviewed manifest filename in .cleanup-plans")
    args = parser.parse_args()

    uri = os.environ.get("NEO4J_URI", "bolt://127.0.0.1:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    password = os.environ.get("NEO4J_PASSWORD", "")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    if not _is_permitted_database_uri(uri):
        print(
            "Use local Bolt or a verified TLS Bolt/Neo4j+S endpoint without embedded credentials.",
            file=sys.stderr,
        )
        return 2
    if not password or not database:
        print("Set NEO4J_PASSWORD and NEO4J_DATABASE in prototype/.env.", file=sys.stderr)
        return 2

    try:
        store = source_store_from_environment(repository_root=Path(__file__).parents[2])
        with GraphDatabase.driver(
            uri,
            auth=(username, password),
            telemetry_disabled=True,
        ) as driver:
            driver.verify_connectivity()
            reconciler = SourceReconciler(
                store,
                Neo4jIntakeRepository(driver, database=database),
            )
            if args.command == "plan":
                result = reconciler.create_manifest()
                path = _manifest_path(store, args.output)
                _write_new_manifest(path, result.manifest.to_json())
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                print(
                    f"Cleanup plan created: {path}\n"
                    f"Plan ID: {result.manifest.plan_id}\n"
                    f"SHA-256: {digest}\n"
                    f"Checked {result.candidates_checked} source objects; kept "
                    f"{result.referenced_kept} referenced objects. The manifest lists "
                    f"{len(result.manifest.objects)} unreferenced objects and "
                    f"{len(result.manifest.staging_files)} staging files for review. "
                    "No source-store files were deleted."
                )
                return 0

            manifest = _read_manifest(store, args.manifest)
            result = reconciler.apply_manifest(manifest)
            print(
                f"Cleanup plan {result.plan_id} applied: deleted "
                f"{result.objects_deleted} of {result.object_candidates} listed source objects; "
                f"kept {result.referenced_objects_kept} that became referenced; skipped "
                f"{result.changed_or_missing_objects_skipped} changed or missing objects; "
                f"deleted {result.staging_files_deleted} of {result.staging_candidates} "
                f"listed staging files; skipped "
                f"{result.changed_or_missing_staging_skipped} changed or missing staging files."
            )
            return 0
    except Exception as error:
        print(f"Source-store cleanup failed ({type(error).__name__}): {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
