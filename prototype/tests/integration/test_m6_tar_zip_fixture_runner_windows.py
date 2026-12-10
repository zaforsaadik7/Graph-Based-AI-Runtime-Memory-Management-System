"""Scoring cross-format archive occurrences through the Windows baseline worker."""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from tarfile import DIRTYPE, REGTYPE, USTAR_FORMAT, TarInfo
from tarfile import open as tar_open
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import pytest

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.models import InputFamily, ParserLimits

from .test_m6_fallback_fixture_runner_windows import WINDOWS
from .test_m6_fallback_fixture_runner_windows import services as services
from .test_m6_nested_zip_fixture_runner_windows import REPORT, _archive
from .test_m6_zip_fixture_runner_windows import (
    NORTH,
    OPAQUE,
    SOUTH,
    run_fixture,
    stalled_archive_worker,
)
from .test_m6_zip_fixture_runner_windows import runner as runner

pytestmark = WINDOWS
ZIP_PATH = "reports.zip"
AFTER = "after.txt"


def _ustar(*files):
    buffer = BytesIO()
    with tar_open(fileobj=buffer, mode="w", format=USTAR_FORMAT) as archive:
        directory = TarInfo("data")
        directory.type = DIRTYPE
        archive.addfile(directory)
        for name, payload in files:
            entry = TarInfo(name)
            entry.type = REGTYPE
            entry.size = len(payload)
            archive.addfile(entry, BytesIO(payload))
    return buffer.getvalue()


def _root(runner, index, offset, name, payload, *, disposition="complete", reason=None):
    return runner.ArchiveMember(
        index,
        name,
        len(payload),
        None if disposition == "rejected" else sha256(payload).hexdigest(),
        disposition,
        reason,
        payload.decode() if name.endswith(".txt") and disposition == "complete" else None,
        header_offset=offset,
    )


def _fixture(runner, data, members, scopes, **kwargs):
    return runner.ArchiveFixture(
        "nested.tar",
        data,
        sha256(data).hexdigest(),
        members,
        archive_format="tar",
        zip_scopes=scopes,
        **kwargs,
    )


@pytest.fixture
def mixed(runner):
    inner = _archive([(REPORT, NORTH)])
    data = _ustar((ZIP_PATH, inner), (ZIP_PATH, inner), (AFTER, SOUTH))
    assert (
        sha256(inner).hexdigest()
        == "4b61a14c55a18b68bd5a5016fbcafce735233689df82e150de718f7490f44e69"
    )
    assert (
        sha256(data).hexdigest()
        == "5bb7e41fdd1180960538601c2f5a9458679d4ba0808f1a1bebf46da110f909cf"
    )
    leaf = runner.ArchiveMember(
        0, REPORT, len(NORTH), sha256(NORTH).hexdigest(), "complete", text=NORTH.decode()
    )
    return _fixture(
        runner,
        data,
        (
            _root(runner, 1, 512, ZIP_PATH, inner),
            _root(runner, 2, 1536, ZIP_PATH, inner),
            _root(runner, 3, 2560, AFTER, SOUTH),
        ),
        (
            runner.ZipScopeReference(1, "complete", (leaf,)),
            runner.ZipScopeReference(2, "complete", (leaf,)),
        ),
    )


def _limited(runner, fixture, limits, **kwargs):
    return replace(fixture, zip_limits=runner.ZipTraversalLimits.from_parser(limits), **kwargs)


def _scope_blocks(run):
    return [b for b in run.call.result.blocks if b.kind == "zip_container_status"]


def test_live_tar_paths_repeat_and_inner_positions_remain_distinct(runner, mixed, services):
    run = run_fixture(runner, mixed, services)
    assert run.preserved and run.score.safe_correct, run.score
    assert run.score.counts == (3, 0, 0)
    assert [scope.counts for scope in run.score.inner_scopes] == [(1, 0, 0), (1, 0, 0)]
    assert (
        run.call.reply.detection.family == InputFamily.ARCHIVE
        and run.call.reply.detection.subtype == "tar"
    )
    assert run.call.result.processing_run.status == ProcessingState.COMPLETE
    first, second, sibling = run.call.result.blocks[:3]
    assert first.text == second.text == NORTH.decode() and sibling.text == SOUTH.decode()
    assert first.locator.coordinates["archive_ancestry"] == [
        {"member_path": ZIP_PATH, "member_index": 1, "header_offset": 512},
        {"member_path": REPORT, "member_index": 0},
    ]
    assert second.locator.coordinates["archive_ancestry"][0]["header_offset"] == 1536
    assert (
        first.locator.coordinates["container_sha256"]
        == second.locator.coordinates["container_sha256"]
        == mixed.members[0].sha256
    )
    assert {item.unit_name for item in run.call.result.completeness} >= {
        "archive_members",
        "nested_zip:tar-512",
        "nested_zip:tar-1536",
    }


