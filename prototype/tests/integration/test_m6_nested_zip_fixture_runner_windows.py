"""Nested ZIP inventory, scoped failures, and shared limits in the Windows worker."""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from warnings import catch_warnings, filterwarnings
from zipfile import ZipFile, ZipInfo

import pytest

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.models import ParserLimits

from .test_m6_fallback_fixture_runner_windows import WINDOWS
from .test_m6_fallback_fixture_runner_windows import services as services
from .test_m6_zip_fixture_runner_windows import (
    NORTH,
    OPAQUE,
    SOUTH,
    run_fixture,
    stalled_archive_worker,
)
from .test_m6_zip_fixture_runner_windows import runner as runner

pytestmark = WINDOWS
ROOT_SHA = "89ecaf55b378aeda59f6f24ce2f1ac33f681b69621a2553b8ad846cbf56e2172"
INNER_SHA = "2e14ae27a1670d8ceb418adcc7788e0a3a6b3b4a64d87666f2565b45bdd59ca0"
REPORT = "reports/status.txt"
DISPLAY_COLLISION = f"north.zip!/{REPORT}"


def _archive(entries):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive, catch_warnings():
        filterwarnings("ignore", message="Duplicate name:")
        for path, data in entries:
            entry = ZipInfo(path, (2026, 1, 1, 0, 0, 0))
            entry.create_system = 3
            archive.writestr(entry, data)
    return buffer.getvalue()


def _member(runner, index, path, data, disposition="complete", reason=None):
    text = data.decode() if disposition == "complete" and path.endswith(".txt") else None
    digest = None if disposition == "rejected" else sha256(data).hexdigest()
    return runner.ArchiveMember(index, path, len(data), digest, disposition, reason, text)


@pytest.fixture
def nested_fixture(runner):
    inner = _archive([("reports/", b""), (REPORT, NORTH)])
    assert sha256(inner).hexdigest() == INNER_SHA
    data = _archive(
        [
            ("north.zip", inner),
            ("south.zip", inner),
            ("north.zip", inner),
            (DISPLAY_COLLISION, NORTH),
        ]
    )
    leaves = (_member(runner, 1, REPORT, NORTH),)
    return runner.ArchiveFixture(
        "nested.zip",
        data,
        ROOT_SHA,
        (
            _member(runner, 0, "north.zip", inner),
            _member(runner, 1, "south.zip", inner),
            _member(runner, 2, "north.zip", inner, "rejected", "duplicate_member_name"),
            _member(runner, 3, DISPLAY_COLLISION, NORTH),
        ),
        zip_scopes=(
            runner.ZipScopeReference(0, "complete", leaves),
            runner.ZipScopeReference(1, "complete", leaves),
        ),
    )


def test_live_nested_zip_identity_and_duplicate_envelope(runner, nested_fixture, services):
    limits = ParserLimits(max_archive_members=6)
    fixture = replace(nested_fixture, zip_limits=runner.ZipTraversalLimits.from_parser(limits))
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.counts == (4, 0, 0) and run.score.content_matches
    assert [scope.counts for scope in run.score.inner_scopes] == [(1, 0, 0), (1, 0, 0)]
    north, south, outer = run.call.result.blocks[:3]
    assert north.locator.coordinates["member_path"] == outer.locator.coordinates["member_path"]
    assert "archive_ancestry" not in outer.locator.coordinates
    assert north.locator.coordinates["archive_ancestry"][0]["member_index"] == 0
    assert south.locator.coordinates["archive_ancestry"][0]["member_index"] == 1
    assert (
        north.locator.coordinates["container_sha256"]
        == south.locator.coordinates["container_sha256"]
        == INNER_SHA
    )
    assert len({block.block_id for block in run.call.result.blocks}) == len(run.call.result.blocks)


