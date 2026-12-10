"""Validate M6 parser-reference manifests and optional JSONL annotations."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

try:
    from jsonschema import Draft202012Validator, FormatChecker
except ImportError:  # pragma: no cover - exercised by the CLI error path
    Draft202012Validator = None  # type: ignore[assignment,misc]
    FormatChecker = None  # type: ignore[assignment,misc]


SPLITS = {"calibration", "dev", "sealed_test", "excluded"}
RIGHTS = {"approved", "restricted_approved", "pending", "excluded"}


class ValidationError(Exception):
    """Raised when a dataset invariant is violated."""


def _read_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationError(f"cannot read JSON file {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ValidationError(f"expected a JSON object in {path}")
    return value


def _validate_schema(value: dict[str, Any], schema_path: Path, label: str) -> None:
    if Draft202012Validator is None or FormatChecker is None:
        raise ValidationError(
            "JSON Schema validation requires the 'jsonschema' package; install it in the "
            "research/development environment (it is not an application runtime dependency)."
        )
    schema = _read_json(schema_path)
    try:
        Draft202012Validator.check_schema(schema)
        Draft202012Validator(schema, format_checker=FormatChecker()).validate(value)
    except Exception as exc:
        raise ValidationError(f"{label} does not satisfy {schema_path.name}: {exc}") from exc


def _source_path(source_root: Path, locator: str) -> Path:
    prefix = "corpus://prototype/"
    if not locator.startswith(prefix):
        raise ValidationError(f"unsupported or non-portable source locator: {locator!r}")
    relative = Path(locator.removeprefix(prefix))
    if relative.is_absolute() or ".." in relative.parts:
        raise ValidationError(f"source locator escapes the approved corpus root: {locator!r}")
    root = source_root.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValidationError(
            f"source locator resolves outside the approved corpus root: {locator!r}"
        )
    return path


def validate_source_bytes(source: dict[str, Any], content: bytes) -> None:
    source_id = source["source_id"]
    if len(content) != source.get("byte_length"):
        raise ValidationError(f"{source_id}: byte_length does not match source bytes")
    digest = hashlib.sha256(content).hexdigest()
    if digest != str(source.get("sha256", "")).lower():
        raise ValidationError(f"{source_id}: sha256 does not match source bytes")


def validate_manifest(manifest: dict[str, Any], source_root: Path) -> dict[str, dict[str, Any]]:
    sources = manifest.get("sources")
    if not isinstance(sources, list):
        raise ValidationError("manifest.sources must be an array")

    by_id: dict[str, dict[str, Any]] = {}
    lineage_splits: dict[str, set[str]] = defaultdict(set)
    for index, source in enumerate(sources):
        if not isinstance(source, dict):
            raise ValidationError(f"manifest.sources[{index}] must be an object")
        source_id = source.get("source_id")
        if not isinstance(source_id, str) or not source_id:
            raise ValidationError(f"manifest.sources[{index}] has no source_id")
        if source_id in by_id:
            raise ValidationError(f"duplicate source_id: {source_id}")
        by_id[source_id] = source

        rights = source.get("rights_status")
        split = source.get("split")
        lineage = source.get("lineage_group_id")
        if rights not in RIGHTS:
            raise ValidationError(f"{source_id}: invalid rights_status {rights!r}")
        if split not in SPLITS:
            raise ValidationError(f"{source_id}: invalid split {split!r}")
        if not isinstance(lineage, str) or not lineage:
            raise ValidationError(f"{source_id}: lineage_group_id is required")
        lineage_splits[lineage].add(split)

        if rights in {"pending", "excluded"} and (
            split != "excluded" or source.get("inclusion_status") != "excluded"
        ):
            raise ValidationError(f"{source_id}: uncleared rights require split=inclusion excluded")
        if rights == "restricted_approved" and not source.get("source_locator_ref"):
            raise ValidationError(
                f"{source_id}: restricted source needs an approved opaque locator"
            )

        locator = source.get("source_locator_ref")
        if split != "excluded" and source.get("inclusion_status") == "included":
            if not isinstance(locator, str):
                raise ValidationError(f"{source_id}: included source needs source_locator_ref")
            path = _source_path(source_root, locator)
            if not path.is_file():
                raise ValidationError(f"{source_id}: source file does not exist: {path}")
            validate_source_bytes(source, path.read_bytes())

    for lineage, splits in lineage_splits.items():
        if len(splits) > 1:
            raise ValidationError(f"lineage group {lineage!r} crosses splits: {sorted(splits)}")
    return by_id


def validate_annotation_record(
    item: dict[str, Any], schema_path: Path, sources_by_id: dict[str, dict[str, Any]], label: str
) -> None:
    _validate_schema(item, schema_path, label)
    source = item["source"]
    source_id = source["source_id"]
    manifest_source = sources_by_id.get(source_id)
    if manifest_source is None:
        raise ValidationError(f"{label}: source_id {source_id!r} absent from manifest")
    for field in (
        "source_id",
        "sha256",
        "byte_length",
        "media_type",
        "lineage_group_id",
        "input_family",
        "subtype",
        "provenance",
        "rights_status",
        "rights_record_id",
        "source_locator_ref",
        "generation_recipe_id",
    ):
        if field in source and source[field] != manifest_source.get(field):
            raise ValidationError(f"{label}: source.{field} disagrees with manifest")
    if item["evaluation"]["split"] != manifest_source["split"]:
        raise ValidationError(f"{label}: split disagrees with manifest")


def validate_annotations(
    annotation_paths: list[Path],
    schema_path: Path,
    sources_by_id: dict[str, dict[str, Any]],
) -> int:
    seen_ids: set[str] = set()
    count = 0
    for annotation_path in annotation_paths:
        if not annotation_path.is_file():
            raise ValidationError(f"annotation JSONL file does not exist: {annotation_path}")
        for line_number, raw in enumerate(
            annotation_path.read_text(encoding="utf-8").splitlines(), 1
        ):
            if not raw.strip():
                continue
            try:
                item = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise ValidationError(
                    f"invalid JSONL in {annotation_path.name} at line {line_number}: {exc}"
                ) from exc
            if not isinstance(item, dict):
                raise ValidationError(
                    f"annotation in {annotation_path.name} at line {line_number} "
                    "must be a JSON object"
                )
            label = f"{annotation_path.name} line {line_number}"
            validate_annotation_record(item, schema_path, sources_by_id, label)

            annotation_id = item["annotation_id"]
            if annotation_id in seen_ids:
                raise ValidationError(f"duplicate annotation_id across files: {annotation_id}")
            seen_ids.add(annotation_id)

            count += 1
    return count


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
    except ValueError:
        return False
    return True


def validate_sealed_storage_boundary(
    manifest: dict[str, Any],
    manifest_path: Path,
    source_root: Path,
    annotation_paths: list[Path],
    repository_root: Path,
) -> None:
    has_sealed_sources = any(
        source.get("split") == "sealed_test" and source.get("inclusion_status") == "included"
        for source in manifest.get("sources", [])
        if isinstance(source, dict)
    )
    if not has_sealed_sources:
        return

    sensitive_paths = [("manifest", manifest_path), ("source root", source_root)]
    sensitive_paths.extend(("annotation file", path) for path in annotation_paths)
    for label, path in sensitive_paths:
        if _is_within(path, repository_root):
            raise ValidationError(
                f"sealed-test {label} must be stored outside the repository: {path}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument(
        "--source-root", type=Path, required=True, help="root addressed by corpus://prototype/"
    )
    parser.add_argument("--manifest-schema", type=Path, required=True)
    parser.add_argument("--annotation-schema", type=Path, required=True)
    parser.add_argument(
        "--annotations",
        type=Path,
        nargs="*",
        default=[],
        help="optional JSONL annotation files; IDs are checked across all supplied files",
    )
    parser.add_argument(
        "--repository-root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="repository root used to keep sealed-test material outside version control",
    )
    args = parser.parse_args(argv)

    try:
        manifest = _read_json(args.manifest)
        _validate_schema(manifest, args.manifest_schema, "manifest")
        by_id = validate_manifest(manifest, args.source_root)
        validate_sealed_storage_boundary(
            manifest,
            args.manifest,
            args.source_root,
            args.annotations,
            args.repository_root,
        )
        annotation_count = 0
        if args.annotations:
            annotation_count = validate_annotations(args.annotations, args.annotation_schema, by_id)
    except ValidationError as exc:
        print(f"INVALID: {exc}", file=sys.stderr)
        return 1

    print(f"VALID: {len(by_id)} manifest sources; {annotation_count} annotation records")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
