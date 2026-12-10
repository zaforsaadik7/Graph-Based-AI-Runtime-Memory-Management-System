"""Run image metadata controls through the isolated Windows baseline parser."""

from __future__ import annotations

from dataclasses import dataclass
from importlib.metadata import distributions
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_image_fixture import (
    ImageFixtureScore,
    ImageObservation,
    PreparedImageFixture,
    prepare_image_fixture,
    score_prepared_image_fixture,
    validate_image_properties,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.isolated import ParserWorkerError, _resolve_worker_runtime
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

_PILLOW_VERSION = "13.0.0"
_VISUAL_WARNING = "image_text_and_visual_semantics_not_parsed"
_SVG_WARNING = "svg_vector_content_preserved_but_not_rendered_or_ocr_parsed"
_PIXEL_WARNING = "image_pixel_limit_exceeded"
_FRAME_WARNING = "image_frame_limit_exceeded"
_OUTPUT_WARNING = "adapter_output_byte_limit_reached"
_VISUAL_LEDGER = CompletenessLedger(
    unit_name="image_visual_content",
    expected=1,
    attempted=1,
    completed=0,
    skipped=1,
    failed=0,
    reasons=("ocr_or_vision_adapter_not_enabled",),
    verifiable=True,
)
_OUTPUT_LEDGER = CompletenessLedger(
    unit_name="adapter_output_blocks",
    expected=None,
    attempted=1,
    completed=0,
    skipped=1,
    failed=0,
    reasons=(_OUTPUT_WARNING,),
    verifiable=False,
)


@dataclass(frozen=True)
class ImageFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: ImageFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _empty_diagnostic(output: AdapterOutput, warning: str) -> bool:
    return not output.blocks and not output.completeness and output.warnings == (warning,)


def _verify_worker_pillow() -> None:
    runtime = _resolve_worker_runtime(BASELINE_RUNTIME_ID)
    installed = [
        package.version
        for package in distributions(path=[str(runtime.site_packages)])
        if (package.metadata.get("Name") or "").lower() == "pillow"
    ]
    if installed != [_PILLOW_VERSION]:
        raise ValidationError(
            "The baseline worker environment must contain the pinned Pillow release"
        )


def _can_hit_output_cap(fixture: PreparedImageFixture, limits: ParserLimits) -> bool:
    # If even a conservative upper bound fits, the adapter cannot have lost its sole
    # metadata block to the incremental reservation. The wire frame has its own limit.
    dimension = limits.max_image_pixels
    upper_bound = ParseBlock(
        block_id="adapter-block-0",
        kind="image_metadata",
        value={
            "format": "JPEG",
            "width": dimension,
            "height": dimension,
            "mode": "\U0001f600" * 32,
            "frame_count": limits.max_frames,
        },
        locator=Locator(
            kind="whole_image",
            coordinates={"pixel_width": dimension, "pixel_height": dimension, "origin": "top_left"},
            original_label="image metadata; OCR/visual interpretation not enabled",
        ),
        source_digest=ContentDigest(algorithm="sha256", value=fixture.source_sha256),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
        warnings=(_VISUAL_WARNING,),
    )
    try:
        OutputBudget(limits.max_output_bytes).reserve_block(upper_bound.model_dump())
    except ParserOutputBudgetExceeded:
        return True
    return False


def _read_metadata(
    output: AdapterOutput, fixture: PreparedImageFixture, limits: ParserLimits
) -> ImageObservation:
    if (
        len(output.blocks) != 1
        or output.warnings != (_VISUAL_WARNING,)
        or output.completeness != (_VISUAL_LEDGER,)
    ):
        raise ValidationError("Image response needs one metadata block and the visual-skip receipt")
    (block,) = output.blocks
    if (
        block.block_id != "adapter-block-0"
        or block.kind != "image_metadata"
        or block.text is not None
        or block.warnings != (_VISUAL_WARNING,)
        or block.selector_version != "m6-locator.v1"
        or block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
    ):
        raise ValidationError("Image metadata block lacks valid source or adapter evidence")
    values = block.value
    validate_image_properties(values)
    coords = block.locator.coordinates
    if (
        block.locator.kind != "whole_image"
        or coords.keys() != {"pixel_width", "pixel_height", "origin"}
        or coords["origin"] != "top_left"
        or type(coords["pixel_width"]) is not int
        or type(coords["pixel_height"]) is not int
        or not 0 < coords["pixel_width"] * coords["pixel_height"] <= limits.max_image_pixels
        or coords["pixel_width"] < 1
        or coords["pixel_height"] < 1
        or ("width" in values and values["width"] != coords["pixel_width"])
        or ("height" in values and values["height"] != coords["pixel_height"])
        or ("frame_count" in values and values["frame_count"] > limits.max_frames)
    ):
        raise ValidationError("Image metadata contradicts its locator or the applied limits")
    return ImageObservation("metadata", values, (coords["pixel_width"], coords["pixel_height"]))


def _observe_reply(
    reply: WorkerReply, fixture: PreparedImageFixture, limits: ParserLimits
) -> ImageObservation:
    detection, output, name, version = reply
    if (detection.family, detection.subtype) != (InputFamily.IMAGE, fixture.subtype):
        return ImageObservation("other_route")
    if not detection.supported or (name, version) != (
        DocumentAdapter.name,
        DocumentAdapter.version,
    ):
        raise ValidationError("Unexpected identity for the isolated image adapter")
    if output.status != ProcessingState.PARTIAL:
        raise ValidationError("The image adapter must account for skipped visual interpretation")
    if fixture.subtype == "svg":
        if _empty_diagnostic(output, _SVG_WARNING):
            return ImageObservation("source_only")
        raise ValidationError("SVG source-only response cannot claim raster evidence")
    expected = dict(fixture.expected_properties)
    if not expected:
        raise ValidationError("A malformed raster returned unexpected adapter evidence")

    # The worker checks the image dimensions before looking at its frame count.
    if expected["width"] * expected["height"] > limits.max_image_pixels:
        if _empty_diagnostic(output, _PIXEL_WARNING):
            return ImageObservation("pixel_cap")
        raise ValidationError("Image response does not honor the applied pixel limit")
    if expected["frame_count"] > limits.max_frames:
        if _empty_diagnostic(output, _FRAME_WARNING):
            return ImageObservation("frame_cap")
        raise ValidationError("Image response does not honor the applied frame limit")
    if output.warnings == (_OUTPUT_WARNING,):
        if (
            output.completeness == (_OUTPUT_LEDGER,)
            and not output.blocks
            and _can_hit_output_cap(fixture, limits)
        ):
            return ImageObservation("output_cap")
        raise ValidationError("Image output cap must account for its single omitted block")
    return _read_metadata(output, fixture, limits)


def run_image_fixture(
    source_bytes: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
    filename: str | None = None,
) -> ImageFixtureRun:
    fixture = prepare_image_fixture(source_bytes, source, reference)
    limits = limits if limits is not None else ParserLimits()
    try:
        _verify_worker_pillow()
    except (ValidationError, ParserWorkerError, OSError, ValueError) as error:
        score = score_prepared_image_fixture(fixture, ImageObservation("deployment_ineligible"))
        return ImageFixtureRun(
            fixture.source_sha256, limits, score, failure=WorkerFailure("worker_error", str(error))
        )
    reply, failure = run_baseline_fixture_worker(
        source_bytes,
        filename=filename if filename is not None else f"fixture.{fixture.subtype}",
        media_type=fixture.media_type,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        try:
            observation = _observe_reply(reply, fixture, limits)
            score = score_prepared_image_fixture(fixture, observation)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return ImageFixtureRun(fixture.source_sha256, limits, score, reply)
    status = failure.category if failure.category in {"invalid_reply", "timeout"} else "failed"
    score = score_prepared_image_fixture(fixture, ImageObservation(status))
    return ImageFixtureRun(fixture.source_sha256, limits, score, reply, failure)