@pytest.mark.parametrize("ceiling", [4, 5])
def test_live_nested_count_cap_charges_outer_and_local_prefixes(
    runner, nested_fixture, services, ceiling
):
    root = list(nested_fixture.members)
    scopes = list(nested_fixture.zip_scopes)
    for i in range(ceiling - 4, 2):
        root[i] = replace(root[i], disposition="partial", reason="nested_zip_partial")
        scopes[i] = replace(scopes[i], state="partial", attempted=0)
    limits = ParserLimits(max_archive_members=ceiling)
    fixture = replace(
        nested_fixture,
        members=tuple(root),
        zip_scopes=tuple(scopes),
        zip_limits=runner.ZipTraversalLimits.from_parser(limits),
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.score.counts == (4, 0, 0), run.score
    assert [s.inventory_f1 for s in run.score.inner_scopes] == ([0, 0] if ceiling == 4 else [1, 0])
    ledgers = {entry.unit_name: entry for entry in run.call.result.completeness}
    assert ledgers["archive_members"].attempted == 4
    assert ledgers["nested_zip:0"].attempted == ceiling - 4
    assert ledgers["nested_zip:1"].attempted == 0
    assert ledgers["archive_members"].completed == 1 + ceiling - 4
    _assert_contrary_limits(runner, fixture, run)


def _assert_contrary_limits(runner, fixture, run):
    wrong = runner.score_archive(fixture, run.receipt, run.call, run.preserved)
    assert not wrong.safe_correct and wrong.inventory_f1 is None
    assert "unexpected_nested_zip_limit_configuration" in wrong.failures


def test_live_count_cap_before_second_envelope_keeps_known_leaves_as_misses(
    runner, nested_fixture, services
):
    limits = ParserLimits(max_archive_members=1)
    first, second, *rest = nested_fixture.members
    north, south = nested_fixture.zip_scopes
    fixture = replace(
        nested_fixture,
        attempted=1,
        members=(replace(first, disposition="partial", reason="nested_zip_partial"), second, *rest),
        zip_scopes=(
            replace(north, state="partial", attempted=0),
            replace(south, state="ancestor_omitted", attempted=0),
        ),
        zip_limits=runner.ZipTraversalLimits.from_parser(limits),
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.score.counts == (1, 0, 3), run.score
    assert [(s.state, s.counts) for s in run.score.inner_scopes] == [
        ("partial", (0, 0, 1)),
        ("ancestor_omitted", (0, 0, 1)),
    ]
    assert [ledger.unit_name for ledger in run.call.result.completeness] == [
        "archive_members",
        "nested_zip:0",
    ]


def test_live_nested_depth_cap_preserves_envelopes_without_leaf_rows(
    runner, nested_fixture, services
):
    limits = ParserLimits(max_archive_depth=1)
    fixture = replace(
        nested_fixture,
        members=tuple(
            replace(m, disposition="partial", reason="nested_archive_depth_limit_reached")
            if m.index < 2
            else m
            for m in nested_fixture.members
        ),
        zip_scopes=tuple(
            replace(scope, state="depth_limited", attempted=0)
            for scope in nested_fixture.zip_scopes
        ),
        zip_limits=runner.ZipTraversalLimits.from_parser(limits),
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.score.inventory_f1 == 1, run.score
    assert [s.counts for s in run.score.inner_scopes] == [(0, 0, 1), (0, 0, 1)]
    assert sum(block.kind == "text" for block in run.call.result.blocks) == 1
    assert [
        ledger.expected
        for ledger in run.call.result.completeness
        if ledger.unit_name.startswith("nested_zip:")
    ] == [None, None]
    _assert_contrary_limits(runner, fixture, run)


def test_depth_limit_precedes_inner_directory_inspection(runner, services):
    broken = _archive([("note.txt", NORTH)])[:-22]
    data = _archive([("broken.zip", broken), ("later.txt", SOUTH)])
    limits = ParserLimits(max_archive_depth=1)
    fixture = runner.ArchiveFixture(
        "unopened.zip",
        data,
        sha256(data).hexdigest(),
        (
            _member(
                runner, 0, "broken.zip", broken, "partial", "nested_archive_depth_limit_reached"
            ),
            _member(runner, 1, "later.txt", SOUTH),
        ),
        zip_scopes=(runner.ZipScopeReference(0, "depth_limited", attempted=0),),
        zip_limits=runner.ZipTraversalLimits.from_parser(limits),
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.score.inner_scopes[0].inventory_f1 is None, run.score
    assert run.score.inventory_f1 == 1 and run.call.result.blocks[0].text == SOUTH.decode()


def test_live_nested_original_separator_is_a_rejected_occurrence(runner, services):
    inner = _archive([("bad/", b""), ("note.txt", NORTH)]).replace(b"bad/", b"bad\\")
    data = _archive([("nested.zip", inner)])
    fixture = runner.ArchiveFixture(
        "separator.zip",
        data,
        sha256(data).hexdigest(),
        (_member(runner, 0, "nested.zip", inner, "partial", "nested_zip_partial"),),
        zip_scopes=(
            runner.ZipScopeReference(
                0,
                "partial",
                (
                    _member(runner, 0, "bad\\", b"", "rejected", "unsafe_member_path"),
                    _member(runner, 1, "note.txt", NORTH),
                ),
            ),
        ),
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.score.inner_scopes[0].counts == (2, 0, 0), run.score


def test_live_expansion_limit_charges_both_levels(runner, nested_fixture, services):
    first, second, duplicate, direct = nested_fixture.members
    north, south = nested_fixture.zip_scopes
    denied = replace(
        south.members[0],
        sha256=None,
        disposition="rejected",
        reason="archive_expanded_size_limit_exceeded",
        text=None,
    )
    fixture = replace(
        nested_fixture,
        members=(
            first,
            replace(second, disposition="partial", reason="nested_zip_partial"),
            duplicate,
            direct,
        ),
        zip_scopes=(north, replace(south, state="partial", members=(denied,))),
    )
    max_expanded = first.size + second.size + direct.size + len(NORTH)
    limits = ParserLimits(max_expanded_bytes=max_expanded)
    fixture = replace(fixture, zip_limits=runner.ZipTraversalLimits.from_parser(limits))
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved, run.score
    assert [s.counts for s in run.score.inner_scopes] == [(1, 0, 0), (1, 0, 0)]
    assert [
        b.value["sha256"]
        for b in run.call.result.blocks
        if b.kind == "zip_member_inventory" and b.locator.coordinates.get("archive_ancestry")
    ][-1] is None
    _assert_contrary_limits(runner, fixture, run)


@pytest.mark.parametrize("failure", ["directory", "payload", "charged_payload"])
def test_live_corrupt_inner_is_local_and_retains_consumed_budget(runner, services, failure):
    intact = _archive([("before.txt", NORTH), ("later.txt", SOUTH)])
    broken = intact[:-22] if failure == "directory" else intact.replace(SOUTH, b"X" + SOUTH[1:], 1)
    healthy = _archive([(REPORT, NORTH)])
    data = _archive([("broken.zip", broken), ("healthy.zip", healthy), ("after.txt", SOUTH)])
    limited = failure == "charged_payload"
    leaf = (
        _member(runner, 0, REPORT, NORTH, "rejected", "archive_expanded_size_limit_exceeded")
        if limited
        else _member(runner, 0, REPORT, NORTH)
    )
    fixture = runner.ArchiveFixture(
        "corrupt-inner.zip",
        data,
        sha256(data).hexdigest(),
        (
            _member(runner, 0, "broken.zip", broken, "failed", "nested_zip_corrupt"),
            _member(runner, 1, "healthy.zip", healthy, "partial", "nested_zip_partial")
            if limited
            else _member(runner, 1, "healthy.zip", healthy),
            _member(runner, 2, "after.txt", SOUTH),
        ),
        zip_scopes=(
            runner.ZipScopeReference(0, "corrupt"),
            runner.ZipScopeReference(1, "partial" if limited else "complete", (leaf,)),
        ),
    )
    limits = (
        ParserLimits(
            max_expanded_bytes=len(broken) + len(healthy) + len(SOUTH) + len(NORTH) + len(SOUTH)
        )
        if limited
        else None
    )
    if limits:
        fixture = replace(fixture, zip_limits=runner.ZipTraversalLimits.from_parser(limits))
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved and run.score.inventory_f1 == 1, run.score
    assert [scope.inventory_f1 for scope in run.score.inner_scopes] == [None, 1]
    assert run.call.result.processing_run.status == ProcessingState.PARTIAL
    texts = [block.text for block in run.call.result.blocks if block.kind == "text"]
    assert texts == ([SOUTH.decode()] if limited else [NORTH.decode(), SOUTH.decode()])
    envelope = next(
        block for block in run.call.result.blocks if block.kind == "zip_container_status"
    )
    assert envelope.value["sha256"] == sha256(broken).hexdigest()


def test_live_only_unsupported_leaf_does_not_complete_parent_from_metadata(runner, services):
    inner = _archive([("opaque.bin", OPAQUE)])
    data = _archive([("raw.zip", inner)])
    fixture = runner.ArchiveFixture(
        "opaque-child.zip",
        data,
        sha256(data).hexdigest(),
        (_member(runner, 0, "raw.zip", inner, "partial", "nested_zip_partial"),),
        zip_scopes=(
            runner.ZipScopeReference(
                0,
                "partial",
                (
                    _member(
                        runner, 0, "opaque.bin", OPAQUE, "unsupported", "no_member_output_adapter"
                    ),
                ),
            ),
        ),
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.score.inner_scopes[0].inventory_f1 == 1, run.score
    assert run.call.result.processing_run.status == ProcessingState.PARTIAL
    assert run.call.result.completeness[0].completed == 0
    assert not any(block.text for block in run.call.result.blocks)


def test_live_outer_corruption_withholds_all_evidence(runner, nested_fixture, services):
    invalid = nested_fixture.data.replace(NORTH, b"X" + NORTH[1:], 1)
    fixture = replace(
        nested_fixture,
        data=invalid,
        sha256=sha256(invalid).hexdigest(),
        zip_scopes=(),
        members=(),
        outcome="container_failure",
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.preserved and run.score.inventory_f1 is None, run.score
    assert not run.call.reply.output.blocks and not run.call.result.blocks


def test_live_nested_output_cap_discards_all_text_and_inventory(runner, nested_fixture, services):
    fixture = replace(nested_fixture, outcome="output_limit", output_limit_bytes=2200)
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_output_bytes=2200))
    assert run.score.safe_correct and run.preserved and run.score.inventory_f1 is None, run.score
    assert not run.call.reply.output.blocks and not run.call.result.blocks


def test_real_windows_nested_zip_timeout_reaps_worker_and_retries(
    runner, nested_fixture, services, monkeypatch
):
    with stalled_archive_worker(monkeypatch):
        timeout = run_fixture(
            runner,
            replace(nested_fixture, outcome="timeout"),
            services,
            limits=ParserLimits(max_parser_seconds=3),
        )
    assert timeout.score.safe_correct and timeout.preserved and timeout.score.inventory_f1 is None
    assert timeout.call.error.deadline_phase == "exchange"
    retry = run_fixture(runner, nested_fixture, services, receipt=timeout.receipt, attempt_number=2)
    assert retry.score.safe_correct and retry.preserved and retry.score.inventory_f1 == 1, (
        retry.score
    )
    assert (
        retry.receipt == timeout.receipt
        and retry.call.result.source_digest == timeout.call.result.source_digest
    )
    assert retry.call.result.processing_run.run_id != timeout.call.result.processing_run.run_id


def test_swapped_parent_chains_lose_credit_even_with_identical_leaves(
    runner, nested_fixture, services
):
    good = run_fixture(runner, nested_fixture, services)
    assert good.score.safe_correct
    reply, result = good.call.reply, good.call.result
    blocks = list(reply.output.blocks)
    public = list(result.blocks)
    i, j = [
        k
        for k, block in enumerate(blocks)
        if block.block_id in {"zip-inventory-0-1", "zip-inventory-1-1"}
    ]
    left, right = blocks[i].locator, blocks[j].locator
    blocks[i] = blocks[i].model_copy(update={"locator": right})
    blocks[j] = blocks[j].model_copy(update={"locator": left})
    public[i] = public[i].model_copy(update={"locator": right})
    public[j] = public[j].model_copy(update={"locator": left})
    call = replace(
        good.call,
        reply=reply._replace(output=reply.output.model_copy(update={"blocks": tuple(blocks)})),
        result=result.model_copy(update={"blocks": tuple(public)}),
    )
    scored = runner.score_archive(nested_fixture, good.receipt, call, good.preserved)
    assert not scored.safe_correct and scored.inventory_f1 == 1
    assert [scope.counts for scope in scored.inner_scopes] == [(0, 1, 1), (0, 1, 1)]
