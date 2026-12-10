"""Validate the preparation-only M6 scoring register and its local evidence links."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

from validate_m6_reference_dataset import ValidationError, _validate_schema

REPOSITORY = Path(__file__).resolve().parents[2]
CONFIG = REPOSITORY / "prototype" / "config"
REGISTER = CONFIG / "m6-parser-scoring-rules.v1.json"
SCHEMA = CONFIG / "m6-parser-scoring-rules.schema.json"
FAMILIES = frozenset(
    {
        "conversation-text",
        "structured-records",
        "common-documents",
        "tables-spreadsheets",
        "images-screenshots-diagrams",
        "audio-voice-messages",
        "video",
        "code-project-files",
        "archives-multifile",
        "web-email-api-tool",
        "unknown-malformed-unsupported",
    }
)
REPORTING_COUNTS = frozenset(
    {
        "all_attempted",
        "pair_eligible",
        "paired_usable_content",
        "valid_output",
        "partial",
        "unsupported",
        "malformed",
        "failed",
        "timeout",
        "capacity",
        "safety_failure",
        "reference_unscorable",
    }
)
READY_STATES = {"baseline", "admitted"}
SINGLE_PROFILE_STATES = {
    "conformance": READY_STATES,
    "reference_only": READY_STATES,
    "diagnostic": {"diagnostic"},
    "conditional": {"conditional"},
}
# V1 admission boundary reviewed against the R3.1 readiness register. A rule edit
# cannot grant a new profile, substitute a build, or broaden its task scope.
APPROVED_PROFILES_V1 = {
    "baseline_text": (
        "baseline",
        "Approved isolated stdlib-safe-structured-parser 1.0.0",
        ("conversation_turns", "pasted_text", "plain_document"),
    ),
    "baseline_structured": (
        "baseline",
        "Approved isolated stdlib-safe-structured-parser 1.0.0",
        ("json_document", "json_lines", "yaml_document", "xml_elements", "static_api_tool"),
    ),
    "baseline_tables": (
        "baseline",
        "Approved deterministic CSV/TSV route",
        ("delimited_cells",),
    ),
    "baseline_office": (
        "baseline",
        "Approved local DOCX/PPTX/XLSX adapters and exact locked optional document dependencies",
        ("office_blocks", "workbook_cells"),
    ),
    "python_ast": (
        "baseline",
        "Python 3.12.16 ast route",
        ("python_syntax",),
    ),
    "python_tree_sitter": (
        "admitted",
        "Tree-sitter 0.27.0 with Python grammar 0.25.0",
        ("python_syntax",),
    ),
    "baseline_project": (
        "baseline",
        "Approved per-file detection and source-preservation routes",
        ("project_files",),
    ),
    "baseline_archive": (
        "baseline",
        "Approved safe in-memory ZIP/TAR/GZIP member router",
        ("archive_members",),
    ),
    "baseline_upload": (
        "baseline",
        "Approved M5/M6 per-source intake and routing contracts",
        ("upload_members",),
    ),
    "baseline_web": (
        "baseline",
        "Approved deterministic HTML and email adapter",
        ("web_snapshot", "email_message"),
    ),
    "baseline_dispatch": (
        "baseline",
        "Approved isolated signature detector and source-only fallback",
        ("safe_fallback",),
    ),
    "pdfplumber_embedded": (
        "conditional",
        "pdfplumber 0.11.11 embedded-text baseline",
        ("embedded_pdf_text",),
    ),
    "docling_embedded": (
        "admitted",
        "docling-parse 7.28.0 embedded PDF route",
        ("embedded_pdf_text",),
    ),
    "unstructured_embedded": (
        "admitted",
        "Unstructured 0.27.39 fast strategy, basic sorting",
        ("embedded_pdf_text",),
    ),
    "docvortex_embedded": (
        "admitted",
        "DocVortex native PDF 0.7.2",
        ("embedded_pdf_text",),
    ),
    "baseline_image_meta": (
        "baseline",
        "Approved deterministic image metadata route",
        ("image_metadata",),
    ),
    "ppocr_printed_en": (
        "admitted",
        "PP-OCRv6 Small with the pinned PaddleOCR 3.8.0/PaddleX 3.8.0 CPU ONNX profile",
        ("scanned_pdf_ocr", "printed_image_ocr"),
    ),
    "rms_vad": (
        "baseline",
        "Approved RMS speech-activity baseline with separately declared matched-grid control",
        ("speech_activity",),
    ),
    "silero_vad": (
        "admitted",
        "Silero VAD 6.2.3 generic ONNX CPU",
        ("speech_activity",),
    ),
    "whisper_base_en": (
        "admitted",
        "Multilingual Whisper Base CPU with pywhispercpp 1.5.1, English evaluation",
        ("english_transcription",),
    ),
    "whisper_base_bn_diagnostic": (
        "diagnostic",
        "Same pinned Whisper Base CPU, Bangla diagnostic",
        ("bangla_transcription",),
    ),
    "pyav_video": (
        "conditional",
        "PyAV 19.0.2 opt-in bounded video inspection and sampling",
        ("video_tracks", "video_frames"),
    ),
}


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValidationError(f"duplicate scoring register field: {key!r}")
        value[key] = item
    return value


def _reject_json_constant(value: str) -> None:
    raise ValidationError(f"non-finite scoring register constant: {value}")


def load_register(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"),
            object_pairs_hook=_unique_keys,
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValidationError(f"cannot read scoring register: {error}") from error
    if not isinstance(value, dict):
        raise ValidationError("scoring register must be a JSON object")
    return value


def _index_rows(rows: list[dict[str, Any]], label: str) -> dict[str, dict[str, Any]]:
    indexed = {}
    for row in rows:
        if row["id"] in indexed:
            raise ValidationError(f"duplicate {label}: {row['id']}")
        indexed[row["id"]] = row
    return indexed


def _validate_local_links(links: set[str], repository: Path) -> None:
    root = repository.resolve()
    for link in sorted(links):
        relative = Path(link)
        path = (root / relative).resolve()
        if relative.is_absolute() or not path.is_relative_to(root) or not path.is_file():
            raise ValidationError(f"missing or non-repository evidence link: {link}")


def _validate_profile_admissions(profiles: dict[str, Any]) -> None:
    if profiles.keys() != APPROVED_PROFILES_V1.keys():
        raise ValidationError("profile list differs from the approved R3 admission list")
    for name, profile in profiles.items():
        state, identity, scope = APPROVED_PROFILES_V1[name]
        if (
            state != profile["state"]
            or identity != profile["identity"]
            or set(scope) != set(profile["scope"])
        ):
            raise ValidationError(f"{name}: profile differs from its approved R3 admission")


def _validate_task(task: dict[str, Any], metrics: dict[str, Any], profiles: dict[str, Any]) -> None:
    task_id = task["id"]
    if task["metric"] not in metrics:
        raise ValidationError(f"{task_id}: unknown primary metric {task['metric']!r}")
    location = task["location"]
    if location["tolerance"] == "iou_at_least" and not math.isfinite(location["threshold"]):
        raise ValidationError(f"{task_id}: locator threshold must be finite")

    states = []
    for name in task["candidates"]:
        if name not in profiles:
            raise ValidationError(f"{task_id}: unknown candidate profile {name!r}")
        profile = profiles[name]
        if task_id not in profile["scope"]:
            raise ValidationError(f"{task_id}: {name} is outside its admitted task scope")
        states.append(profile["state"])

    mode = task["mode"]
    if mode == "paired":
        identities = {profiles[name]["identity"] for name in task["candidates"]}
        if sum(state in READY_STATES for state in states) < 2 or not set(states) <= READY_STATES | {
            "conditional"
        }:
            raise ValidationError(f"{task_id}: paired rule needs two ready task peers")
        if len(identities) != len(states):
            raise ValidationError(f"{task_id}: paired candidate identities must be distinct")
    elif mode == "blocked":
        if states:
            raise ValidationError(f"{task_id}: a blocked task cannot assign a candidate")
    elif len(states) != 1 or states[0] not in SINGLE_PROFILE_STATES[mode]:
        raise ValidationError(f"{task_id}: candidate state does not match the {mode} rule")


def validate_register(
    register: dict[str, Any], *, repository: Path = REPOSITORY
) -> dict[str, dict[str, Any]]:
    """Check shape, coverage, comparison boundaries and local provenance pointers."""
    _validate_schema(register, SCHEMA, "M6 scoring register")
    groups = _index_rows(register["groups"], "group")
    families = _index_rows(
        [family for group in groups.values() for family in group["families"]], "family"
    )
    if set(families) != FAMILIES:
        raise ValidationError("rule coverage must match all eleven approved input families")
    if set(register["policy"]["reporting_counts"]) != REPORTING_COUNTS:
        raise ValidationError("reporting policy omits or renames a required outcome count")

    tasks = _index_rows([task for family in families.values() for task in family["tasks"]], "task")
    metrics, profiles = register["metrics"], register["profiles"]
    for task in tasks.values():
        _validate_task(task, metrics, profiles)

    if {task["metric"] for task in tasks.values()} != set(metrics):
        raise ValidationError("the primary metric bank contains an unused formula")
    _validate_profile_admissions(profiles)
    for name, profile in profiles.items():
        assigned = {task["id"] for task in tasks.values() if name in task["candidates"]}
        if assigned != set(profile["scope"]):
            raise ValidationError(f"{name}: profile scope and task assignments disagree")

    links = set(register["policy"]["evidence_boundary"]["references"])
    links.update(link for profile in profiles.values() for link in profile["evidence"])
    _validate_local_links(links, repository)
    return tasks


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--register", type=Path, default=REGISTER)
    args = parser.parse_args()
    try:
        register = load_register(args.register)
        tasks = validate_register(register)
    except ValidationError as error:
        parser.exit(1, f"{error}\n")
    print(
        f"Validated R3.2 rule register {register['rules_version']}: "
        f"{len(FAMILIES)} families, {len(tasks)} tasks, {len(register['profiles'])} profiles."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
