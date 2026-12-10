"""Run saved HTML through the isolated Windows baseline worker."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_baseline_fixture_worker
from score_m6_html_fixture import (
    HTML_MEDIA_TYPE,
    HtmlFixtureScore,
    HtmlSnapshot,
    PreparedHtmlFixture,
    prepare_html_fixture,
    score_html_observation,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing.deterministic import DeterministicAdapter
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import OutputBudget, ParserOutputBudgetExceeded
from memory_service.core.parsing.worker import _PROTOCOL, _encode_json_bounded, _OutputLimitExceeded

_CAP = "adapter_output_byte_limit_reached"
_COARSE = "locator_coarse:html_text_transform"
_COMPLETE_LEDGER = CompletenessLedger(
    unit_name="html_document",
    expected=1,
    attempted=1,
    completed=1,
    skipped=0,
    failed=0,
    verifiable=True,
)
_CAP_LEDGER = CompletenessLedger(
    unit_name="adapter_output_blocks",
    expected=None,
    attempted=1,
    completed=0,
    skipped=1,
    failed=0,
    reasons=(_CAP,),
    verifiable=False,
)


@dataclass(frozen=True)
class HtmlFixtureRun:
    source_sha256: str
    limits: ParserLimits
    score: HtmlFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None


def _locator(size: int) -> Locator:
    return Locator(
        kind="whole_source",
        coordinates={"byte_start": 0, "byte_end": size},
        original_label="whole HTML source; transformed text maps to document only",
    )


def _can_hit_output_cap(fixture: PreparedHtmlFixture, limits: ParserLimits) -> bool:
    # Bound each joined text copy by the source characters and inserted separators.
    # NUL encodes as six wire bytes, the largest per-character JSON cost in the worker.
    title = "\0" * fixture.character_count
    text = "\0" * (2 * fixture.character_count)
    upper_bound = ParseBlock(
        block_id="adapter-block-0",
        kind="html_visible_text",
        text=text,
        value={"title": title, "visible_text": text},
        locator=_locator(fixture.source_size),
        source_digest=ContentDigest(algorithm="sha256", value=fixture.source_sha256),
        run_id="m6-isolated-worker",
        selector_version="m6-locator.v1",
        warnings=(_COARSE,),
    )
    try:
        OutputBudget(limits.max_output_bytes).reserve_block(upper_bound.model_dump())
    except ParserOutputBudgetExceeded:
        return True
    return False


def _score_reply(
    reply: WorkerReply, fixture: PreparedHtmlFixture, limits: ParserLimits
) -> HtmlFixtureScore:
    detection, output, name, version = reply
    if fixture.source_size > limits.max_input_bytes:
        raise ValidationError("Saved HTML reply contradicts the input byte limit")
    if (detection.family, detection.subtype) != (InputFamily.WEB_EMAIL, "html"):
        return score_html_observation(fixture, "other_route")
    if not detection.supported or (name, version) != (
        DeterministicAdapter.name,
        DeterministicAdapter.version,
    ):
        raise ValidationError("Saved HTML reply has an unexpected parser identity")
    if fixture.character_count > limits.max_text_characters:
        raise ValidationError("Saved HTML reply contradicts the text character limit")
    try:
        _encode_json_bounded(
            {
                "protocol": _PROTOCOL,
                "detection": detection,
                "adapter_name": name,
                "adapter_version": version,
                "output": output,
            },
            limits.max_output_bytes,
        )
    except _OutputLimitExceeded as error:
        raise ValidationError("Saved HTML reply cannot fit the wire response limit") from error
    if output.warnings == (_CAP,):
        if (
            output.status != ProcessingState.PARTIAL
            or output.blocks
            or output.completeness != (_CAP_LEDGER,)
            or not _can_hit_output_cap(fixture, limits)
        ):
            raise ValidationError("Saved HTML cap lacks a credible one-block receipt")
        return score_html_observation(fixture, "output_cap")
    if (
        output.status != ProcessingState.COMPLETE
        or output.warnings
        or output.completeness != (_COMPLETE_LEDGER,)
        or len(output.blocks) != 1
    ):
        raise ValidationError("Saved HTML needs one complete document block or a verified cap")
    (block,) = output.blocks
    if (
        block.block_id != "adapter-block-0"
        or block.kind != "html_visible_text"
        or block.run_id != "m6-isolated-worker"
        or block.selector_version != "m6-locator.v1"
        or block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
        or block.warnings != (_COARSE,)
        or block.locator != _locator(fixture.source_size)
        or type(block.locator.coordinates["byte_start"]) is not int
        or type(block.locator.coordinates["byte_end"]) is not int
    ):
        raise ValidationError(
            "Saved HTML block contradicts its source identity or whole-document locator"
        )
    value = block.value
    if (
        not isinstance(value, dict)
        or value.keys() != {"title", "visible_text"}
        or block.text is None
        or block.text != value["visible_text"]
        or (value["title"] is not None and type(value["title"]) is not str)
    ):
        raise ValidationError("Saved HTML block has conflicting or unsupported content fields")
    return score_html_observation(fixture, "complete", HtmlSnapshot(value["title"], block.text))


def run_html_fixture(
    data: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> HtmlFixtureRun:
    fixture = prepare_html_fixture(data, source, reference)
    limits = limits if limits is not None else ParserLimits()
    reply, failure = run_baseline_fixture_worker(
        data,
        filename="fixture.html",
        media_type=HTML_MEDIA_TYPE,
        limits=limits,
    )
    if failure is None:
        assert reply is not None
        try:
            score = _score_reply(reply, fixture, limits)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return HtmlFixtureRun(fixture.source_sha256, limits, score, reply)
    if failure.category in {"timeout", "capacity", "invalid_reply"}:
        status = failure.category
    elif failure.detail == "isolated parser failed: normalized_output_exceeded_limit":
        status = "wire_failure"
    else:
        status = "failed"
    return HtmlFixtureRun(
        fixture.source_sha256,
        limits,
        score_html_observation(fixture, status),
        reply,
        failure,
    )
