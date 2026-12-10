"""Cross-record and sealed-storage checks for the M6 reference validator."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

SCRIPT_PATH = Path(__file__).parents[2] / "scripts" / "validate_m6_reference_dataset.py"
SPEC = importlib.util.spec_from_file_location("m6_reference_validator", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)


def source_record(
    root: Path,
    *,
    source_id: str = "source-1",
    lineage: str = "lineage-1",
    split: str = "calibration",
    content: bytes = b"source text",
) -> dict[str, Any]:
    relative_path = Path(f"{source_id}.txt")
    (root / relative_path).write_bytes(content)
    return {
        "source_id": source_id,
        "sha256": hashlib.sha256(content).hexdigest(),
        "byte_length": len(content),
        "media_type": "text/plain",
        "input_family": "conversation",
        "subtype": "plain_text",
        "lineage_group_id": lineage,
        "provenance": "synthetic",
        "rights_status": "approved",
        "split": split,
        "inclusion_status": "included",
        "source_locator_ref": f"corpus://prototype/{relative_path.as_posix()}",
    }


def annotation_record(source: dict[str, Any], annotation_id: str) -> dict[str, Any]:
    return {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": annotation_id,
        "case_id": source["source_id"],
        "source": {
            key: source[key]
            for key in (
                "source_id",
                "sha256",
                "byte_length",
                "media_type",
                "input_family",
                "subtype",
                "lineage_group_id",
                "provenance",
                "rights_status",
            )
        },
        "evaluation": {
            "split": source["split"],
            "expected_support_status": "not_assessed",
        },
        "annotation": {
            "kind": "independent",
            "status": "submitted",
            "protocol_version": "pilot-1",
            "reviewer_id": "reviewer-a",
            "created_at": "2026-12-04T00:00:00Z",
        },
        "units": [],
    }


def test_manifest_accepts_matching_hash_and_rejects_changed_source(tmp_path: Path) -> None:
    source = source_record(tmp_path)
    manifest = {"sources": [source]}
    assert validator.validate_manifest(manifest, tmp_path)["source-1"] == source

    source["sha256"] = "0" * 64
    with pytest.raises(validator.ValidationError, match="sha256 does not match"):
        validator.validate_manifest(manifest, tmp_path)


def test_manifest_rejects_lineage_crossing_splits(tmp_path: Path) -> None:
    first = source_record(tmp_path, source_id="source-a", split="dev")
    second = source_record(tmp_path, source_id="source-b", split="sealed_test")
    second["lineage_group_id"] = first["lineage_group_id"]

    with pytest.raises(validator.ValidationError, match="crosses splits"):
        validator.validate_manifest({"sources": [first, second]}, tmp_path)


def test_annotation_ids_are_unique_across_all_files(tmp_path: Path) -> None:
    source = source_record(tmp_path)
    schema_path = (
        Path(__file__).parents[3]
        / "data"
        / "m6_parser_references"
        / "schemas"
        / "parser-reference.schema.json"
    )
    one = tmp_path / "reviewer-a.jsonl"
    two = tmp_path / "reviewer-b.jsonl"
    serialized = json.dumps(annotation_record(source, "same-id")) + "\n"
    one.write_text(serialized, encoding="utf-8")
    two.write_text(serialized, encoding="utf-8")

    with pytest.raises(validator.ValidationError, match="duplicate annotation_id across files"):
        validator.validate_annotations([one, two], schema_path, {source["source_id"]: source})


def test_annotation_source_metadata_must_match_manifest(tmp_path: Path) -> None:
    source = source_record(tmp_path)
    annotation = annotation_record(source, "annotation-1")
    annotation["source"]["byte_length"] += 1
    path = tmp_path / "reviewer-a.jsonl"
    path.write_text(json.dumps(annotation) + "\n", encoding="utf-8")
    schema_path = (
        Path(__file__).parents[3]
        / "data"
        / "m6_parser_references"
        / "schemas"
        / "parser-reference.schema.json"
    )

    with pytest.raises(validator.ValidationError, match="source.byte_length disagrees"):
        validator.validate_annotations([path], schema_path, {source["source_id"]: source})


def test_sealed_material_is_rejected_inside_repository(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    repository.mkdir()
    manifest = {"sources": [{"split": "sealed_test", "inclusion_status": "included"}]}

    with pytest.raises(validator.ValidationError, match="must be stored outside the repository"):
        validator.validate_sealed_storage_boundary(
            manifest,
            repository / "sealed-manifest.json",
            repository / "sealed-sources",
            [repository / "sealed-labels.jsonl"],
            repository,
        )


def test_sealed_material_is_accepted_outside_repository(tmp_path: Path) -> None:
    repository = tmp_path / "repo"
    private = tmp_path / "private-evaluation"
    repository.mkdir()
    private.mkdir()
    manifest = {"sources": [{"split": "sealed_test", "inclusion_status": "included"}]}

    validator.validate_sealed_storage_boundary(
        manifest,
        private / "sealed-manifest.json",
        private / "sources",
        [private / "sealed-labels.jsonl"],
        repository,
    )
