"""Rule-registry checks and arithmetic on hand-counted examples, without parser runs."""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from fractions import Fraction
from pathlib import Path

import pytest

PROTOTYPE = Path(__file__).resolve().parents[2]
EXAMPLES = json.loads(
    (PROTOTYPE / "tests/fixtures/m6_scoring_rules/hand-checked.v1.json").read_text(encoding="utf-8")
)


@pytest.fixture
def validator(monkeypatch):
    monkeypatch.syspath_prepend(str(PROTOTYPE / "scripts"))
    import validate_m6_scoring_rules

    return validate_m6_scoring_rules


@pytest.fixture
def register(validator):
    return validator.load_register(validator.REGISTER)


@pytest.fixture
def tasks(validator, register):
    return validator.validate_register(register)


def test_every_task_has_a_hand_checked_example(register, tasks):
    examples = EXAMPLES["metric_cases"]
    assert EXAMPLES["schema_version"] == "m6-scoring-rule-examples.v1"
    assert EXAMPLES["rules_version"] == register["rules_version"]
    assert {example["task"] for example in examples} == tasks.keys()
    assert len({example["id"] for example in examples}) == len(examples)


def test_candidate_boundaries_match_approved_task_groups(register, tasks):
    paired = {key: set(t["candidates"]) for key, t in tasks.items() if t["mode"] == "paired"}
    assert paired == {
        "embedded_pdf_text": {
            "pdfplumber_embedded",
            "docling_embedded",
            "unstructured_embedded",
            "docvortex_embedded",
        },
        "speech_activity": {"rms_vad", "silero_vad"},
        "python_syntax": {"python_ast", "python_tree_sitter"},
    }
    assert register["profiles"]["pdfplumber_embedded"]["state"] == "conditional"
    assert register["profiles"]["pyav_video"]["state"] == "conditional"
    assert tasks["video_transcript"]["mode"] == tasks["video_alignment"]["mode"] == "blocked"
    assert tasks["english_transcription"]["mode"] == "reference_only"
    assert tasks["bangla_transcription"]["mode"] == "diagnostic"
    assert tasks["printed_image_ocr"]["candidates"] == ["ppocr_printed_en"]


@pytest.mark.parametrize("example", EXAMPLES["metric_cases"], ids=lambda example: example["id"])
def test_hand_calculated_primary_arithmetic(register, tasks, example):
    assert example["input"] and example["expected"]
    rule = register["metrics"][tasks[example["task"]]["metric"]]
    counts = example["counts"]
    if counts is None:
        assert example["score"] is None and example["unavailable_reason"] in {
            "unresolved_reference", "rejection_diagnostic",
        }
        return
    assert counts.keys() == rule["numerator"].keys() | rule["denominator"].keys()
    assert all(type(count) is int and count >= 0 for count in counts.values())

    numerator = sum(counts[key] * weight for key, weight in rule["numerator"].items())
    denominator = sum(counts[key] * weight for key, weight in rule["denominator"].items())
    if example["score"] is None:
        assert denominator == 0 and example["unavailable_reason"] == "zero_denominator"
    else:
        assert denominator > 0
        assert "unavailable_reason" not in example
        value = Fraction(numerator, denominator)
        assert value == Fraction(example["score"])
        if rule["unit"] == "fraction":
            assert 0 <= value <= 1


@pytest.mark.parametrize("example", EXAMPLES["locator_cases"], ids=lambda example: example["id"])
def test_hand_calculated_location_boundaries(tasks, example):
    location = tasks[example["task"]]["location"]
    values = example["input"]
    if location["tolerance"] == "exact":
        matches = values["expected"] == values["observed"]
    elif location["tolerance"] == "iou_at_least":
        overlap = Fraction(values["overlap_area"], values["union_area"])
        matches = overlap >= Fraction(str(location["threshold"]))
    else:
        assert location["tolerance"] == "reference_resolution"
        resolution = values["resolution_ms"]
        matches = None if resolution is None else abs(values["delta_ms"]) <= resolution
    assert matches is example["expected"]


