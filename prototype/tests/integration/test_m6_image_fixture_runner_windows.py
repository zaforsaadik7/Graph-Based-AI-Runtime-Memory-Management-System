"""Exact image metadata and Windows worker controls for R3.2."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
FIXTURES = Path(__file__).parents[1] / "fixtures" / "m6_image_metadata"
VISUAL_WARNING = "image_text_and_visual_semantics_not_parsed"
OUTPUT_CAP = "adapter_output_byte_limit_reached"
PIXEL_CAP = "image_pixel_limit_exceeded"
FRAME_CAP = "image_frame_limit_exceeded"
SVG_WARNING = "svg_vector_content_preserved_but_not_rendered_or_ocr_parsed"


@dataclass(frozen=True)
class ImageLabel:
    subtype: str
    mode: str | None
    frame_count: int
    byte_length: int
    sha256: str


# Frozen from the authored properties and independently checked container bytes.
# Every raster has an original 12 by 8 pixel canvas or initial image.
LABELS = {
    "alpha.png": ImageLabel(
        "png",
        "RGBA",
        1,
        82,
        "a842b05ac374b93e899019ed7c3906928e9945d29ff80ae915830b4ecba6b5be",
    ),
    "orientation.jpg": ImageLabel(
        "jpeg",
        "RGB",
        1,
        668,
        "f6ad2b24e04f76f175c42be5a1a59400ee28b7eb1e48fa8abad6e20a29f83642",
    ),
    "palette.gif": ImageLabel(
        "gif",
        "P",
        1,
        813,
        "f5959a45db54daa680639106e35d085f7dad887eb805a45ce85fe72036aecc63",
    ),
    "grayscale.tiff": ImageLabel(
        "tiff",
        "L",
        1,
        218,
        "9ee18f37db7b0fa1f3e5af380199d900e4e93318c7d20e3517dff67dea77ed09",
    ),
    "rgb.bmp": ImageLabel(
        "bmp",
        "RGB",
        1,
        342,
        "3072f5102ca11b4bec6a52c00020e0fc7eb1670593efc5d01808af2c8af0adff",
    ),
    "lossless.webp": ImageLabel(
        "webp",
        "RGB",
        1,
        38,
        "653a223997bf699aae0fb3b51ac9166204e79e5731a79def22cfb607bfe7b638",
    ),
    "two-frames.gif": ImageLabel(
        "gif",
        "P",
        2,
        1647,
        "593614376d57d936084bb724581c3187f6f9cf57f172336251c0ffdd8b0cb777",
    ),
    "plain.svg": ImageLabel(
        "svg",
        None,
        0,
        107,
        "35c742dd0c7cbf1d39fd40dd59105ab59950c9419d5e34d585ce2a221325927b",
    ),
}


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_image_fixture

    return run_m6_image_fixture


def image_case(name="alpha.png"):
    from score_m6_image_fixture import (
        IMAGE_ENGINEERING_PROTOCOL,
        IMAGE_MEDIA_TYPES,
        MALFORMED_RASTER,
        SVG_SOURCE_ONLY,
    )
    from score_m6_json_fixture import ENGINEERING_AUTHOR

    if name == "malformed.png":
        data = b"\x89PNG\r\n\x1a\n"
        label = ImageLabel("png", None, 0, len(data), hashlib.sha256(data).hexdigest())
    else:
        label = LABELS[name]
        data = (FIXTURES / name).read_bytes()
    identity = {
        "source_id": f"engineering-image-{name}",
        "sha256": label.sha256,
        "byte_length": label.byte_length,
        "media_type": IMAGE_MEDIA_TYPES[label.subtype],
        "input_family": "image",
        "subtype": label.subtype,
        "lineage_group_id": "engineering-image-metadata",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    evaluation = {"split": "calibration", "expected_support_status": "supported"}
    units = []
    if name == "plain.svg":
        evaluation.update(
            expected_support_status="partial_by_design", route_contract_id=SVG_SOURCE_ONLY
        )
    elif name == "malformed.png":
        evaluation.update(expected_support_status="unsupported", route_contract_id=MALFORMED_RASTER)
    else:
        properties = {
            "format": label.subtype.upper(),
            "width": 12,
            "height": 8,
            "mode": label.mode,
            "frame_count": label.frame_count,
        }
        units.append(
            {
                "unit_id": "original-image",
                "unit_type": "image",
                "ordinal": 0,
                "segments": [
                    {
                        "segment_id": key,
                        "ordinal": ordinal,
                        "segment_type": "image_metadata_property",
                        "verification_status": "verified",
                        "expected_route_status": "returned",
                        "expected_value": value,
                        "structure": {"metadata_key": key},
                        "locator": {"scheme": "source_order", "unit_id": "original-image"},
                    }
                    for ordinal, (key, value) in enumerate(properties.items())
                ],
            }
        )
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": f"hand-checked-image-properties-{name}",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": evaluation,
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": IMAGE_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-09T00:00:00Z",
        },
        "units": units,
    }
    return data, source, reference


def metadata_reply(runner, case, values=None, *, width=12, height=8):
    if values is None:
        values = {"format": "PNG", "width": 12, "height": 8, "mode": "RGBA", "frame_count": 1}
    block = ParseBlock(
        block_id="adapter-block-0",
        kind="image_metadata",
        value=values,
        locator=Locator(
            kind="whole_image",
            coordinates={
                "pixel_width": width,
                "pixel_height": height,
                "origin": "top_left",
            },
        ),
        source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
        warnings=(VISUAL_WARNING,),
    )
    ledger = CompletenessLedger(
        unit_name="image_visual_content",
        expected=1,
        attempted=1,
        completed=0,
        skipped=1,
        failed=0,
        reasons=("ocr_or_vision_adapter_not_enabled",),
        verifiable=True,
    )
    return runner.WorkerReply(
        Detection(family="image", subtype=case[1]["subtype"], confidence=1, supported=True),
        AdapterOutput(
            blocks=(block,),
            completeness=(ledger,),
            status=ProcessingState.PARTIAL,
            warnings=(VISUAL_WARNING,),
        ),
        DocumentAdapter.name,
        DocumentAdapter.version,
    )


def install_reply(runner, monkeypatch, case, reply):
    def worker(data, *, filename, media_type, limits):
        assert data is case[0]
        assert filename == f"fixture.{case[1]['subtype']}" and media_type == case[1]["media_type"]
        assert isinstance(limits, ParserLimits)
        return reply, None

    monkeypatch.setattr(runner, "_verify_worker_pillow", lambda: None)
    monkeypatch.setattr(runner, "run_baseline_fixture_worker", worker)


@WINDOWS
@pytest.mark.parametrize("name", [name for name, label in LABELS.items() if label.mode is not None])
def test_live_metadata_round_trips_with_pinned_pillow(runner, name):
    assert version("Pillow") == "13.0.0"
    case = image_case(name)
    result = runner.run_image_fixture(*case)
    assert result.failure is None, result.failure
    assert result.score.expected_status == result.score.observed_status == "metadata"
    assert result.score.reference_properties == 5 and result.score.field_counts == {"exact": 5}
    assert result.score.exact_unit_fraction == 1 and result.score.publishable is False
    assert result.score.locator_matches_reference is True
    assert result.reply.output.status == ProcessingState.PARTIAL
    assert result.reply.output.warnings == (VISUAL_WARNING,)
    (block,) = result.reply.output.blocks
    assert block.value["width"] == 12 and block.value["height"] == 8
    assert block.value["frame_count"] == LABELS[name].frame_count
    assert block.kind == "image_metadata" and block.text is None
    assert result.source_sha256 == block.source_digest.value == LABELS[name].sha256


@WINDOWS
def test_live_png_signature_wins_over_pdf_filename(runner):
    result = runner.run_image_fixture(*image_case(), filename="fixture.pdf")
    assert result.failure is None and result.score.exact_unit_fraction == 1
    assert result.reply.detection.subtype == "png"
    assert "filename_extension_conflicts_with_detected_content" in result.reply.detection.warnings


@WINDOWS
def test_live_svg_preserves_source_without_raster_credit(runner):
    case = image_case("plain.svg")
    result = runner.run_image_fixture(*case)
    assert result.failure is None and result.source_sha256 == case[1]["sha256"]
    assert result.score.observed_status == result.score.expected_status == "source_only"
    assert not result.reply.output.blocks and not result.reply.output.completeness
    assert result.reply.output.warnings == (SVG_WARNING,)
    assert result.score.reference_properties == 0 and result.score.exact_unit_fraction is None


@WINDOWS
def test_live_detected_but_unreadable_png_reports_worker_failure(runner):
    result = runner.run_image_fixture(*image_case("malformed.png"))
    assert (
        result.failure.category == "worker_error"
        and "parser_worker_failed" in result.failure.detail
    )
    assert result.score.observed_status == result.score.expected_status == "failed"
    assert result.reply is None and result.score.exact_unit_fraction is None


@WINDOWS
@pytest.mark.parametrize(
    ("name", "pixels", "frames", "status", "warning"),
    [
        ("alpha.png", 96, 1, "metadata", VISUAL_WARNING),
        ("alpha.png", 95, 1, "pixel_cap", PIXEL_CAP),
        ("two-frames.gif", 96, 2, "metadata", VISUAL_WARNING),
        ("two-frames.gif", 96, 1, "frame_cap", FRAME_CAP),
        ("two-frames.gif", 95, 1, "pixel_cap", PIXEL_CAP),
    ],
)
def test_live_pixel_and_frame_limit_boundaries(runner, name, pixels, frames, status, warning):
    result = runner.run_image_fixture(
        *image_case(name), limits=ParserLimits(max_image_pixels=pixels, max_frames=frames)
    )
    assert result.failure is None, result.failure
    assert result.reply.output.warnings == (warning,)
    assert result.score.observed_status == status and result.score.reference_properties == 5
    assert result.score.exact_unit_fraction == (1 if status == "metadata" else None)
    assert bool(result.reply.output.blocks) == (status == "metadata")


@WINDOWS
def test_live_byte_cap_counts_omitted_block_and_wire_limit_has_no_score(runner):
    case = image_case()
    capped = runner.run_image_fixture(*case, limits=ParserLimits(max_output_bytes=800))
    assert capped.failure is None, capped.failure
    assert capped.score.observed_status == "output_cap" and not capped.reply.output.blocks
    assert capped.reply.output.warnings == (OUTPUT_CAP,)
    assert capped.score.field_counts == {"missing": 5} and capped.score.exact_unit_fraction == 0
    assert capped.score.locator_matches_reference is None
    too_small = runner.run_image_fixture(*case, limits=ParserLimits(max_output_bytes=512))
    assert too_small.failure.category == "worker_error"
    assert "normalized_output_exceeded_limit" in too_small.failure.detail
    assert too_small.score.observed_status == "failed" and too_small.reply is None
    assert too_small.score.reference_properties == 5 and too_small.score.exact_unit_fraction is None


@WINDOWS
def test_real_image_timeout_reaps_worker_frees_both_slots_and_retries(runner, monkeypatch):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch_real = isolated.create_worker_process
    exits = []

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def close(self):
            try:
                exits.append(self.worker.exit_code() if self.worker.wait(0) else None)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(launch_real(**kwargs))

    case = image_case()
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        result = runner.run_image_fixture(*case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == "timeout" and result.failure.deadline_phase == "exchange"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert result.reply is None and result.score.observed_status == "timeout"
    assert result.score.reference_properties == 5 and result.score.exact_unit_fraction is None
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_image_fixture(*case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.exact_unit_fraction == 1


@pytest.mark.parametrize(
    ("fault", "counts", "score"),
    [
        ("height", {"exact": 4, "changed": 1}, 4 / 5),
        ("missing_mode", {"exact": 4, "missing": 1}, 4 / 5),
        ("missing_height", {"exact": 4, "missing": 1}, 4 / 5),
        ("extra", {"exact": 5, "extra": 1}, 5 / 6),
    ],
)
def test_hand_checked_exact_changed_missing_and_extra(runner, monkeypatch, fault, counts, score):
    case = image_case()
    values = {"format": "PNG", "width": 12, "height": 8, "mode": "RGBA", "frame_count": 1}
    if fault == "height":
        values["height"] = 7
    elif fault == "extra":
        values["sample_bits"] = 8
    else:
        del values[fault.removeprefix("missing_")]
    reply = metadata_reply(runner, case, values, height=7 if fault == "height" else 8)
    install_reply(runner, monkeypatch, case, reply)
    result = runner.run_image_fixture(*case)
    assert result.failure is None and result.score.observed_status == "metadata"
    assert result.score.reference_properties == 5
    assert result.score.field_counts == counts and result.score.exact_unit_fraction == score
    assert result.score.locator_matches_reference is (fault != "height")


def test_coherent_cap_receipt_lacks_credibility_at_default_budget(runner, monkeypatch):
    case = image_case()
    reply = metadata_reply(runner, case)
    ledger = CompletenessLedger(
        unit_name="adapter_output_blocks",
        expected=None,
        attempted=1,
        completed=0,
        skipped=1,
        failed=0,
        reasons=(OUTPUT_CAP,),
        verifiable=False,
    )
    reply = reply._replace(
        output=AdapterOutput(
            status=ProcessingState.PARTIAL,
            warnings=(OUTPUT_CAP,),
            completeness=(ledger,),
        )
    )
    install_reply(runner, monkeypatch, case, reply)
    result = runner.run_image_fixture(*case)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert (
        result.score.exact_unit_fraction is None and result.score.locator_matches_reference is None
    )


@pytest.mark.parametrize("installed", [(), ("12.3.0",), ("13.0.0", "13.0.0")])
def test_missing_drifted_or_ambiguous_worker_pillow_stops_before_launch(
    runner, monkeypatch, installed
):
    site_packages = Path("baseline-worker-packages")

    def resolve(runtime_id):
        assert runtime_id == BASELINE_RUNTIME_ID
        return SimpleNamespace(site_packages=site_packages)

    def installed_distributions(*, path):
        assert path == [str(site_packages)]
        return [SimpleNamespace(version=value, metadata={"Name": "Pillow"}) for value in installed]

    monkeypatch.setattr(runner, "_resolve_worker_runtime", resolve)
    monkeypatch.setattr(runner, "distributions", installed_distributions)
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    result = runner.run_image_fixture(*image_case())
    assert result.failure.category == "worker_error"
    assert result.score.observed_status == "deployment_ineligible"
    assert result.score.reference_properties == 5 and result.score.exact_unit_fraction is None


@pytest.mark.parametrize(
    "fault",
    [
        "identity",
        "support",
        "visual_status",
        "visual_ledger",
        "extra_block",
        "digest",
        "locator",
        "malformed_width",
        "boolean_frames",
        "nested_extra",
        "false_cap",
        "text",
        "selector_version",
    ],
)
def test_untrusted_replies_keep_reference_counts_without_credit(runner, monkeypatch, fault):
    case = image_case()
    reply = metadata_reply(runner, case)
    (block,) = reply.output.blocks
    if fault == "identity":
        reply = reply._replace(adapter_version="unknown")
    elif fault == "support":
        reply = reply._replace(detection=reply.detection.model_copy(update={"supported": False}))
    elif fault == "false_cap":
        reply = reply._replace(output=reply.output.model_copy(update={"warnings": (OUTPUT_CAP,)}))
    elif fault == "visual_status":
        reply = reply._replace(
            output=reply.output.model_copy(update={"status": ProcessingState.COMPLETE})
        )
    elif fault == "visual_ledger":
        reply = reply._replace(output=reply.output.model_copy(update={"completeness": ()}))
    elif fault == "extra_block":
        reply = reply._replace(output=reply.output.model_copy(update={"blocks": (block, block)}))
    else:
        updates = {
            "digest": {"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)},
            "locator": {
                "locator": Locator(
                    kind="whole_image",
                    coordinates={
                        "pixel_width": 12,
                        "pixel_height": 9,
                        "origin": "top_left",
                    },
                )
            },
            "malformed_width": {"value": {**block.value, "width": "12"}},
            "boolean_frames": {"value": {**block.value, "frame_count": True}},
            "nested_extra": {"value": {**block.value, "unexpected": {"nested": True}}},
            "text": {"text": "unsupported visual text"},
            "selector_version": {"selector_version": "unknown"},
        }
        block = block.model_copy(update=updates[fault])
        reply = reply._replace(output=reply.output.model_copy(update={"blocks": (block,)}))
    install_reply(runner, monkeypatch, case, reply)
    result = runner.run_image_fixture(*case)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.score.reference_properties == 5 and result.score.exact_unit_fraction is None


@pytest.mark.parametrize(
    "fault",
    ["wrong_bytes", "draft", "missing_key", "duplicate_key", "orphan_locator", "unit_locator"],
)
def test_untrusted_reference_fails_before_worker_launch(runner, monkeypatch, fault):
    data, source, reference = image_case()
    segments = reference["units"][0]["segments"]
    if fault == "wrong_bytes":
        data = bytes([data[0] ^ 1]) + data[1:]
    elif fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "missing_key":
        segments.pop()
    elif fault == "duplicate_key":
        segments[1]["structure"]["metadata_key"] = "format"
    elif fault == "orphan_locator":
        segments[0]["locator"]["unit_id"] = "some-other-image"
    else:
        reference["units"][0]["locator"] = {"scheme": "source_order", "unit_id": "some-other-image"}
    monkeypatch.setattr(
        runner, "run_baseline_fixture_worker", lambda *a, **kw: pytest.fail("worker launched")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_image_fixture(data, source, reference)


def test_wrong_worker_route_cannot_earn_metadata_credit(runner, monkeypatch):
    case = image_case()
    reply = metadata_reply(runner, case)
    reply = reply._replace(detection=reply.detection.model_copy(update={"subtype": "jpeg"}))
    install_reply(runner, monkeypatch, case, reply)
    result = runner.run_image_fixture(*case)
    assert result.score.observed_status == "other_route"
    assert result.score.reference_properties == 5 and result.score.exact_unit_fraction is None