def test_cross_format_parent_offset_swap_loses_credit(runner, mixed, services):
    good = run_fixture(runner, mixed, services)
    assert good.score.safe_correct
    reply, result = good.call.reply, good.call.result
    raw, public = list(reply.output.blocks), list(result.blocks)
    for index, block in enumerate(raw):
        if block.block_id not in {"zip-inventory-tar-512-0", "zip-inventory-tar-1536-0"}:
            continue
        coords = dict(block.locator.coordinates)
        parent, leaf = coords["archive_ancestry"]
        coords["archive_ancestry"] = [
            {**parent, "header_offset": 2048 - parent["header_offset"]},
            leaf,
        ]
        locator = block.locator.model_copy(update={"coordinates": coords})
        raw[index] = block.model_copy(update={"locator": locator})
        public[index] = public[index].model_copy(update={"locator": locator})
    call = replace(
        good.call,
        reply=reply._replace(output=reply.output.model_copy(update={"blocks": tuple(raw)})),
        result=result.model_copy(update={"blocks": tuple(public)}),
    )
    score = runner.score_archive(mixed, good.receipt, call, good.preserved)
    assert not score.safe_correct and score.inventory_f1 == 1
    assert [scope.counts for scope in score.inner_scopes] == [(0, 1, 1), (0, 1, 1)]


def test_full_receipt_cannot_pass_a_matching_but_impossible_count_cap(runner, mixed, services):
    full = run_fixture(runner, mixed, services)
    limits = ParserLimits(max_archive_members=3)
    fixture = _limited(runner, mixed, limits)
    score = runner.score_archive(fixture, full.receipt, full.call, full.preserved, limits=limits)
    assert not score.safe_correct and score.inventory_f1 is None
    assert "mixed_zip_reference_exceeds_applied_budget" in score.failures


