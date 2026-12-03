"""CLI safety tests for reviewed source-store cleanup manifests."""

from pathlib import Path
from runpy import run_path

import pytest

from memory_service.core.source_store import ContentAddressedFileStore

REPOSITORY_ROOT = Path(__file__).parents[3]
cli = run_path(str(Path(__file__).parents[2] / "scripts" / "reconcile-source-store.py"))
manifest_path = cli["_manifest_path"]
write_new_manifest = cli["_write_new_manifest"]
is_permitted_database_uri = cli["_is_permitted_database_uri"]


def make_store(tmp_path):
    return ContentAddressedFileStore(
        tmp_path / "source-store",
        repository_root=REPOSITORY_ROOT,
        max_source_bytes=1024,
    )


def test_manifest_output_is_confined_to_cleanup_plan_directory(tmp_path):
    store = make_store(tmp_path)
    path = manifest_path(store, "plan.json")
    assert path == store.cleanup_plan_root / "plan.json"

    with pytest.raises(ValueError, match="inside the source store"):
        manifest_path(store, "..\\outside.json")

    with pytest.raises(ValueError, match="inside the source store"):
        manifest_path(store, str(tmp_path / "outside.json"))


def test_manifest_writer_never_overwrites_an_existing_review_plan(tmp_path):
    store = make_store(tmp_path)
    path = manifest_path(store, "review.json")
    write_new_manifest(path, '{"reviewed": false}\n')

    with pytest.raises(FileExistsError):
        write_new_manifest(path, '{"reviewed": true}\n')

    assert path.read_text(encoding="utf-8") == '{"reviewed": false}\n'


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("bolt://127.0.0.1:7687", True),
        ("bolt+s://graph.example.org:7687", True),
        ("neo4j+s://graph.example.org", True),
        ("bolt://graph.example.org:7687", False),
        ("bolt+ssc://graph.example.org:7687", False),
        ("bolt+s://user:password@graph.example.org:7687", False),
        ("not-a-database-uri", False),
    ],
)
def test_cleanup_cli_allows_only_local_or_verified_tls_database_uris(uri, expected):
    assert is_permitted_database_uri(uri) is expected
