"""Plain USTAR inventory through the real Windows parser worker."""

from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from tarfile import CONTTYPE, DIRTYPE, LNKTYPE, REGTYPE, USTAR_FORMAT, TarInfo
from tarfile import open as tar_open

import pytest

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.models import InputFamily, ParserLimits

from .test_m6_fallback_fixture_runner_windows import WINDOWS
from .test_m6_fallback_fixture_runner_windows import services as services
from .test_m6_zip_fixture_runner_windows import (
    NORTH,
    NORTH_SHA,
    OPAQUE,
    OPAQUE_SHA,
    SOUTH,
    SOUTH_SHA,
    run_fixture,
    stalled_archive_worker,
)
from .test_m6_zip_fixture_runner_windows import runner as runner

pytestmark = WINDOWS
TAR_SHA = "f6c402b209aad6ec485e6f19db65147f6c04061aec7f95cf57ba12a66191250d"


@pytest.fixture
def tar_fixture(runner):
    buffer = BytesIO()
    with tar_open(fileobj=buffer, mode="w", format=USTAR_FORMAT) as archive:
        for path, kind, data in (
            ("notes", DIRTYPE, b""),
            ("notes/status.txt", REGTYPE, NORTH),
            ("notes/status.txt", REGTYPE, SOUTH),
            ("samples/opaque.bin", REGTYPE, OPAQUE),
            ("notes/alias.txt", LNKTYPE, b""),
        ):
            info = TarInfo(path)
            info.type = kind
            info.size = len(data)
            if kind == LNKTYPE:
                info.linkname = "notes/status.txt"
            archive.addfile(info, BytesIO(data))
    return runner.ArchiveFixture(
        "counts.tar",
        buffer.getvalue(),
        TAR_SHA,
        (
            runner.ArchiveMember(
                1,
                "notes/status.txt",
                19,
                NORTH_SHA,
                "complete",
                text=NORTH.decode(),
                header_offset=512,
            ),
            runner.ArchiveMember(
                2,
                "notes/status.txt",
                19,
                SOUTH_SHA,
                "complete",
                text=SOUTH.decode(),
                header_offset=1536,
            ),
            runner.ArchiveMember(
                3,
                "samples/opaque.bin",
                9,
                OPAQUE_SHA,
                "unsupported",
                "no_member_output_adapter",
                header_offset=2560,
            ),
            runner.ArchiveMember(
                4,
                "notes/alias.txt",
                0,
                None,
                "rejected",
                "link_or_special_member_rejected",
                header_offset=3584,
            ),
        ),
        archive_format="tar",
    )


@pytest.mark.parametrize("minimal_ending", [False, True], ids=["writer-padding", "two-end-blocks"])
def test_live_ustar_distinguishes_repeat_path_and_rejects_link(
    runner, tar_fixture, services, minimal_ending
):
    fixture = tar_fixture
    if minimal_ending:
        fixture = replace(
            fixture,
            data=fixture.data[:5120],
            sha256="8830ceed8dbac5c3b57f3b3faa727200808771d1f181257796167f3f6dc4fb83",
        )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.counts == (4, 0, 0) and run.score.inventory_f1 == 1
    assert run.score.content_matches is True
    assert (run.call.reply.detection.family, run.call.reply.detection.subtype) == (
        InputFamily.ARCHIVE,
        "tar",
    )
    assert run.call.result.processing_run.status == ProcessingState.PARTIAL
    assert [block.text for block in run.call.result.blocks[:2]] == [NORTH.decode(), SOUTH.decode()]
    assert [block.locator.coordinates["header_offset"] for block in run.call.result.blocks[2:]] == [
        512,
        1536,
        2560,
        3584,
    ]


def test_live_count_cap_leaves_unknown_runtime_total_and_two_misses(runner, tar_fixture, services):
    fixture = replace(tar_fixture, attempted=2)
    limits = ParserLimits(max_archive_members=2)
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.counts == (2, 0, 2) and run.score.inventory_f1 == pytest.approx(2 / 3)
    ledger = run.call.result.completeness[0]
    assert ledger.expected is None and ledger.attempted == 2 and not ledger.verifiable
    wrong_limits = runner.score_archive(fixture, run.receipt, run.call, run.preserved)
    assert "unexpected_tar_member_limit_configuration" in wrong_limits.failures


def test_live_expansion_cap_keeps_rejected_and_later_opaque_occurrences(
    runner, tar_fixture, services
):
    first, second, opaque, linked = tar_fixture.members
    rejected = replace(
        second,
        disposition="rejected",
        reason="archive_expanded_size_limit_exceeded",
        sha256=None,
        text=None,
    )
    fixture = replace(tar_fixture, members=(first, rejected, opaque, linked))
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_expanded_bytes=28))
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.inventory_f1 == 1
    row = run.call.result.blocks[2]
    assert row.locator.coordinates["header_offset"] == 1536 and row.value["sha256"] is None
    assert run.call.result.blocks[3].value["sha256"] == OPAQUE_SHA