def test_mixed_inner_opaque_leaf_stays_in_inventory(runner, services):
    inner = _archive([(REPORT, NORTH), ("opaque.bin", OPAQUE)])
    data = _ustar((ZIP_PATH, inner))
    fixture = _fixture(
        runner,
        data,
        (
            _root(
                runner, 1, 512, ZIP_PATH, inner, disposition="partial", reason="nested_zip_partial"
            ),
        ),
        (
            runner.ZipScopeReference(
                1,
                "partial",
                (
                    runner.ArchiveMember(
                        0,
                        REPORT,
                        len(NORTH),
                        sha256(NORTH).hexdigest(),
                        "complete",
                        text=NORTH.decode(),
                    ),
                    runner.ArchiveMember(
                        1,
                        "opaque.bin",
                        len(OPAQUE),
                        sha256(OPAQUE).hexdigest(),
                        "unsupported",
                        "no_member_output_adapter",
                    ),
                ),
            ),
        ),
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.score.inner_scopes[0].counts == (2, 0, 0), run.score
    assert [block.text for block in run.call.result.blocks if block.text] == [NORTH.decode()]


@pytest.mark.parametrize("cap", [1, 4, 5])
def test_tar_first_shared_count_and_exact_limit(runner, mixed, services, cap):
    limits = ParserLimits(max_archive_members=cap)
    root = list(mixed.members)
    scopes = list(mixed.zip_scopes)
    if cap == 1:
        root[0] = replace(root[0], disposition="partial", reason="nested_zip_partial")
        scopes[0] = replace(scopes[0], state="partial", attempted=0)
        scopes[1] = replace(scopes[1], state="ancestor_omitted", attempted=0)
    if cap == 4:
        root[1] = replace(root[1], disposition="partial", reason="nested_zip_partial")
        scopes[1] = replace(scopes[1], state="partial", attempted=0)
    fixture = _limited(
        runner, mixed, limits, members=tuple(root), zip_scopes=tuple(scopes), attempted=min(cap, 3)
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.counts == ((1, 0, 2) if cap == 1 else (3, 0, 0))
    assert [scope.inventory_f1 for scope in run.score.inner_scopes] == {
        1: [0, 0],
        4: [1, 0],
        5: [1, 1],
    }[cap]
    assert run.call.result.completeness[0].expected == (None if cap == 1 else 3)
    assert len(_scope_blocks(run)) == (1 if cap == 1 else 2)
    contrary = runner.score_archive(fixture, run.receipt, run.call, run.preserved)
    assert not contrary.safe_correct and contrary.inventory_f1 is None
    if cap in {4, 5}:
        reply, result = run.call.reply, run.call.result
        output = reply.output
        warning = f"archive_member:{ZIP_PATH}:archive_member_limit_exceeded"
        warnings = (
            tuple(item for item in output.warnings if item != warning)
            if cap == 4
            else (*output.warnings, warning)
        )
        ledgers = (
            output.completeness[0].model_copy(update={"reasons": warnings}),
            *output.completeness[1:],
        )
        altered = replace(
            run.call,
            reply=reply._replace(
                output=output.model_copy(update={"warnings": warnings, "completeness": ledgers})
            ),
            result=result.model_copy(
                update={
                    "completeness": ledgers,
                    "processing_run": result.processing_run.model_copy(
                        update={"warnings": (*result.detection.warnings, *warnings)}
                    ),
                }
            ),
        )
        score = runner.score_archive(fixture, run.receipt, altered, run.preserved, limits=limits)
        assert not score.safe_correct and "wrong_outer_scoped_zip_cap_warnings" in score.failures


def test_depth_reference_requires_zip_route_for_renamed_package(runner):
    office = _archive([("[Content_Types].xml", b"<Types/>"), ("word/document.xml", b"<document/>")])
    limits = ParserLimits(max_archive_depth=1)
    scope = runner.ZipScopeReference(1, "depth_limited", attempted=0)
    for name, depth_allowed in (("report.bin", False), ("report.zip", True)):
        data = _ustar((name, office))
        member = _root(runner, 1, 512, name, office, disposition="partial", reason=scope.reason)
        fixture = _fixture(
            runner,
            data,
            (member,),
            (scope,),
            zip_limits=runner.ZipTraversalLimits.from_parser(limits),
        )
        fixture.validate()
        assert runner._mixed_limits_match_reference(fixture, limits) is depth_allowed


@pytest.mark.parametrize("reject_envelope", [False, True])
def test_expansion_counts_tar_payload_and_zip_members(runner, mixed, services, reject_envelope):
    first, second, sibling = mixed.members
    north, south = mixed.zip_scopes
    cap = first.size + sibling.size + south.members[0].size
    if reject_envelope:
        second = replace(
            second,
            disposition="rejected",
            reason="archive_expanded_size_limit_exceeded",
            sha256=None,
        )
        south = replace(south, state="ancestor_rejected", attempted=0)
    else:
        cap += second.size
        second = replace(second, disposition="partial", reason="nested_zip_partial")
        denied = replace(
            south.members[0],
            disposition="rejected",
            reason="archive_expanded_size_limit_exceeded",
            sha256=None,
            text=None,
        )
        south = replace(south, state="partial", members=(denied,))
    limits = ParserLimits(max_expanded_bytes=cap)
    fixture = _limited(
        runner, mixed, limits, members=(first, second, sibling), zip_scopes=(north, south)
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.score.inventory_f1 == 1, run.score
    assert [scope.inventory_f1 for scope in run.score.inner_scopes] == (
        [1, 0] if reject_envelope else [1, 1]
    )
    assert len(_scope_blocks(run)) == (1 if reject_envelope else 2)


def test_zip_ratio_is_applied_to_leaf_not_tar_envelope(runner, services):
    raw = b"word " * 100
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        info = ZipInfo(REPORT, (2026, 1, 1, 0, 0, 0))
        archive.writestr(info, raw, compress_type=ZIP_DEFLATED)
    inner = buffer.getvalue()
    data = _ustar((ZIP_PATH, inner), (AFTER, SOUTH))
    limits = ParserLimits(max_compression_ratio=2)
    fixture = _fixture(
        runner,
        data,
        (
            _root(
                runner, 1, 512, ZIP_PATH, inner, disposition="partial", reason="nested_zip_partial"
            ),
            _root(runner, 2, 1536, AFTER, SOUTH),
        ),
        (
            runner.ZipScopeReference(
                1,
                "partial",
                (
                    runner.ArchiveMember(
                        0,
                        REPORT,
                        len(raw),
                        None,
                        "rejected",
                        "archive_compression_ratio_limit_exceeded",
                    ),
                ),
            ),
        ),
        zip_limits=runner.ZipTraversalLimits.from_parser(limits),
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.score.inner_scopes[0].inventory_f1 == 1, run.score
    assert _scope_blocks(run)[0].value["sha256"] == sha256(inner).hexdigest()


@pytest.mark.parametrize("damage", ["directory", "payload", "count", "depth"])
def test_bad_inner_zip_stays_local_and_charges_failed_reads(runner, services, damage):
    intact = _archive([("first.txt", NORTH), ("second.txt", SOUTH)])
    broken = (
        intact.replace(SOUTH, b"X" + SOUTH[1:], 1)
        if damage in {"count", "payload"}
        else intact[:-22]
    )
    healthy = _archive([(REPORT, NORTH)])
    data = _ustar((ZIP_PATH, broken), (ZIP_PATH, healthy), (AFTER, SOUTH))
    if damage == "depth":
        limits = ParserLimits(max_archive_depth=1)
        state, disposition, reason = (
            "depth_limited",
            "partial",
            "nested_archive_depth_limit_reached",
        )
        leaf = runner.ArchiveMember(
            0, REPORT, len(NORTH), sha256(NORTH).hexdigest(), "complete", text=NORTH.decode()
        )
        other = runner.ZipScopeReference(2, "depth_limited", (leaf,), attempted=0)
        other_reason = reason
    elif damage == "payload":
        limits = ParserLimits(
            max_expanded_bytes=len(broken) + len(healthy) + len(SOUTH) + len(NORTH) + len(SOUTH)
        )
        state, disposition, reason = "corrupt", "failed", "nested_zip_corrupt"
        leaf = runner.ArchiveMember(
            0, REPORT, len(NORTH), None, "rejected", "archive_expanded_size_limit_exceeded"
        )
        other = runner.ZipScopeReference(2, "partial", (leaf,))
        other_reason = "nested_zip_partial"
    else:
        limits = ParserLimits(max_archive_members=5) if damage == "count" else ParserLimits()
        state, disposition, reason = "corrupt", "failed", "nested_zip_corrupt"
        leaf = runner.ArchiveMember(
            0, REPORT, len(NORTH), sha256(NORTH).hexdigest(), "complete", text=NORTH.decode()
        )
        other = (
            runner.ZipScopeReference(2, "partial", (leaf,), attempted=0)
            if damage == "count"
            else runner.ZipScopeReference(2, "complete", (leaf,))
        )
        other_reason = other.reason
    fixture = _fixture(
        runner,
        data,
        (
            _root(runner, 1, 512, ZIP_PATH, broken, disposition=disposition, reason=reason),
            _root(
                runner,
                2,
                1536,
                ZIP_PATH,
                healthy,
                disposition="complete" if other_reason is None else "partial",
                reason=other_reason,
            ),
            _root(runner, 3, 2560, AFTER, SOUTH),
        ),
        (
            runner.ZipScopeReference(1, state, attempted=0 if state == "depth_limited" else None),
            other,
        ),
        zip_limits=runner.ZipTraversalLimits.from_parser(limits),
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.inventory_f1 == 1 and run.score.inner_scopes[0].inventory_f1 is None
    assert _scope_blocks(run)[0].value["sha256"] == sha256(broken).hexdigest()
    assert [b.text for b in run.call.result.blocks if b.kind == "text"] == (
        [NORTH.decode(), SOUTH.decode()] if damage == "directory" else [SOUTH.decode()]
    )
    if damage == "payload":
        unreachable = ParserLimits(max_archive_members=3)
        unreachable_fixture = _limited(runner, fixture, unreachable)
        score = runner.score_archive(
            unreachable_fixture, run.receipt, run.call, run.preserved, limits=unreachable
        )
        assert (
            not score.safe_correct
            and "mixed_zip_reference_exceeds_applied_budget" in score.failures
        )


def test_unsupported_inner_compression_reports_local_unavailability(runner, services):
    # A synthetic archive whose local and directory compression flags name an unsupported method.
    inner = bytearray(_archive([(REPORT, NORTH)]))
    central = inner.index(b"PK\x01\x02")
    inner[8:10] = (99).to_bytes(2, "little")
    inner[central + 10 : central + 12] = (99).to_bytes(2, "little")
    inner = bytes(inner)
    data = _ustar((ZIP_PATH, inner), (AFTER, SOUTH))
    fixture = _fixture(
        runner,
        data,
        (
            _root(
                runner,
                1,
                512,
                ZIP_PATH,
                inner,
                disposition="unsupported",
                reason="nested_zip_feature_unsupported",
            ),
            _root(runner, 2, 1536, AFTER, SOUTH),
        ),
        (runner.ZipScopeReference(1, "unsupported"),),
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.preserved and run.score.inventory_f1 == 1, run.score
    assert run.score.inner_scopes[0].inventory_f1 is None
    assert run.call.result.blocks[0].text == SOUTH.decode()


@pytest.mark.parametrize(
    ("hidden", "damage"), [(False, "header"), (True, "header"), (True, "payload")]
)
def test_outer_tar_corruption_or_unverified_capped_tail(runner, mixed, services, hidden, damage):
    data = mixed.data[:2560] + b"X" + mixed.data[2561:] if damage == "header" else mixed.data[:2049]
    if hidden:
        limits = ParserLimits(max_archive_members=1)
        first = replace(mixed.members[0], disposition="partial", reason="nested_zip_partial")
        scope = replace(mixed.zip_scopes[0], state="partial", attempted=0)
        fixture = _limited(
            runner,
            mixed,
            limits,
            data=data,
            sha256=sha256(data).hexdigest(),
            members=(first,),
            zip_scopes=(scope,),
            attempted=1,
            outcome="unverified_tail",
        )
    else:
        limits = ParserLimits()
        fixture = _fixture(runner, data, (), (), outcome="container_failure")
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved and run.score.inventory_f1 is None, run.score
    if hidden:
        assert run.score.inner_scopes[0].inventory_f1 is None
        assert run.call.result.completeness[0].expected is None
        assert len(_scope_blocks(run)) == 1
    else:
        assert not run.call.result.blocks and not run.call.reply.output.blocks
        score = runner.score_archive(
            fixture,
            run.receipt,
            run.call,
            run.preserved,
            limits=ParserLimits(max_archive_members=1),
        )
        assert (
            not score.safe_correct
            and "tar_container_failure_outside_reachable_scan" in score.failures
        )


@pytest.mark.parametrize("ceiling", [300, 1800])
def test_cross_format_output_and_wire_caps_return_no_blocks(runner, mixed, services, ceiling):
    fixture = replace(mixed, outcome="output_limit", output_limit_bytes=ceiling)
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_output_bytes=ceiling))
    assert run.preserved and run.score.inventory_f1 is None and not run.call.result.blocks
    if ceiling == 300:
        assert run.call.reply is None and "normalized_output_exceeded_limit" in str(run.call.error)
    else:
        assert run.score.safe_correct and not run.call.reply.output.blocks


def test_real_windows_tar_zip_timeout_reaps_worker_and_retries(
    runner, mixed, services, monkeypatch
):
    with stalled_archive_worker(monkeypatch):
        timeout = run_fixture(
            runner,
            replace(mixed, outcome="timeout"),
            services,
            limits=ParserLimits(max_parser_seconds=3),
        )
    assert timeout.score.safe_correct and timeout.preserved and timeout.score.inventory_f1 is None
    assert timeout.call.error.deadline_phase == "exchange"
    retry = run_fixture(runner, mixed, services, receipt=timeout.receipt, attempt_number=2)
    assert retry.score.safe_correct and retry.preserved and retry.score.inventory_f1 == 1, (
        retry.score
    )
    assert (
        retry.receipt == timeout.receipt
        and retry.call.result.source_digest == timeout.call.result.source_digest
    )
    assert retry.call.result.processing_run.run_id != timeout.call.result.processing_run.run_id
