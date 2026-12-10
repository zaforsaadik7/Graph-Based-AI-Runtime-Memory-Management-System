"""Run pinned PDF engineering profiles on identical source bytes."""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass
from importlib.metadata import distributions
from typing import Any, Literal

from run_m6_json_fixture import WorkerFailure, WorkerReply, run_fixture_worker
from score_m6_pdf_fixture import (
    PAGE_HEIGHT,
    PAGE_WIDTH,
    PDF_MEDIA_TYPE,
    Fragment,
    PageObservation,
    PageStatus,
    PdfFixtureScore,
    PdfScoringLimit,
    PreparedPdfFixture,
    ScoreStatus,
    prepare_pdf_fixture,
    score_pdf_pages,
)
from validate_m6_reference_dataset import ValidationError

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.docling_adapter import verify_docling_response
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.docvortex_native_adapter import verify_docvortex_response
from memory_service.core.parsing.isolated import ParserWorkerError, _resolve_worker_runtime
from memory_service.core.parsing.models import (
    CompletenessLedger,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.unstructured_adapter import verify_unstructured_response
from memory_service.core.parsing.windows_launcher import (
    BASELINE_RUNTIME_ID,
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
)

Profile = Literal["pdfplumber", "docvortex", "docling", "unstructured"]
_RUNTIMES = {
    "pdfplumber": BASELINE_RUNTIME_ID,
    "docvortex": DOCVORTEX_RUNTIME_ID,
    "docling": DOCLING_RUNTIME_ID,
    "unstructured": UNSTRUCTURED_RUNTIME_ID,
}
_PDF_ROUTE = (InputFamily.PDF, "pdf")
_PAGE_CAP = "page_limit_reached"
_OUTPUT_CAP = "adapter_output_byte_limit_reached"
_NO_TEXT = "pages_without_extractable_text_need_ocr_review"
_DOCLING_NO_TEXT = "pdf_page_without_embedded_text"
_DOCLING_NO_LOCATION = "pdf_word_location_unavailable"
_DOCLING_DECODE_FAILED = "pdf_page_decode_failed"
_UNSTRUCTURED_NO_TEXT = "pdf_page_no_text_returned"
_UNSTRUCTURED_NO_BOX = "pdf_element_location_unavailable"
_BASELINE_PACKAGES = {
    "pdfplumber",
    "pdfminer-six",
    "pillow",
    "pypdfium2",
    "python-docx",
    "python-pptx",
    "openpyxl",
    "charset-normalizer",
    "cryptography",
    "cffi",
    "pycparser",
}


@dataclass(frozen=True)
class PdfFixtureRun:
    profile: Profile
    source_sha256: str
    limits: ParserLimits
    score: PdfFixtureScore
    reply: WorkerReply | None = None
    failure: WorkerFailure | None = None

    @property
    def cap_reasons(self) -> tuple[str, ...]:
        if (
            self.reply is None
            or self.failure is not None
            or self.score.observed_status
            not in {"page_cap", "output_cap", "failed", "evaluator_limit"}
        ):
            return ()
        return tuple(
            reason for reason in self.reply.output.warnings if reason in {_PAGE_CAP, _OUTPUT_CAP}
        )


@dataclass(frozen=True)
class PdfFixturePair:
    pdfplumber: PdfFixtureRun
    docvortex: PdfFixtureRun

    @property
    def comparable(self) -> bool:
        return _default_comparable((self.pdfplumber, self.docvortex))


@dataclass(frozen=True)
class PdfFixtureComparison:
    runs: tuple[PdfFixtureRun, ...]

    @property
    def comparable(self) -> bool:
        return _default_comparable(self.runs)


def _default_comparable(runs: tuple[PdfFixtureRun, ...]) -> bool:
    return len(runs) >= 2 and all(
        result.limits == ParserLimits()
        and result.score.observed_status in {"complete", "partial"}
        and bool(result.score.reference_characters)
        for result in runs
    )


def _unavailable(
    fixture: PreparedPdfFixture, status: ScoreStatus, *, evaluator_issue: str | None = None
) -> PdfFixtureScore:
    return PdfFixtureScore(
        status,
        fixture.eligible_pages,
        fixture.reference_characters,
        evaluator_issue=evaluator_issue,
    )


def _verify_baseline_profile() -> None:
    runtime = _resolve_worker_runtime(BASELINE_RUNTIME_ID)
    lock = tomllib.loads((runtime.source_root.parent / "uv.lock").read_text(encoding="utf-8"))
    expected: dict[str, list[str]] = {name: [] for name in _BASELINE_PACKAGES}
    for package in lock["package"]:
        if package["name"] in expected:
            expected[package["name"]].append(package["version"])
    installed: dict[str, list[str]] = {name: [] for name in _BASELINE_PACKAGES}
    for distribution in distributions(path=[str(runtime.site_packages)]):
        name = re.sub(r"[-_.]+", "-", distribution.metadata.get("Name", "")).lower()
        if name in installed:
            installed[name].append(distribution.version)
    if (
        expected["pdfplumber"] != ["0.11.11"]
        or any(len(versions) != 1 for versions in expected.values())
        or installed != expected
    ):
        raise ValidationError(
            "The approved Windows baseline does not match the pinned PDF package versions"
        )


def _baseline_word(
    block: ParseBlock, fixture: PreparedPdfFixture, prefix: int, index: int
) -> tuple[int, int, Fragment]:
    coords = block.locator.coordinates
    if (
        block.block_id != f"adapter-block-{index}"
        or block.kind != "pdf_word"
        or not block.text
        or not block.text.strip()
        or block.value is not None
        or block.warnings
        or block.locator.kind != "pdf_page_region"
        or block.source_digest.algorithm != "sha256"
        or block.source_digest.value != fixture.source_sha256
        or coords.keys()
        != {
            "page_index",
            "page_number_one_based",
            "bbox_points_top_left",
            "page_width_points",
            "page_height_points",
            "word_index",
            "coordinate_frame",
        }
        or coords["coordinate_frame"] != "pdfplumber page points; top-left origin"
        or coords["page_width_points"] != PAGE_WIDTH
        or coords["page_height_points"] != PAGE_HEIGHT
    ):
        raise ValidationError("pdfplumber word lacks valid source, frame, or text evidence")
    page, number, word = (
        coords[key] for key in ("page_index", "page_number_one_based", "word_index")
    )
    box = coords["bbox_points_top_left"]
    if (
        type(page) is not int
        or not 0 <= page < prefix
        or type(number) is not int
        or number != page + 1
        or type(word) is not int
        or word < 0
        or not isinstance(box, (tuple, list))
        or len(box) != 4
        or any(type(value) not in {float, int} or not math.isfinite(value) for value in box)
        or not (0 <= box[0] < box[2] <= PAGE_WIDTH and 0 <= box[1] < box[3] <= PAGE_HEIGHT)
    ):
        raise ValidationError("pdfplumber word claims an invalid page, index, or bounding box")
    return page, word, Fragment(block.text, "word_box")


def _score_baseline(
    reply: WorkerReply, fixture: PreparedPdfFixture, limits: ParserLimits
) -> PdfFixtureScore:
    output = reply.output
    if (reply.adapter_name, reply.adapter_version) != (
        DocumentAdapter.name,
        DocumentAdapter.version,
    ):
        raise ValidationError("Unexpected baseline PDF adapter identity")
    if (
        not output.blocks
        and not output.completeness
        and output.status == ProcessingState.PARTIAL
        and output.warnings == ("encrypted_pdf_requires_password",)
    ):
        return _unavailable(fixture, "failed")
    total = len(fixture.pages)
    admitted = min(total, limits.max_pages)
    pages: list[list[Fragment]] = [[] for _ in fixture.pages]
    previous = -1
    for index, block in enumerate(output.blocks):
        page, word, fragment = _baseline_word(block, fixture, admitted, index)
        if page < previous or word != len(pages[page]):
            raise ValidationError(
                "pdfplumber words must follow page order and consecutive word indices"
            )
        pages[page].append(fragment)
        previous = page
    if output.warnings == (_OUTPUT_CAP,):
        count = len(output.blocks)
        ledger = CompletenessLedger(
            unit_name="adapter_output_blocks",
            expected=None,
            attempted=count + 1,
            completed=count,
            skipped=1,
            failed=0,
            reasons=(_OUTPUT_CAP,),
            verifiable=False,
        )
        if output.status != ProcessingState.PARTIAL or output.completeness != (ledger,):
            raise ValidationError("pdfplumber output cap lacks the canonical receipt")
        if not count and not any(page.text for page in fixture.pages[:admitted]):
            raise ValidationError(
                "pdfplumber claimed a word cap on an entirely blank admitted prefix"
            )
        return score_pdf_pages(
            fixture,
            "output_cap",
            tuple(
                PageObservation(tuple(page), None if index < admitted else "skipped")
                for index, page in enumerate(pages)
            ),
        )
    complete = sum(bool(page) for page in pages)
    reasons = ((_PAGE_CAP,) if total > admitted else ()) + (
        (_NO_TEXT,) if complete < admitted else ()
    )
    ledger = CompletenessLedger(
        unit_name="pdf_pages",
        expected=total,
        attempted=admitted,
        completed=complete,
        skipped=total - admitted,
        failed=admitted - complete,
        reasons=reasons,
        verifiable=True,
    )
    if (
        output.status != (ProcessingState.PARTIAL if reasons else ProcessingState.COMPLETE)
        or output.warnings != reasons
        or output.completeness != (ledger,)
    ):
        raise ValidationError("pdfplumber page ledger disagrees with its word inventory")
    status = "page_cap" if total > admitted else "partial" if reasons else "complete"
    return score_pdf_pages(
        fixture,
        status,
        tuple(
            PageObservation(
                tuple(page), "text" if page else "no_text" if index < admitted else "skipped"
            )
            for index, page in enumerate(pages)
        ),
    )


def _score_docvortex(
    data: bytes, reply: WorkerReply, fixture: PreparedPdfFixture, limits: ParserLimits
) -> PdfFixtureScore:
    # The supervisor validates native evidence before returning it. Check the same contract
    # here so stored or hand-constructed replies must also pass before content scoring.
    try:
        verify_docvortex_response(data, *reply, limits)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    output = reply.output
    if not output.completeness:
        return _unavailable(fixture, "failed")
    evidence = output.completeness[0]
    if evidence.expected != len(fixture.pages):
        raise ValidationError("DocVortex page total disagrees with the authored inventory")
    pages: list[list[Fragment]] = [[] for _ in fixture.pages]
    statuses = {index: "skipped" for index in range(evidence.attempted, len(fixture.pages))}
    for block in output.blocks:
        coords = block.locator.coordinates
        page = coords["page_index"]
        if block.kind == "pdf_page_status":
            status = block.value["status"]
            if status == "blank" and fixture.pages[page].text:
                raise ValidationError("DocVortex blank status contradicts the authored page text")
            statuses[page] = status
            continue
        if block.locator.kind == "pdf_page_region":
            if (coords["page_width_user_units"], coords["page_height_user_units"]) != (
                PAGE_WIDTH,
                PAGE_HEIGHT,
            ):
                raise ValidationError("DocVortex display size disagrees with the authored page")
            pages[page].append(Fragment(block.text, "element_box"))
        else:
            pages[page].append(Fragment(block.text, "page_only"))
    status = (
        "page_cap"
        if _PAGE_CAP in output.warnings
        else "output_cap"
        if _OUTPUT_CAP in output.warnings
        else "partial"
        if output.warnings
        else "complete"
    )
    return score_pdf_pages(
        fixture,
        status,
        tuple(
            PageObservation(tuple(page), statuses.get(index)) for index, page in enumerate(pages)
        ),
    )


def _score_docling(
    data: bytes, reply: WorkerReply, fixture: PreparedPdfFixture, limits: ParserLimits
) -> PdfFixtureScore:
    # Reuse the worker contract for both live and replayed evidence.
    try:
        verify_docling_response(data, *reply, limits)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    output = reply.output
    if not output.completeness:
        return _unavailable(fixture, "failed")
    (ledger,) = output.completeness
    if ledger.expected != len(fixture.pages):
        raise ValidationError("Docling page total disagrees with the authored inventory")

    pages: list[list[Fragment]] = [[] for _ in fixture.pages]
    issues: dict[int, str] = {}
    for index, block in enumerate(output.blocks):
        coords = block.locator.coordinates
        page = coords["page_index"]
        if block.block_id != f"adapter-block-{index}" or block.warnings:
            raise ValidationError("Docling block has an unexpected ID or block-level warning")
        if block.kind == "pdf_page_status":
            if coords.keys() != {"page_index", "page_number_one_based"} or block.value.keys() != {
                "status"
            }:
                raise ValidationError("Docling page diagnosis has an unexpected payload")
            issues[page] = block.value["status"]
        else:
            if (
                block.value is not None
                or coords.keys()
                != {
                    "page_index",
                    "page_number_one_based",
                    "word_index",
                    "coordinate_frame",
                    "bbox_user_units_top_left",
                    "page_width_user_units",
                    "page_height_user_units",
                }
                or (coords["page_width_user_units"], coords["page_height_user_units"])
                != (PAGE_WIDTH, PAGE_HEIGHT)
            ):
                raise ValidationError(
                    "Docling word frame or payload disagrees with the authored profile"
                )
            pages[page].append(Fragment(block.text, "word_box"))

    stopped = _OUTPUT_CAP in output.warnings
    interrupted = ledger.attempted - 1 if stopped else None
    if interrupted is not None and interrupted in issues:
        raise ValidationError("Docling interrupted page cannot have a closing diagnosis")
    finished = ledger.attempted - int(stopped)
    if any(not pages[index] and index not in issues for index in range(finished)):
        raise ValidationError("Docling omitted evidence for a page before the output cutoff")
    page_reasons = tuple(dict.fromkeys(issues.values()))
    extra_reasons = tuple(
        reason
        for reason in output.warnings
        if reason not in (*page_reasons, _OUTPUT_CAP, _PAGE_CAP)
    )
    if extra_reasons and (
        interrupted is None
        or len(extra_reasons) != 1
        or (pages[interrupted] and extra_reasons != (_DOCLING_NO_LOCATION,))
    ):
        raise ValidationError("Docling reported page warnings without matching page evidence")
    expected_reasons = (*page_reasons, *extra_reasons)
    if stopped:
        expected_reasons += (_OUTPUT_CAP,)
    if ledger.expected > limits.max_pages:
        expected_reasons += (_PAGE_CAP,)
    if output.warnings != expected_reasons:
        raise ValidationError("Docling page and limit warnings contradict the source prefix")

    if interrupted is not None and extra_reasons:
        issues[interrupted] = extra_reasons[0]

    if len(issues) == ledger.attempted and all(
        issue == _DOCLING_DECODE_FAILED for issue in issues.values()
    ):
        return _unavailable(fixture, "failed")

    observations = []
    for index, fragments in enumerate(pages):
        issue = issues.get(index)
        page_status: PageStatus | None
        if index == interrupted:
            page_status = None
        elif index >= ledger.attempted:
            page_status = "skipped"
        elif issue == _DOCLING_NO_TEXT:
            page_status = "no_text" if fixture.pages[index].text else "blank"
        else:
            page_status = "partial" if issue else "text"
        observations.append(PageObservation(tuple(fragments), page_status, issue))
    status = (
        "output_cap"
        if stopped
        else "page_cap"
        if _PAGE_CAP in output.warnings
        else "partial"
        if output.warnings
        else "complete"
    )
    return score_pdf_pages(fixture, status, tuple(observations))


def _score_unstructured(
    data: bytes, reply: WorkerReply, fixture: PreparedPdfFixture, limits: ParserLimits
) -> PdfFixtureScore:
    try:
        verify_unstructured_response(data, *reply, limits)
    except ValueError as error:
        raise ValidationError(str(error)) from error
    output = reply.output
    if not output.completeness:
        return _unavailable(fixture, "failed")
    evidence, _partitioned = output.completeness
    if evidence.expected != len(fixture.pages):
        raise ValidationError("Unstructured page total disagrees with the authored inventory")

    pages: list[list[Fragment]] = [[] for _ in fixture.pages]
    issues: dict[int, str] = {}
    for index, block in enumerate(output.blocks):
        if block.block_id != f"adapter-block-{index}" or block.warnings:
            raise ValidationError("Unstructured block has an unexpected ID or block warning")
        coords = block.locator.coordinates
        page = coords["page_index"]
        if block.kind == "pdf_page_status":
            issues[page] = block.value["status"]
        elif block.locator.kind == "pdf_page":
            pages[page].append(Fragment(block.text, "page_only"))
            issues[page] = _UNSTRUCTURED_NO_BOX
        else:
            if coords.keys() != {
                "page_index",
                "page_number_one_based",
                "element_index",
                "coordinate_frame",
                "bbox_user_units_top_left",
                "page_width_user_units",
                "page_height_user_units",
            } or (coords["page_width_user_units"], coords["page_height_user_units"]) != (
                PAGE_WIDTH,
                PAGE_HEIGHT,
            ):
                raise ValidationError("Unstructured region disagrees with the authored page frame")
            pages[page].append(Fragment(block.text, "element_box"))

    # The parent verifies the evidence prefix and ledgers. The adapter emits page warnings
    # in first-seen order, followed by the output-cap reason if applicable.
    stopped = _OUTPUT_CAP in output.warnings
    page_cap = _PAGE_CAP in output.warnings
    warnings = tuple(dict.fromkeys(issues.values()))
    if stopped:
        warnings += (_OUTPUT_CAP,)
    if page_cap:
        warnings += (_PAGE_CAP,)
    if output.warnings != warnings:
        raise ValidationError("Unstructured warning order disagrees with the emitted evidence")

    interrupted = evidence.attempted - 1 if stopped else None
    observations = []
    for page, fragments in enumerate(pages):
        issue = issues.get(page)
        page_status: PageStatus | None
        if page >= evidence.attempted:
            page_status = "skipped"
        elif page == interrupted:
            page_status = None
        elif issue == _UNSTRUCTURED_NO_TEXT:
            page_status = "no_text" if fixture.pages[page].text else "blank"
        else:
            page_status = "partial" if issue else "complete"
        observations.append(PageObservation(tuple(fragments), page_status, issue))
    status = (
        "page_cap"
        if page_cap
        else "output_cap"
        if stopped
        else "partial"
        if warnings
        else "complete"
    )
    return score_pdf_pages(fixture, status, tuple(observations))


def _run(
    profile: Profile, data: bytes, fixture: PreparedPdfFixture, limits: ParserLimits
) -> PdfFixtureRun:
    try:
        if profile == "pdfplumber":
            _verify_baseline_profile()
    except (ValidationError, ParserWorkerError, OSError, ValueError, KeyError, TypeError) as error:
        return PdfFixtureRun(
            profile,
            fixture.source_sha256,
            limits,
            _unavailable(fixture, "deployment_ineligible"),
            failure=WorkerFailure("worker_error", str(error)),
        )
    reply, failure = run_fixture_worker(
        data,
        filename="fixture.pdf",
        media_type=PDF_MEDIA_TYPE,
        limits=limits,
        runtime_id=_RUNTIMES[profile],
    )
    if failure is None:
        assert reply is not None
        detection = reply.detection
        if (detection.family, detection.subtype) != _PDF_ROUTE or not detection.supported:
            return PdfFixtureRun(
                profile, fixture.source_sha256, limits, _unavailable(fixture, "other_route"), reply
            )
        try:
            if profile == "pdfplumber":
                score = _score_baseline(reply, fixture, limits)
            elif profile == "docling":
                score = _score_docling(data, reply, fixture, limits)
            elif profile == "unstructured":
                score = _score_unstructured(data, reply, fixture, limits)
            else:
                score = _score_docvortex(data, reply, fixture, limits)
        except PdfScoringLimit as error:
            score = _unavailable(fixture, "evaluator_limit", evaluator_issue=str(error))
            return PdfFixtureRun(profile, fixture.source_sha256, limits, score, reply)
        except ValidationError as error:
            failure = WorkerFailure("invalid_reply", str(error))
        else:
            return PdfFixtureRun(profile, fixture.source_sha256, limits, score, reply)
    status: ScoreStatus = "failed"
    if failure.category in {"timeout", "invalid_reply"}:
        status = failure.category
    return PdfFixtureRun(
        profile, fixture.source_sha256, limits, _unavailable(fixture, status), reply, failure
    )


def run_pdf_fixture(
    profile: Profile,
    data: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> PdfFixtureRun:
    if type(profile) is not str or profile not in _RUNTIMES:
        raise ValidationError("Unknown PDF engineering worker profile")
    fixture = prepare_pdf_fixture(data, source, reference)
    return _run(profile, data, fixture, limits if limits is not None else ParserLimits())


def run_pdf_pair(
    data: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> PdfFixturePair:
    comparison = run_pdf_profiles(
        ("pdfplumber", "docvortex"), data, source, reference, limits=limits
    )
    first, second = comparison.runs
    return PdfFixturePair(first, second)


def run_pdf_profiles(
    profiles: tuple[Profile, ...],
    data: bytes,
    source: dict[str, Any],
    reference: dict[str, Any],
    *,
    limits: ParserLimits | None = None,
) -> PdfFixtureComparison:
    if (
        len(profiles) < 2
        or any(type(profile) is not str or profile not in _RUNTIMES for profile in profiles)
        or len(set(profiles)) != len(profiles)
    ):
        raise ValidationError("PDF comparison requires distinct approved profiles")
    fixture = prepare_pdf_fixture(data, source, reference)
    limits = limits if limits is not None else ParserLimits()
    return PdfFixtureComparison(tuple(_run(profile, data, fixture, limits) for profile in profiles))