@pytest.mark.parametrize("example", EXAMPLES["pairing_cases"], ids=lambda example: example["id"])
def test_hand_calculated_eligible_denominator_and_usable_pairs(example):
    eligible = set(example["predeclared_pair_eligible"])
    usable_a, usable_b = set(example["usable_a"]), set(example["usable_b"])
    counts = {
        "pair_eligible": len(eligible),
        "paired_usable_content": len(eligible & usable_a & usable_b),
    }
    for side, usable in (("a", usable_a), ("b", usable_b)):
        attempts = example[f"attempts_{side}"]
        rows = [source for ids in attempts.values() for source in ids]
        ids = set(rows)
        assert len(ids) == len(rows)
        assert eligible <= ids
        assert usable <= set(attempts.get("complete", [])) | set(attempts.get("partial", []))
        counts[f"all_attempted_{side}"] = len(ids)
        counts[f"eligible_nonusable_{side}"] = len(eligible - usable)
    assert counts == example["expected"]


@pytest.mark.parametrize("example", EXAMPLES["lineage_cases"], ids=lambda example: example["id"])
def test_toy_related_variants_obey_reference_lineage_guard(validator, tmp_path, example):
    from validate_m6_reference_dataset import validate_manifest

    sources = []
    for record in example["inputs"]:
        source_id = record["source_id"]
        filename = f"{source_id}.txt"
        data = source_id.encode("utf-8")
        (tmp_path / filename).write_bytes(data)
        sources.append(
            {
                **record,
                "sha256": hashlib.sha256(data).hexdigest(),
                "byte_length": len(data),
                "rights_status": "approved",
                "inclusion_status": "included",
                "source_locator_ref": f"corpus://prototype/{filename}",
            }
        )

    if example["expected_rejection"]:
        with pytest.raises(validator.ValidationError, match="crosses splits"):
            validate_manifest({"sources": sources}, tmp_path)
    else:
        assert len(validate_manifest({"sources": sources}, tmp_path)) == len(sources)


