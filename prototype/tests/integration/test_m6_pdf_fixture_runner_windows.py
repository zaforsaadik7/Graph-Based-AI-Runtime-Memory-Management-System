"""Matched PDF scoring controls and live checks for the Windows workers."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing import isolated
from memory_service.core.parsing.docling_adapter import DOCLING_NAME, DOCLING_VERSION
from memory_service.core.parsing.document_adapters import DocumentAdapter
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import (
    AdapterOutput,
    CompletenessLedger,
    Detection,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.output_budget import ParserOutputBudgetExceeded
from memory_service.core.parsing.unstructured_adapter import (
    UNSTRUCTURED_NAME,
    UNSTRUCTURED_VERSION,
    UnstructuredPdfAdapter,
)
from memory_service.core.parsing.windows_launcher import (
    BASELINE_RUNTIME_ID,
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
)

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
CAP = "adapter_output_byte_limit_reached"
NO_TEXT = "pages_without_extractable_text_need_ocr_review"
RUNTIMES = {
    "pdfplumber": BASELINE_RUNTIME_ID,
    "docvortex": DOCVORTEX_RUNTIME_ID,
    "docling": DOCLING_RUNTIME_ID,
    "unstructured": UNSTRUCTURED_RUNTIME_ID,
}
DOCLING_NO_TEXT = "pdf_page_without_embedded_text"
DOCLING_DECODE_FAILED = "pdf_page_decode_failed"
DOCLING_NO_LOCATION = "pdf_word_location_unavailable"
UNSTRUCTURED_NO_TEXT = "pdf_page_no_text_returned"
UNSTRUCTURED_NO_BOX = "pdf_element_location_unavailable"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_pdf_fixture

    return run_m6_pdf_fixture


def pdf_case(*texts, literals=None, order=None):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_pdf_fixture import PAGE_HEIGHT, PAGE_WIDTH, PDF_ENGINEERING_PROTOCOL, authored_pdf

    literals, order = literals or {}, order or {}
    data = authored_pdf(texts)
    identity = {
        "source_id": "isolated-pdf-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": "application/pdf",
        "input_family": "pdf",
        "subtype": "born_digital_pdf",
        "lineage_group_id": "isolated-pdf-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
    }
    source = {**identity, "split": "calibration", "inclusion_status": "included"}
    units = []
    for index, text in enumerate(texts):
        units.append(
            {
                "unit_id": f"page-{index + 1}",
                "unit_type": "page",
                "ordinal": index,
                "segments": [
                    {
                        "segment_id": f"text-{index + 1}",
                        "ordinal": 0,
                        "segment_type": "pdf_page_text",
                        "exact_text": text,
                        "verification_status": "verified",
                        "expected_route_status": "returned" if text else "omitted_by_contract",
                        "locator": {"scheme": "page", "page_number": index + 1},
                        "structure": {
                            "width_points": PAGE_WIDTH,
                            "height_points": PAGE_HEIGHT,
                            "blank": not text,
                            "critical_literals": literals.get(index, {}),
                            "order_markers": order.get(index, []),
                        },
                    }
                ],
            }
        )
    reference = {
        "schema_version": "m6-parser-reference.v1",
        "annotation_id": "isolated-pdf-label",
        "case_id": source["source_id"],
        "source": identity,
        "evaluation": {"split": "calibration", "expected_support_status": "supported"},
        "annotation": {
            "kind": "independent",
            "status": "frozen",
            "protocol_version": PDF_ENGINEERING_PROTOCOL,
            "reviewer_id": ENGINEERING_AUTHOR,
            "created_at": "2026-12-08T00:00:00Z",
        },
        "units": units,
    }
    return data, source, reference


def baseline_reply(runner, case, words, *, capped=False):
    from score_m6_pdf_fixture import PAGE_HEIGHT, PAGE_WIDTH

    blocks = []
    for page, lines in enumerate(words):
        for index, text in enumerate(lines):
            blocks.append(
                ParseBlock(
                    block_id=f"adapter-block-{len(blocks)}",
                    kind="pdf_word",
                    text=text,
                    locator=Locator(
                        kind="pdf_page_region",
                        coordinates={
                            "page_index": page,
                            "page_number_one_based": page + 1,
                            "word_index": index,
                            "bbox_points_top_left": [20, 20 + index, 70, 30 + index],
                            "page_width_points": PAGE_WIDTH,
                            "page_height_points": PAGE_HEIGHT,
                            "coordinate_frame": "pdfplumber page points; top-left origin",
                        },
                    ),
                    source_digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
                    run_id="isolated-pdf-worker",
                    selector_version="m6-locator.v1",
                )
            )
    pages = len(words)
    completed = sum(bool(page) for page in words)
    warnings = (CAP,) if capped else (NO_TEXT,) if completed < pages else ()
    ledger = CompletenessLedger(
        unit_name="adapter_output_blocks" if capped else "pdf_pages",
        expected=None if capped else pages,
        attempted=len(blocks) + 1 if capped else pages,
        completed=len(blocks) if capped else completed,
        skipped=int(capped),
        failed=0 if capped else pages - completed,
        reasons=warnings,
        verifiable=not capped,
    )
    return runner.WorkerReply(
        Detection(family="pdf", subtype="pdf", supported=True, confidence=1),
        AdapterOutput(
            blocks=tuple(blocks),
            status="partial" if warnings else "complete",
            warnings=warnings,
            completeness=(ledger,),
        ),
        DocumentAdapter.name,
        DocumentAdapter.version,
    )


def install_control(runner, monkeypatch, case, reply):
    monkeypatch.setattr(runner, "_verify_baseline_profile", lambda: None)

    def worker(data, **kwargs):
        assert data is case[0]
        assert kwargs["filename"] == "fixture.pdf" and kwargs["media_type"] == "application/pdf"
        return reply, None

    monkeypatch.setattr(runner, "run_fixture_worker", worker)


def docling_reply(runner, case, pages, *, attempted=None, caps=(), additional_reasons=()):
    from score_m6_pdf_fixture import PAGE_HEIGHT, PAGE_WIDTH

    total = len(case[2]["units"])
    attempted = attempted if attempted is not None else len(pages)
    blocks = []
    issues = []
    for page, (words, issue) in enumerate(pages):
        coordinates = {"page_index": page, "page_number_one_based": page + 1}
        digest = ContentDigest(algorithm="sha256", value=case[1]["sha256"])
        for word, text in words:
            blocks.append(
                ParseBlock(
                    block_id=f"adapter-block-{len(blocks)}",
                    kind="pdf_word",
                    text=text,
                    locator=Locator(
                        kind="pdf_page_region",
                        coordinates={
                            **coordinates,
                            "word_index": word,
                            "page_width_user_units": PAGE_WIDTH,
                            "page_height_user_units": PAGE_HEIGHT,
                            "bbox_user_units_top_left": [36, 20, 90, 40],
                            "coordinate_frame": "display CropBox PDF user units; top-left origin",
                        },
                    ),
                    source_digest=digest,
                    run_id="isolated-docling-worker",
                    selector_version="m6-locator.v1",
                )
            )
        if issue:
            issues.append(issue)
            blocks.append(
                ParseBlock(
                    block_id=f"adapter-block-{len(blocks)}",
                    kind="pdf_page_status",
                    value={"status": issue},
                    locator=Locator(kind="pdf_page", coordinates=coordinates),
                    source_digest=digest,
                    run_id="isolated-docling-worker",
                    selector_version="m6-locator.v1",
                )
            )
    failed = len(issues) + int(CAP in caps)
    warnings = (*dict.fromkeys(issues), *additional_reasons, *caps)
    status = ProcessingState.COMPLETE
    if warnings:
        status = (
            ProcessingState.FAILED
            if attempted == failed == total and warnings == (DOCLING_DECODE_FAILED,)
            else ProcessingState.PARTIAL
        )
    ledger = CompletenessLedger(
        unit_name="pdf_pages",
        expected=total,
        attempted=attempted,
        completed=attempted - failed,
        skipped=total - attempted,
        failed=failed,
        reasons=warnings,
        verifiable=True,
    )
    return runner.WorkerReply(
        Detection(family="pdf", subtype="pdf", supported=True, confidence=1),
        AdapterOutput(
            blocks=tuple(blocks), status=status, warnings=warnings, completeness=(ledger,)
        ),
        DOCLING_NAME,
        DOCLING_VERSION,
    )


def unstructured_reply(runner, case, pages, *, block_limit=None, omit_last_break=False):
    from score_m6_pdf_fixture import PAGE_HEIGHT, PAGE_WIDTH

    class PixelSpace:
        width, height = PAGE_WIDTH, PAGE_HEIGHT

    region = SimpleNamespace(points=((36, 20), (36, 40), (90, 40), (90, 20)), system=PixelSpace())
    elements = []
    for number, fragments in enumerate(pages, 1):
        for text, boxed in fragments:
            metadata = SimpleNamespace(page_number=number, coordinates=region if boxed else None)
            elements.append(SimpleNamespace(category="Title", text=text, metadata=metadata))
        if not (omit_last_break and number == len(pages)):
            elements.append(SimpleNamespace(category="PageBreak", text=""))
    blocks = []

    def reserve(_payload):
        if len(blocks) == block_limit:
            raise ParserOutputBudgetExceeded("controlled output cutoff")

    context = SimpleNamespace(
        digest=ContentDigest(algorithm="sha256", value=case[1]["sha256"]),
        run_id="isolated-unstructured-worker",
        reserve_output_block=reserve,
        retain_output_block=blocks.append,
        partial_output_blocks=lambda: tuple(blocks),
    )
    return runner.WorkerReply(
        Detection(family="pdf", subtype="pdf", supported=True, confidence=1),
        UnstructuredPdfAdapter._evidence(
            elements, [(PAGE_WIDTH, PAGE_HEIGHT)] * len(pages), context
        ),
        UNSTRUCTURED_NAME,
        UNSTRUCTURED_VERSION,
    )


@WINDOWS
def test_live_pair_matches_page_text_across_parser_block_boundaries(runner):
    case = pdf_case(
        "Record AB-007",
        "",
        "Do not release M-004",
        literals={0: {"AB-007": 1}, 2: {"Do not release": 1, "M-004": 1}},
    )
    pair = runner.run_pdf_pair(*case)
    assert pair.pdfplumber.failure is None and pair.docvortex.failure is None
    assert pair.pdfplumber.source_sha256 == pair.docvortex.source_sha256 == case[1]["sha256"]
    assert pair.pdfplumber.limits == pair.docvortex.limits == ParserLimits() and pair.comparable
    for result in (pair.pdfplumber, pair.docvortex):
        assert result.score.character_error_rate == 0 and not result.score.publishable
        assert result.score.reference_characters == len("Record AB-007Do not release M-004")
        assert (
            result.score.pages[1].edits is None
            and not result.score.pages[1].unexpected_blank_characters
        )
        assert all(
            item.expected == item.observed
            for page in result.score.pages
            for item in page.critical_literals
        )
    assert pair.pdfplumber.score.pages[1].status == "no_text"
    assert pair.pdfplumber.reply.output.warnings == (NO_TEXT,)
    assert pair.docvortex.score.pages[1].status == "blank"
    assert pair.pdfplumber.score.pages[0].fragment_locators == ("word_box", "word_box")
    assert pair.docvortex.score.pages[0].fragment_locators == ("element_box",)


@WINDOWS
def test_docling_joins_same_byte_default_comparison_with_blank_and_order_evidence(runner):
    case = pdf_case(
        "Start AB-007 then End",
        "",
        "Do not release M-004",
        literals={0: {"AB-007": 1}, 2: {"Do not release": 1}},
        order={0: ["Start", "End"]},
    )
    profiles = ("pdfplumber", "docling", "docvortex")
    comparison = runner.run_pdf_profiles(profiles, *case)
    assert tuple(run.profile for run in comparison.runs) == profiles and comparison.comparable
    assert {run.source_sha256 for run in comparison.runs} == {case[1]["sha256"]}
    assert all(run.failure is None and run.limits == ParserLimits() for run in comparison.runs)
    assert all(run.score.character_error_rate == 0 for run in comparison.runs)
    docling = comparison.runs[1]
    assert docling.score.observed_status == "partial" and docling.reply.output.warnings == (
        DOCLING_NO_TEXT,
    )
    first, blank, last = docling.score.pages
    assert first.order == "exact" and first.critical_literals[0].observed == 1
    assert blank.status == "blank" and blank.warning == DOCLING_NO_TEXT and blank.edits is None
    assert last.critical_literals[0].observed == 1


@WINDOWS
def test_live_docling_page_cap_retains_page_prefix_and_full_denominator(runner):
    case = pdf_case("First 007", "Second 008")
    result = runner.run_pdf_fixture("docling", *case, limits=ParserLimits(max_pages=1))
    assert result.failure is None and result.score.observed_status == "page_cap"
    assert result.cap_reasons == ("page_limit_reached",)
    assert (
        result.score.reference_characters == 19
        and result.score.character_error_rate == pytest.approx(10 / 19)
    )
    assert [page.status for page in result.score.pages] == ["text", "skipped"]


@WINDOWS
@pytest.mark.parametrize(("budget", "retained"), [(800, False), (4096, True)])
def test_live_docling_combined_caps_preserve_both_reasons_and_interrupted_page(
    runner, budget, retained
):
    text = "Alpha beta gamma delta eta theta AB-007"
    case = pdf_case(text, "Second 008")
    result = runner.run_pdf_fixture(
        "docling", *case, limits=ParserLimits(max_pages=1, max_output_bytes=budget)
    )
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert result.cap_reasons == (CAP, "page_limit_reached")
    assert result.score.reference_characters == len(text) + 10
    first, second = result.score.pages
    assert bool(first.observed_characters) is retained and first.status is None
    assert second.status == "skipped" and second.edits.deletions == 10
    (ledger,) = result.reply.output.completeness
    assert (ledger.attempted, ledger.completed, ledger.failed, ledger.skipped) == (1, 0, 1, 1)


@WINDOWS
def test_live_unstructured_joins_four_profiles_and_accounts_for_a_blank_page(runner):
    case = pdf_case(
        "Start AB-007 then End",
        "",
        "Do not release M-004",
        literals={0: {"AB-007": 1}, 2: {"Do not release": 1}},
        order={0: ["Start", "End"]},
    )
    profiles = ("unstructured", "pdfplumber", "docling", "docvortex")
    comparison = runner.run_pdf_profiles(profiles, *case)
    assert tuple(run.profile for run in comparison.runs) == profiles
    assert all(run.failure is None for run in comparison.runs), comparison.runs
    assert comparison.comparable
    assert {run.source_sha256 for run in comparison.runs} == {case[1]["sha256"]}
    assert all(run.limits == ParserLimits() for run in comparison.runs)
    assert all(run.score.character_error_rate == 0 for run in comparison.runs)
    result = comparison.runs[0]
    evidence, partitioned = result.reply.output.completeness
    assert (evidence.attempted, evidence.completed, partitioned.completed) == (3, 2, 3)
    assert result.reply.output.warnings == (UNSTRUCTURED_NO_TEXT,)
    first, blank, last = result.score.pages
    assert first.critical_literals[0].observed == last.critical_literals[0].observed == 1
    assert first.order == "exact" and first.fragment_locators == ("element_box",)
    assert blank.status == "blank" and blank.warning == UNSTRUCTURED_NO_TEXT
    assert blank.observed_characters == 0 and blank.edits is None


@WINDOWS
def test_live_unstructured_page_limit_precedes_output_limit(runner):
    case = pdf_case("AB", "CD")
    result = runner.run_pdf_fixture(
        "unstructured", *case, limits=ParserLimits(max_pages=1, max_output_bytes=2048)
    )
    assert result.failure is None and result.score.observed_status == "page_cap"
    assert result.cap_reasons == result.reply.output.warnings == ("page_limit_reached",)
    evidence, partitioned = result.reply.output.completeness
    assert evidence.attempted == partitioned.attempted == 0
    assert evidence.skipped == partitioned.skipped == 2 and not result.reply.output.blocks
    assert result.score.reference_characters == 4 and result.score.character_error_rate == 1
    assert [page.status for page in result.score.pages] == ["skipped", "skipped"]


@WINDOWS
def test_live_unstructured_too_small_wire_response_is_distinct_from_evidence_cap(runner):
    case = pdf_case("First AB-007", "Later")
    result = runner.run_pdf_fixture(
        "unstructured", *case, limits=ParserLimits(max_output_bytes=512)
    )
    assert result.score.observed_status == "failed" and result.failure.category == "worker_error"
    assert "normalized_output_exceeded_limit" in result.failure.detail
    assert result.reply is None and not result.cap_reasons and result.score.pages is None
    assert result.score.reference_characters == 17 and result.score.character_error_rate is None


@WINDOWS
def test_live_maximum_wide_line_stays_on_the_authored_page(runner):
    case = pdf_case("W" * 45)
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure is None and result.score.character_error_rate == 0
    assert result.reply.output.blocks[0].locator.coordinates["bbox_points_top_left"][2] < 612


@WINDOWS
def test_live_page_cap_keeps_the_same_denominator_and_exposes_analyzed_pages(runner):
    case = pdf_case("First 007", "Second 008")
    pair = runner.run_pdf_pair(*case, limits=ParserLimits(max_pages=1))
    assert not pair.comparable
    assert pair.pdfplumber.failure is None and pair.docvortex.failure is None
    assert (
        pair.pdfplumber.score.observed_status == pair.docvortex.score.observed_status == "page_cap"
    )
    assert (
        pair.pdfplumber.score.reference_characters
        == pair.docvortex.score.reference_characters
        == 19
    )
    assert pair.pdfplumber.score.character_error_rate == pytest.approx(10 / 19)
    assert pair.docvortex.score.character_error_rate == 1
    assert [page.status for page in pair.pdfplumber.score.pages] == ["text", "skipped"]
    assert [page.status for page in pair.docvortex.score.pages] == ["skipped", "skipped"]
    assert pair.docvortex.reply.output.completeness[1].attempted == 0


@WINDOWS
@pytest.mark.parametrize("profile", list(RUNTIMES))
def test_live_byte_cap_scores_only_evidenced_pdf_text_with_full_denominator(runner, profile):
    texts = tuple(f"Page {number} record AB-007 remains active." for number in range(1, 9))
    case = pdf_case(*texts)
    result = runner.run_pdf_fixture(profile, *case, limits=ParserLimits(max_output_bytes=4096))
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert CAP in result.reply.output.warnings
    assert 0 < result.score.character_error_rate < 1
    assert result.score.reference_characters == sum(map(len, texts))
    assert any(
        page.observed_characters and page.status is None for page in result.score.pages
    ) or profile in {"docvortex", "docling", "unstructured"}
    if profile == "unstructured":
        evidence, partitioned = result.reply.output.completeness
        assert partitioned.is_complete() and partitioned.completed == len(texts)
        assert 0 < evidence.completed < evidence.attempted < partitioned.completed
        assert result.score.pages[evidence.attempted - 1].status is None
        assert all(page.status == "skipped" for page in result.score.pages[evidence.attempted :])
        assert result.cap_reasons == (CAP,)
    retry = runner.run_pdf_fixture(profile, *case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.character_error_rate == 0


@WINDOWS
def test_native_text_cap_retains_text_on_interrupted_page_without_closing_status(runner):
    case = pdf_case("First 007", "Second 008 remains active.")
    result = runner.run_pdf_fixture("docvortex", *case, limits=ParserLimits(max_text_characters=10))
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert result.reply.output.completeness[2].reasons == (CAP,)
    assert result.score.pages[0].observed_characters == len("First 007")
    assert result.score.pages[0].status == "complete" and result.score.pages[1].status is None
    assert result.score.pages[1].edits.deletions == len("Second 008 remains active.")


@WINDOWS
@pytest.mark.parametrize("profile", list(RUNTIMES))
def test_real_pdf_timeout_reaps_worker_frees_slots_and_retries(runner, monkeypatch, profile):
    isolated._get_profile(isolated._resolve_worker_runtime(RUNTIMES[profile]))
    launch_real = isolated.create_worker_process
    reclaim_scratch = isolated._reclaim_candidate_scratch
    exits = []
    reclaimed = []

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

    def observe_reclamation(directory, prefix):
        assert directory.is_dir()
        reclaim_scratch(directory, prefix)
        reclaimed.append(directory)

    case = pdf_case("Record AB-007")
    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        if profile == "unstructured":
            patch.setattr(isolated, "_reclaim_candidate_scratch", observe_reclamation)
        result = runner.run_pdf_fixture(profile, *case, limits=ParserLimits(max_parser_seconds=3))
    assert result.failure.category == result.score.observed_status == "timeout"
    assert result.failure.deadline_phase == "exchange" and result.reply is None
    assert len(exits) == 1 and exits[0] not in {None, 0}
    if profile == "unstructured":
        (directory,) = reclaimed
        assert directory.name.startswith("unstructured-request-") and not directory.exists()
    assert result.score.character_error_rate is None and result.score.pages is None
    assert (result.score.eligible_pages, result.score.reference_characters) == (1, 13)
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_pdf_fixture(profile, *case)
    assert retry.failure is None and retry.source_sha256 == result.source_sha256
    assert retry.score.character_error_rate == 0


@pytest.mark.parametrize(
    ("pieces", "edits", "literal_count"),
    [
        (["Record", "AB-007"], (0, 0, 0), 1),
        (["Record", "AB-", "007"], (0, 0, 1), 0),
        (["Record", "AB-07"], (0, 1, 0), 0),
        (["Record", "AB-007", "AB-007"], (0, 0, 7), 2),
        (["Record", "X-AB-007"], (0, 0, 2), 0),
    ],
)
def test_hand_checked_fragments_edit_distance_and_literal_boundaries(
    runner, monkeypatch, pieces, edits, literal_count
):
    case = pdf_case("Record AB-007", literals={0: {"AB-007": 1}})
    install_control(runner, monkeypatch, case, baseline_reply(runner, case, [pieces]))
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure is None
    (page,) = result.score.pages
    assert (page.edits.substitutions, page.edits.deletions, page.edits.insertions) == edits
    (literal,) = page.critical_literals
    assert literal.expected == 1 and literal.observed == literal_count


def test_wrong_page_and_blank_output_are_never_moved_or_hidden(runner, monkeypatch):
    case = pdf_case(
        "Record AB-007", "", "Do not release", literals={0: {"AB-007": 1}, 2: {"Do not release": 1}}
    )
    words = [[], ["Record", "AB-007"], ["Do", "not", "file"]]
    install_control(runner, monkeypatch, case, baseline_reply(runner, case, words))
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure is None and result.score.observed_status == "partial"
    first, blank, last = result.score.pages
    assert (
        first.edits.deletions == len("Record AB-007") and first.critical_literals[0].observed == 0
    )
    assert blank.unexpected_blank_characters == len("Record AB-007") and blank.edits is None
    assert last.critical_literals[0].observed == 0
    assert result.score.reference_characters == len("Record AB-007Do not release")


@pytest.mark.parametrize(
    ("words", "order"),
    [
        (["Alpha", "Omega"], "exact"),
        (["Omega", "Alpha"], "changed"),
        (["Alpha", "Alpha", "Omega"], "ambiguous"),
        (["Alpha"], "missing"),
    ],
)
def test_order_markers_distinguish_changed_repeated_and_missing(runner, monkeypatch, words, order):
    case = pdf_case("Alpha Omega", order={0: ["Alpha", "Omega"]})
    install_control(runner, monkeypatch, case, baseline_reply(runner, case, [words]))
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure is None and result.score.pages[0].order == order


def test_unicode_whitespace_and_deterministic_edit_ties(runner):
    from score_m6_pdf_fixture import Edits, character_edits, normalize_pdf_text

    assert normalize_pdf_text(" Cafe\u0301\t\u2003 007 \r\n") == "Café 007"
    assert character_edits("AB", "BA") == Edits(substitutions=2)
    assert character_edits("007", "07") == Edits(deletions=1)


def test_overlap_in_returned_markers_leaves_order_ambiguous(runner, monkeypatch):
    case = pdf_case("AB ready. Then ready CD", order={0: ["AB ready", "ready CD"]})
    install_control(
        runner, monkeypatch, case, baseline_reply(runner, case, [["AB", "ready", "CD"]])
    )
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure is None and result.score.pages[0].order == "ambiguous"


def test_evaluator_text_limit_is_distinct_from_invalid_worker_evidence(runner, monkeypatch):
    case = pdf_case("Record AB-007")
    install_control(runner, monkeypatch, case, baseline_reply(runner, case, [["a" * 4097]]))
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure is None and result.reply is not None
    assert result.score.observed_status == "evaluator_limit" and result.score.evaluator_issue
    assert (result.score.eligible_pages, result.score.reference_characters) == (1, 13)
    assert result.score.character_error_rate is None


def test_baseline_pin_mismatch_has_distinct_status_and_stops_before_launch(runner, monkeypatch):
    case = pdf_case("Record AB-007", "")

    def fail_pin():
        raise runner.ValidationError("Pinned package differs")

    monkeypatch.setattr(runner, "_verify_baseline_profile", fail_pin)
    monkeypatch.setattr(
        runner, "run_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.score.observed_status == "deployment_ineligible"
    assert result.failure.detail == "Pinned package differs" and result.reply is None
    assert (result.score.eligible_pages, result.score.reference_characters) == (1, 13)
    assert result.score.character_error_rate is None


@pytest.mark.parametrize(
    "fault", ["digest", "bad_page", "bad_dimensions", "bad_word_index", "bad_ledger", "bad_cap"]
)
def test_invalid_baseline_receipts_have_no_score(runner, monkeypatch, fault):
    case = pdf_case("Record AB-007")
    reply = baseline_reply(runner, case, [["Record", "AB-007"]], capped=fault == "bad_cap")
    first, second = reply.output.blocks
    if fault == "digest":
        first = first.model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif fault in {"bad_page", "bad_dimensions", "bad_word_index"}:
        key = {
            "bad_page": "page_number_one_based",
            "bad_dimensions": "page_height_points",
            "bad_word_index": "word_index",
        }[fault]
        coords = {**first.locator.coordinates, key: 4}
        first = first.model_copy(
            update={"locator": Locator(kind="pdf_page_region", coordinates=coords)}
        )
    output = reply.output.model_copy(update={"blocks": (first, second)})
    if fault in {"bad_ledger", "bad_cap"}:
        (ledger,) = output.completeness
        output = output.model_copy(
            update={"completeness": (ledger.model_copy(update={"attempted": 0}),)}
        )
    install_control(runner, monkeypatch, case, reply._replace(output=output))
    result = runner.run_pdf_fixture("pdfplumber", *case)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.score.character_error_rate is None


def test_zero_word_cap_requires_nonblank_text_in_admitted_prefix(runner, monkeypatch):
    case = pdf_case("", "Record AB-007")
    install_control(runner, monkeypatch, case, baseline_reply(runner, case, [[], []], capped=True))
    result = runner.run_pdf_fixture("pdfplumber", *case, limits=ParserLimits(max_pages=1))
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert "entirely blank admitted prefix" in result.failure.detail
    assert result.score.character_error_rate is None
    assert result.score.eligible_pages == 1 and result.score.reference_characters == 13


@pytest.mark.parametrize("issue", [None, DOCLING_NO_LOCATION])
def test_docling_word_index_gap_preserves_text_and_charges_missing_characters(
    runner, monkeypatch, issue
):
    case = pdf_case("Gate AB-007 ready", literals={0: {"AB-007": 1}})
    reply = docling_reply(runner, case, [([(0, "Gate"), (3, "AB-007")], issue)])
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("docling", *case)
    assert result.failure is None
    (page,) = result.score.pages
    assert page.edits.deletions == 6 and page.critical_literals[0].observed == 1
    assert page.warning == issue and result.score.character_error_rate == pytest.approx(6 / 17)


def test_docling_no_text_on_nonblank_page_is_missing_content(runner, monkeypatch):
    case = pdf_case("007", "")
    reply = docling_reply(runner, case, [([], DOCLING_NO_TEXT), ([], DOCLING_NO_TEXT)])
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("docling", *case)
    assert result.failure is None and result.score.character_error_rate == 1
    assert result.score.pages[0].status == "no_text" and result.score.pages[0].edits.deletions == 3
    assert result.score.pages[1].status == "blank" and result.score.pages[1].edits is None


@pytest.mark.parametrize("page_cap", [False, True])
def test_docling_all_attempted_decode_failures_leave_content_unscored(
    runner, monkeypatch, page_cap
):
    case = pdf_case("First 007", "Second 008")
    reply = docling_reply(
        runner,
        case,
        [([], DOCLING_DECODE_FAILED)] * (1 if page_cap else 2),
        caps=("page_limit_reached",) if page_cap else (),
    )
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture(
        "docling", *case, limits=ParserLimits(max_pages=1) if page_cap else None
    )
    assert result.failure is None and result.score.observed_status == "failed"
    assert result.score.reference_characters == 19 and result.score.character_error_rate is None
    assert result.reply.output.status == ("partial" if page_cap else "failed")
    assert result.cap_reasons == (("page_limit_reached",) if page_cap else ())


def test_docling_cap_cannot_turn_known_decode_failure_into_deletions(runner, monkeypatch):
    case = pdf_case("First 007", "Second 008")
    reply = docling_reply(
        runner, case, [([], None)], caps=(CAP,), additional_reasons=(DOCLING_DECODE_FAILED,)
    )
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("docling", *case)
    assert result.failure is None and result.score.observed_status == "failed"
    assert result.cap_reasons == (CAP,) and result.score.character_error_rate is None
    assert result.score.reference_characters == 19


def test_docling_known_reason_on_interrupted_page_keeps_earlier_scored_text(runner, monkeypatch):
    case = pdf_case("First 007", "Second 008")
    reply = docling_reply(
        runner,
        case,
        [([(0, "First"), (1, "007")], None), ([], None)],
        caps=(CAP,),
        additional_reasons=(DOCLING_DECODE_FAILED,),
    )
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("docling", *case)
    assert result.failure is None and result.score.observed_status == "output_cap"
    first, interrupted = result.score.pages
    assert first.edits.total == 0 and first.status == "text"
    assert interrupted.warning == DOCLING_DECODE_FAILED and interrupted.status is None
    assert interrupted.edits.deletions == 10 and result.cap_reasons == (CAP,)


def test_docling_evaluator_limit_keeps_both_verified_cap_reasons(runner, monkeypatch):
    import score_m6_pdf_fixture

    case = pdf_case("First 007", "Second 008")
    reply = docling_reply(runner, case, [([(0, "First")], None)], caps=(CAP, "page_limit_reached"))
    install_control(runner, monkeypatch, case, reply)
    monkeypatch.setattr(score_m6_pdf_fixture, "_MAX_OBSERVED_CHARACTERS", 4)
    result = runner.run_pdf_fixture("docling", *case, limits=ParserLimits(max_pages=1))
    assert result.failure is None and result.score.observed_status == "evaluator_limit"
    assert result.cap_reasons == (CAP, "page_limit_reached")
    assert result.score.reference_characters == 19 and result.score.character_error_rate is None


@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("closed_interrupted", "interrupted page cannot have a closing diagnosis"),
        ("unsupported_warning", "warnings without matching page evidence"),
        ("two_unexplained_warnings", "warnings without matching page evidence"),
        ("wrong_dimensions", "word frame or payload"),
        ("wrong_digest", "invalid page or source digest"),
        ("wrong_word_order", "invalid word location"),
        ("wrong_page_total", "page total disagrees"),
        ("wrong_status_payload", "unexpected payload"),
    ],
)
def test_invalid_docling_receipts_leave_content_unscored(runner, monkeypatch, fault, reason):
    case = pdf_case("First 007", "Second 008")
    if fault == "closed_interrupted":
        # The aggregate counts alone allow the missing first page and closed second page.
        reply = docling_reply(runner, case, [([], None), ([], DOCLING_NO_TEXT)], caps=(CAP,))
    elif fault in {"unsupported_warning", "two_unexplained_warnings"}:
        pages = [([(0, "First")], None)] if fault == "unsupported_warning" else [([], None)]
        additional = (
            (DOCLING_DECODE_FAILED,)
            if fault == "unsupported_warning"
            else (DOCLING_DECODE_FAILED, DOCLING_NO_TEXT)
        )
        reply = docling_reply(runner, case, pages, caps=(CAP,), additional_reasons=additional)
    elif fault == "wrong_status_payload":
        reply = docling_reply(runner, case, [([], DOCLING_NO_TEXT), ([(0, "Second")], None)])
        first, second = reply.output.blocks
        first = first.model_copy(update={"value": {"status": DOCLING_NO_TEXT, "unverified": True}})
        reply = reply._replace(output=reply.output.model_copy(update={"blocks": (first, second)}))
    elif fault == "wrong_word_order":
        reply = docling_reply(
            runner, case, [([(1, "007"), (0, "First")], None), ([(0, "Second")], None)]
        )
    else:
        reply = docling_reply(runner, case, [([(0, "First")], None), ([(0, "Second")], None)])
        output = reply.output
        first, second = output.blocks
        if fault == "wrong_dimensions":
            coords = {**first.locator.coordinates, "page_width_user_units": 500}
            first = first.model_copy(
                update={"locator": Locator(kind="pdf_page_region", coordinates=coords)}
            )
        elif fault == "wrong_digest":
            first = first.model_copy(
                update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
            )
        elif fault == "wrong_page_total":
            (ledger,) = output.completeness
            trimmed = ledger.model_copy(update={"expected": 1, "attempted": 1, "completed": 1})
            output = output.model_copy(update={"completeness": (trimmed,), "blocks": (first,)})
        if fault != "wrong_page_total":
            output = output.model_copy(update={"blocks": (first, second)})
        reply = reply._replace(output=output)
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("docling", *case)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert reason in result.failure.detail
    assert result.score.reference_characters == 19 and result.score.character_error_rate is None


def test_unstructured_page_only_text_is_scored_and_empty_pages_keep_their_source_status(
    runner, monkeypatch
):
    case = pdf_case("AB-007 ready", "", "Later", literals={0: {"AB-007": 1}})
    reply = unstructured_reply(runner, case, [[("AB-007", False), ("ready", True)], [], []])
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("unstructured", *case)
    assert result.failure is None and result.score.observed_status == "partial"
    assert result.reply.output.warnings == (UNSTRUCTURED_NO_BOX, UNSTRUCTURED_NO_TEXT)
    assert result.score.reference_characters == 17 and result.score.character_error_rate == 5 / 17
    first, blank, missing = result.score.pages
    assert first.status == "partial" and first.warning == UNSTRUCTURED_NO_BOX
    assert first.fragment_locators == ("page_only", "element_box") and first.edits.total == 0
    assert first.critical_literals[0].observed == 1
    assert blank.status == "blank" and blank.edits is None
    assert missing.status == "no_text" and missing.edits.deletions == 5
    assert blank.warning == missing.warning == UNSTRUCTURED_NO_TEXT


def test_unstructured_missing_upstream_break_leaves_document_unscored(runner, monkeypatch):
    case = pdf_case("AB-007", "Later")
    reply = unstructured_reply(runner, case, [[("AB-007", True)], []], omit_last_break=True)
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("unstructured", *case)
    assert result.failure is None and result.score.observed_status == "failed"
    assert result.reply.output.warnings == ("pdf_extraction_failed",)
    assert result.score.reference_characters == 11 and result.score.character_error_rate is None
    assert result.score.pages is None and not result.cap_reasons


@pytest.mark.parametrize("retained", [0, 1])
def test_unstructured_interrupted_page_keeps_only_valid_prefix(runner, monkeypatch, retained):
    case = pdf_case("AB-007 ready", "Later", literals={0: {"AB-007": 1}})
    reply = unstructured_reply(
        runner,
        case,
        [[("AB-007", False), ("ready", True)], [("Later", True)]],
        block_limit=retained,
    )
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture(
        "unstructured", *case, limits=ParserLimits(max_output_bytes=2048)
    )
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert result.cap_reasons == (CAP,)
    assert result.reply.output.completeness[1].is_complete()
    assert result.score.reference_characters == 17
    first, skipped = result.score.pages
    assert first.status is None and first.critical_literals[0].observed == retained
    assert first.warning == (UNSTRUCTURED_NO_BOX if retained else None)
    assert first.edits.deletions == (6 if retained else 12)
    assert skipped.status == "skipped" and skipped.edits.deletions == 5
    assert result.score.character_error_rate == (11 if retained else 17) / 17


def test_unstructured_evaluator_limit_keeps_verified_cap_reason(runner, monkeypatch):
    case = pdf_case("AB", "CD")
    reply = unstructured_reply(runner, case, [[("AB", True)], [("CD", True)]], block_limit=1)
    install_control(runner, monkeypatch, case, reply)

    def exceed_evaluator(*_args):
        raise runner.PdfScoringLimit("controlled evaluator limit")

    monkeypatch.setattr(runner, "score_pdf_pages", exceed_evaluator)
    result = runner.run_pdf_fixture("unstructured", *case)
    assert result.failure is None and result.score.observed_status == "evaluator_limit"
    assert result.score.evaluator_issue == "controlled evaluator limit"
    assert result.cap_reasons == (CAP,)
    assert result.score.reference_characters == 4 and result.score.character_error_rate is None


def test_unstructured_cap_preserves_finished_pages_and_interrupted_text(runner, monkeypatch):
    case = pdf_case("Ready", "", "AB-007 ready", "Later", literals={2: {"AB-007": 1}})
    reply = unstructured_reply(
        runner,
        case,
        [[("Ready", True)], [], [("AB-007", False), ("ready", True)], [("Later", True)]],
        block_limit=3,
    )
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("unstructured", *case)
    assert result.failure is None and result.score.observed_status == "output_cap"
    assert result.reply.output.warnings == (UNSTRUCTURED_NO_TEXT, UNSTRUCTURED_NO_BOX, CAP)
    evidence, partitioned = result.reply.output.completeness
    assert (evidence.attempted, evidence.completed, partitioned.completed) == (3, 1, 4)
    complete, blank, interrupted, skipped = result.score.pages
    assert complete.status == "complete" and complete.edits.total == 0
    assert blank.status == "blank" and blank.edits is None
    assert interrupted.status is None and interrupted.edits.deletions == 6
    assert interrupted.critical_literals[0].observed == 1
    assert skipped.status == "skipped" and skipped.edits.deletions == 5
    assert result.score.reference_characters == 22 and result.score.character_error_rate == 11 / 22


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("wrong_total", "authored inventory"),
        ("wrong_digest", "source digest"),
        ("wrong_frame", "authored page frame"),
        ("extra_coordinate", "authored page frame"),
        ("reordered", "invalid page"),
        ("wrong_block_id", "unexpected ID"),
        ("framing_marker_as_text", "invalid text element"),
        ("reordered_warnings", "warning order"),
        ("omitted_before_cutoff", "unsupported page accounting"),
        ("closed_at_cutoff", "unsupported page accounting"),
        ("late_text", "invalid page"),
    ],
)
def test_invalid_unstructured_receipts_leave_frozen_reference_unscored(
    runner, monkeypatch, fault, expected
):
    case = pdf_case("AB", "", "CD")
    pages = [[("AB", True)], [], [("CD", True)]]
    reply = unstructured_reply(runner, case, pages)
    if fault == "wrong_total":
        reply = unstructured_reply(runner, case, pages[:2])
    elif fault in {
        "wrong_digest",
        "wrong_frame",
        "extra_coordinate",
        "wrong_block_id",
        "framing_marker_as_text",
    }:
        first, *rest = reply.output.blocks
        if fault == "wrong_digest":
            first = first.model_copy(
                update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
            )
        elif fault == "wrong_block_id":
            first = first.model_copy(update={"block_id": "wrong-id"})
        elif fault == "framing_marker_as_text":
            first = first.model_copy(update={"value": {"category": "PageBreak"}})
        else:
            key = "page_width_user_units" if fault == "wrong_frame" else "other_coordinates"
            coords = {**first.locator.coordinates, key: 900}
            first = first.model_copy(
                update={"locator": first.locator.model_copy(update={"coordinates": coords})}
            )
        reply = reply._replace(output=reply.output.model_copy(update={"blocks": (first, *rest)}))
    elif fault == "reordered":
        reply = reply._replace(
            output=reply.output.model_copy(update={"blocks": tuple(reversed(reply.output.blocks))})
        )
    elif fault == "reordered_warnings":
        reply = unstructured_reply(runner, case, [[("AB", False)], [], [("CD", True)]])
        evidence, partitioned = reply.output.completeness
        warnings = tuple(reversed(reply.output.warnings))
        reply = reply._replace(
            output=reply.output.model_copy(
                update={
                    "warnings": warnings,
                    "completeness": (
                        evidence.model_copy(update={"reasons": warnings}),
                        partitioned,
                    ),
                }
            )
        )
    else:
        full = reply.output.blocks
        reply = unstructured_reply(runner, case, pages, block_limit=1)
        invalid_blocks = {
            "omitted_before_cutoff": (),
            "closed_at_cutoff": full[:2],
            "late_text": (full[0], full[2]),
        }[fault]
        update = {"blocks": invalid_blocks}
        if fault == "closed_at_cutoff":
            evidence, partitioned = reply.output.completeness
            warnings = (UNSTRUCTURED_NO_TEXT, CAP)
            update.update(
                warnings=warnings,
                completeness=(evidence.model_copy(update={"reasons": warnings}), partitioned),
            )
        reply = reply._replace(output=reply.output.model_copy(update=update))
    install_control(runner, monkeypatch, case, reply)
    result = runner.run_pdf_fixture("unstructured", *case)
    assert result.score.observed_status == result.failure.category == "invalid_reply"
    assert expected in result.failure.detail
    assert result.score.reference_characters == 4 and result.score.character_error_rate is None
    assert result.score.pages is None and not result.cap_reasons


@pytest.mark.parametrize(
    "profiles", [("docling",), ("docling", "docling"), ("docling", "unknown-pdf-profile")]
)
def test_pdf_comparison_rejects_invalid_profile_selection_before_launch(
    runner, monkeypatch, profiles
):
    monkeypatch.setattr(
        runner, "run_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError, match="distinct approved profiles"):
        runner.run_pdf_profiles(profiles, *pdf_case("First 007"))


def test_docling_failure_keeps_other_runs_and_old_pair_usable(runner, monkeypatch):
    from score_m6_pdf_fixture import Fragment, PageObservation, score_pdf_pages

    case = pdf_case("First 007")
    original = runner.prepare_pdf_fixture
    preparations, calls = [], []

    def prepare(*args):
        fixture = original(*args)
        preparations.append(fixture)
        return fixture

    def run(profile, data, fixture, limits):
        assert data is case[0] and fixture is preparations[-1]
        calls.append((profile, limits))
        if profile == "docling":
            return runner.PdfFixtureRun(
                profile,
                fixture.source_sha256,
                limits,
                runner._unavailable(fixture, "failed"),
                failure=runner.WorkerFailure("worker_error", "candidate unavailable"),
            )
        score = score_pdf_pages(
            fixture, "complete", (PageObservation((Fragment("First 007", "word_box"),), "text"),)
        )
        return runner.PdfFixtureRun(profile, fixture.source_sha256, limits, score)

    monkeypatch.setattr(runner, "prepare_pdf_fixture", prepare)
    monkeypatch.setattr(runner, "_run", run)
    trio = runner.run_pdf_profiles(("docling", "pdfplumber", "docvortex"), *case)
    assert len(preparations) == 1 and len(calls) == 3 and not trio.comparable
    assert [result.score.character_error_rate for result in trio.runs] == [None, 0, 0]
    assert all(limit is calls[0][1] for _, limit in calls)
    pair = runner.run_pdf_pair(*case)
    assert len(preparations) == 2 and pair.comparable
    assert (pair.pdfplumber.profile, pair.docvortex.profile) == ("pdfplumber", "docvortex")


@WINDOWS
def test_live_blank_admitted_page_can_return_normal_page_cap_receipt(runner):
    case = pdf_case("", "Record AB-007")
    result = runner.run_pdf_fixture("pdfplumber", *case, limits=ParserLimits(max_pages=1))
    assert result.failure is None and result.score.observed_status == "page_cap"
    assert result.reply.output.warnings == ("page_limit_reached", NO_TEXT)
    assert [page.status for page in result.score.pages] == ["no_text", "skipped"]
    assert result.score.character_error_rate == 1


@WINDOWS
@pytest.mark.parametrize(
    "fault", ["source_size", "reported_total", "missing_closing_status", "false_blank"]
)
def test_native_reply_is_reverified_before_scoring(runner, monkeypatch, fault):
    case = pdf_case("Record AB-007")
    live = runner.run_pdf_fixture("docvortex", *case)
    assert live.failure is None
    reply = live.reply
    output = reply.output
    if fault == "reported_total":
        output = output.model_copy(
            update={
                "completeness": tuple(
                    ledger.model_copy(update={"expected": 2}) for ledger in output.completeness
                )
            }
        )
    elif fault == "missing_closing_status":
        output = output.model_copy(update={"blocks": output.blocks[:-1]})
    elif fault == "false_blank":
        closing = output.blocks[-1].model_copy(
            update={"block_id": "adapter-block-0", "value": {"status": "blank", "reasons": []}}
        )
        output = output.model_copy(update={"blocks": (closing,)})
    else:
        block = output.blocks[0]
        coords = {**block.locator.coordinates, "page_width_user_units": 500}
        updated = block.model_copy(
            update={"locator": Locator(kind="pdf_page_region", coordinates=coords)}
        )
        output = output.model_copy(update={"blocks": (updated, *output.blocks[1:])})
    install_control(runner, monkeypatch, case, reply._replace(output=output))
    result = runner.run_pdf_fixture("docvortex", *case)
    assert result.failure.category == result.score.observed_status == "invalid_reply"
    assert result.score.character_error_rate is None
    if fault == "false_blank":
        assert "blank status contradicts" in result.failure.detail


@WINDOWS
def test_native_verified_interrupted_page_can_score_retained_text_without_claiming_completion(
    runner, monkeypatch
):
    case = pdf_case("AB-007 ready", literals={0: {"AB-007": 1}})
    live = runner.run_pdf_fixture("docvortex", *case)
    assert live.failure is None
    reply = live.reply
    output = reply.output
    evidence, analysis = output.completeness
    interrupted = CompletenessLedger(
        unit_name="pdf_last_attempted_page",
        expected=1,
        attempted=1,
        completed=0,
        skipped=0,
        failed=1,
        reasons=(CAP,),
        verifiable=True,
    )
    partial = output.model_copy(
        update={
            "status": ProcessingState.PARTIAL,
            "warnings": (CAP,),
            "completeness": (
                evidence.model_copy(update={"completed": 0, "failed": 1, "reasons": (CAP,)}),
                analysis,
                interrupted,
            ),
            "blocks": (output.blocks[0].model_copy(update={"text": "AB-007"}),),
        }
    )
    install_control(runner, monkeypatch, case, reply._replace(output=partial))
    result = runner.run_pdf_fixture("docvortex", *case)
    assert result.failure is None and result.score.observed_status == "output_cap"
    (page,) = result.score.pages
    assert (
        page.status is None
        and page.edits.deletions == 6
        and page.critical_literals[0].observed == 1
    )


@pytest.mark.parametrize(
    "fault",
    [
        "draft",
        "source_hash",
        "source_bytes",
        "reference_page",
        "wrong_blank",
        "wrong_literal",
        "ambiguous_order",
        "overlapping_reference_markers",
    ],
)
def test_unverified_fixture_does_not_launch(runner, monkeypatch, fault):
    data, source, reference = pdf_case(
        "Alpha AB-007 Omega", "", literals={0: {"AB-007": 1}}, order={0: ["Alpha", "Omega"]}
    )
    (segment,) = reference["units"][0]["segments"]
    if fault == "draft":
        reference["annotation"]["status"] = "draft"
    elif fault == "source_hash":
        source["sha256"] = reference["source"]["sha256"] = "0" * 64
    elif fault == "source_bytes":
        data = data.replace(b"Alpha AB-007", b"Alpha AB-008")
        source["sha256"] = reference["source"]["sha256"] = hashlib.sha256(data).hexdigest()
    elif fault == "reference_page":
        segment["locator"]["page_number"] = 2
    elif fault == "wrong_blank":
        segment["structure"]["blank"] = True
    elif fault == "wrong_literal":
        segment["structure"]["critical_literals"]["AB-007"] = 2
    elif fault == "ambiguous_order":
        segment["structure"]["order_markers"] = ["Omega", "Alpha"]
    elif fault == "overlapping_reference_markers":
        segment["structure"]["order_markers"] = ["Alpha AB-007", "AB-007 Omega"]
    monkeypatch.setattr(
        runner, "run_fixture_worker", lambda *args, **kwargs: pytest.fail("worker started")
    )
    with pytest.raises(runner.ValidationError):
        runner.run_pdf_pair(data, source, reference)