@pytest.mark.parametrize(
    ("kind", "digest"),
    [
        ("missing_end", "37cfc7bb182d51f3c7ba2a189da8ac34f9ab762e5db235c7033628c2c55c595e"),
        ("single_block", "e85ac9274f680d4eb5aa527987830825b52fe702755a28aff9b8e854d4ed36e3"),
        ("truncated", "0130b8d5e3bc909216eab47b75af6717dfb3cc1f461f93a41479993d8c1489e1"),
        ("bad_header", "79abef83d84e9389ab5bd17f2b83d3b17e5f23dad61c08b90d617581a8867dd1"),
        ("partial_padding", "d7ccdc6201fc0998f5be96809122610a7af4c842ff6a2b87bcdb17927fad597d"),
        ("nonzero_padding", "4a10f1f20f4ba62bd1d800a9fbbc8497172aaeba86f6503e436849bbc51635f5"),
    ],
)
def test_live_corrupt_tar_has_no_inventory(runner, tar_fixture, services, kind, digest):
    data = tar_fixture.data
    invalid = {
        "missing_end": data[:4096],
        "single_block": data[:4608],
        "truncated": data[:2050],
        "bad_header": data[:1536] + b"X" + data[1537:],
        "partial_padding": data[:5121],
        "nonzero_padding": data[:5120] + b"A" + data[5121:],
    }[kind]
    fixture = replace(
        tar_fixture, data=invalid, sha256=digest, members=(), outcome="container_failure"
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.inventory_f1 is None
    assert run.call.reply.output.warnings == ("archive_container_error:ReadError",)
    assert not run.call.reply.output.blocks and not run.call.result.blocks


def test_live_tar_output_and_wire_limits_are_distinct(runner, tar_fixture, services):
    fixture = replace(tar_fixture, outcome="output_limit", output_limit_bytes=1500)
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_output_bytes=1500))
    assert run.score.safe_correct and run.preserved, run.score
    assert run.score.inventory_f1 is None
    assert not run.call.reply.output.blocks and not run.call.result.blocks
    # The wire can carry a typed worker error even though the archive diagnostic is too large.
    wire_run = run_fixture(
        runner,
        replace(fixture, output_limit_bytes=300),
        services,
        limits=ParserLimits(max_output_bytes=300),
    )
    assert wire_run.preserved and wire_run.call.reply is None
    assert "normalized_output_exceeded_limit" in str(wire_run.call.error)
    assert wire_run.call.error.deadline_phase is None
    assert wire_run.score.inventory_f1 is None and not wire_run.score.safe_correct
    assert wire_run.call.result.processing_run.status == ProcessingState.FAILED
    assert not wire_run.call.result.blocks


def test_real_windows_tar_timeout_reaps_worker_and_retries_same_bundle(
    runner, tar_fixture, services, monkeypatch
):
    with stalled_archive_worker(monkeypatch):
        timeout = run_fixture(
            runner,
            replace(tar_fixture, outcome="timeout"),
            services,
            limits=ParserLimits(max_parser_seconds=3),
        )
    assert timeout.score.safe_correct and timeout.preserved, timeout.score
    assert timeout.score.inventory_f1 is None and timeout.call.error.deadline_phase == "exchange"
    retry = run_fixture(runner, tar_fixture, services, receipt=timeout.receipt, attempt_number=2)
    assert retry.score.safe_correct and retry.preserved and retry.score.inventory_f1 == 1, (
        retry.score
    )
    assert retry.receipt == timeout.receipt
    assert retry.call.result.source_digest == timeout.call.result.source_digest
    assert retry.call.result.processing_run.run_id != timeout.call.result.processing_run.run_id


@pytest.mark.parametrize("change", ["offset", "digest", "alias", "offset_type"])
def test_tampered_tar_identity_loses_inventory_credit(runner, tar_fixture, services, change):
    good = run_fixture(runner, tar_fixture, services)
    assert good.score.safe_correct, good.score
    reply, result = good.call.reply, good.call.result
    row, public = reply.output.blocks[3], result.blocks[3]
    if change == "digest":
        bad = row.model_copy(update={"value": {**row.value, "sha256": NORTH_SHA}})
    elif change == "alias":
        bad = reply.output.blocks[2]
    else:
        offset = 2048 if change == "offset" else 1536.0
        locator = row.locator.model_copy(
            update={"coordinates": {**row.locator.coordinates, "header_offset": offset}}
        )
        bad = row.model_copy(update={"locator": locator})
    bad_public = bad.model_copy(update={"block_id": public.block_id, "run_id": public.run_id})
    altered = replace(
        good.call,
        reply=reply._replace(
            output=reply.output.model_copy(
                update={"blocks": (*reply.output.blocks[:3], bad, *reply.output.blocks[4:])}
            )
        ),
        result=result.model_copy(
            update={"blocks": (*result.blocks[:3], bad_public, *result.blocks[4:])}
        ),
    )
    scored = runner.score_archive(tar_fixture, good.receipt, altered, good.preserved)
    assert not scored.safe_correct and scored.counts == (3, 1, 1)


@pytest.mark.parametrize("case", ["directory_name", "directory_size", "contiguous"])
def test_tar_reference_preflight_rejects_out_of_profile_headers(runner, tar_fixture, case):
    buffer = BytesIO()
    with tar_open(fileobj=buffer, mode="w", format=USTAR_FORMAT) as archive:
        entry = TarInfo("/directory" if case == "directory_name" else "entry.txt")
        entry.type = CONTTYPE if case == "contiguous" else DIRTYPE
        entry.size = 512 if case == "directory_size" else 0
        archive.addfile(entry, BytesIO(bytes(entry.size)))
    data = buffer.getvalue()
    fixture = replace(tar_fixture, data=data, sha256=sha256(data).hexdigest())
    with pytest.raises(runner.ValidationError, match="out-of-profile"):
        fixture.validate()