@pytest.mark.parametrize(
    ("defect", "message"),
    [
        ("missing_family", "all eleven"),
        ("duplicate_task", "duplicate task"),
        ("two_primary_metrics", "does not satisfy"),
        ("unknown_metric", "unknown primary"),
        ("missing_location_tolerance", "does not satisfy"),
        ("nonfinite_location_tolerance", "finite"),
        ("missing_time_resolution_key", "does not satisfy"),
        ("unknown_candidate", "unknown candidate"),
        ("wrong_candidate_task", "outside its admitted task scope"),
        ("diagnostic_in_paired_task", "two ready task peers"),
        ("one_ready_peer", "two ready task peers"),
        ("duplicate_candidate_identity", "identities must be distinct"),
        ("blocked_rule_assigns_candidate", "blocked task cannot assign"),
        ("missing_timeout_counter", "required outcome count"),
        ("missing_evidence_file", "evidence link"),
        ("unrecognized_version", "does not satisfy"),
        ("promoted_stage", "does not satisfy"),
        ("invented_profile_identity", "differs from its approved R3 admission"),
        ("ai_only_exploratory", "does not satisfy"),
        ("unadjudicated_confirmatory", "does not satisfy"),
    ],
)
def test_invalid_register_is_rejected(validator, register, tasks, defect, message):
    if defect == "missing_family":
        register["groups"][0]["families"].pop()
    elif defect == "duplicate_task":
        register["groups"][0]["families"][1]["tasks"].append(deepcopy(tasks["pasted_text"]))
    elif defect == "two_primary_metrics":
        tasks["pasted_text"]["metric"] = ["exact_units", "character_error"]
    elif defect == "unknown_metric":
        tasks["pasted_text"]["metric"] = "made_up_metric"
    elif defect == "missing_location_tolerance":
        tasks["printed_image_ocr"]["location"].pop("threshold")
    elif defect == "nonfinite_location_tolerance":
        tasks["printed_image_ocr"]["location"]["threshold"] = float("nan")
    elif defect == "missing_time_resolution_key":
        tasks["speech_activity"]["location"].pop("key")
    elif defect == "unknown_candidate":
        tasks["python_syntax"]["candidates"].append("unregistered_runtime")
    elif defect == "wrong_candidate_task":
        tasks["embedded_pdf_text"]["candidates"].append("ppocr_printed_en")
    elif defect == "diagnostic_in_paired_task":
        profiles = register["profiles"]
        profiles["whisper_base_bn_diagnostic"]["scope"].append("english_transcription")
        tasks["english_transcription"]["candidates"].append("whisper_base_bn_diagnostic")
        tasks["english_transcription"]["mode"] = "paired"
    elif defect == "one_ready_peer":
        tasks["embedded_pdf_text"]["candidates"] = ["pdfplumber_embedded", "docling_embedded"]
    elif defect == "duplicate_candidate_identity":
        profiles = register["profiles"]
        profiles["docling_embedded"]["identity"] = profiles["docvortex_embedded"]["identity"]
    elif defect == "blocked_rule_assigns_candidate":
        register["profiles"]["whisper_base_en"]["scope"].append("video_transcript")
        tasks["video_transcript"]["candidates"].append("whisper_base_en")
    elif defect == "missing_timeout_counter":
        register["policy"]["reporting_counts"].remove("timeout")
    elif defect == "missing_evidence_file":
        register["profiles"]["baseline_text"]["evidence"].append("absent_file.md")
    elif defect == "unrecognized_version":
        register["schema_version"] = "other_version"
    elif defect == "invented_profile_identity":
        register["profiles"]["docling_embedded"]["identity"] = "unreviewed substituted build"
    elif defect == "ai_only_exploratory":
        register["policy"]["evidence_boundary"]["ai_observations_alone_eligible"] = True
    elif defect == "unadjudicated_confirmatory":
        register["policy"]["evidence_boundary"]["confirmatory_human_adjudication_required"] = False
    else:
        register["phase"] = "candidate_accuracy"

    with pytest.raises(validator.ValidationError, match=message):
        validator.validate_register(register)


@pytest.mark.parametrize(
    "profile_id",
    [
        "paddleocr_vl_18",
        "mineru_flash",
        "qwen3_asr",
        "indicconformer_bn",
    ],
)
def test_a_register_edit_cannot_self_admit_an_unapproved_profile(
    validator,
    register,
    tasks,
    profile_id,
):
    clone = deepcopy(register["profiles"]["docling_embedded"])
    clone["identity"] = profile_id
    register["profiles"][profile_id] = clone
    tasks["embedded_pdf_text"]["candidates"].append(profile_id)

    with pytest.raises(validator.ValidationError, match="approved R3 admission list"):
        validator.validate_register(register)


@pytest.mark.parametrize("change", ["scope_expansion", "diagnostic_promotion"])
def test_coordinated_rule_and_profile_changes_cannot_grant_admission(
    validator,
    register,
    tasks,
    change,
):
    if change == "scope_expansion":
        register["profiles"]["docling_embedded"]["scope"].append("pdf_layout")
        tasks["pdf_layout"].update(mode="reference_only", candidates=["docling_embedded"])
    else:
        register["profiles"]["whisper_base_bn_diagnostic"]["state"] = "admitted"
        tasks["bangla_transcription"]["mode"] = "reference_only"

    with pytest.raises(validator.ValidationError, match="differs from its approved R3 admission"):
        validator.validate_register(register)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            '{"task":{"metric":"exact_units","metric":"word_error"}}',
            "duplicate scoring register field",
        ),
        ('{"threshold": NaN}', "non-finite scoring register constant"),
        ('{"threshold": Infinity}', "non-finite scoring register constant"),
        ('["not-a-register"]', "must be a JSON object"),
    ],
)
def test_register_loader_rejects_ambiguous_or_invalid_json(validator, tmp_path, text, message):
    file = tmp_path / "rules.json"
    file.write_text(text, encoding="utf-8")
    with pytest.raises(validator.ValidationError, match=message):
        validator.load_register(file)
