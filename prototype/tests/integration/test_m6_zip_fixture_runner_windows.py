"""Flat ZIP inventory and output caps through the actual M5/M6 worker path."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from warnings import catch_warnings, filterwarnings
from zipfile import ZipFile, ZipInfo

import pytest

from memory_service.core.contracts import Operation, ProcessingState
from memory_service.core.neo4j_storage import stable_application_id
from memory_service.core.parsing import isolated
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.parsing.registry import build_default_registry
from memory_service.core.parsing.service import ParserService
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID

from .test_m6_fallback_fixture_runner_windows import SCOPE, WINDOWS
from .test_m6_fallback_fixture_runner_windows import services as services
from .test_m6_source_intake_integration import _caller

pytestmark = WINDOWS
NORTH = b"North inventory: 7\n"
SOUTH = b"South inventory: 0\n"
OPAQUE = b"\x00\xffopaque\x01"
BUNDLE_SHA = "3b0ad3525c5aea30bb0d39326613c7173f55ea17bb084bb56e7e49d279215353"
NORTH_SHA = "622a70409e9bd70042104e51539211f47539967e4367ebfb61d27d6e905dded4"
SOUTH_SHA = "9b9eb8f355fd76e3b71bddef8feb9cf20603f6c1679e4804bbec1fec5cd277bf"
OPAQUE_SHA = "206bd253fa3a66196f5b4ca6e26771572f8beaf3cb73676ba58cda067e4d5081"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_archive_fixture

    return run_m6_archive_fixture


@pytest.fixture
def inventory_fixture(runner):
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive, catch_warnings():
        filterwarnings("ignore", message="Duplicate name:")
        for name, data in (
            ("notes/", b""),
            ("notes/report.txt", NORTH),
            ("other/report.txt", SOUTH),
            ("raw/sample.bin", OPAQUE),
            ("notes/report.txt", b"ignore duplicate\n"),
        ):
            info = ZipInfo(name, (2026, 1, 1, 0, 0, 0))
            info.create_system = 3
            archive.writestr(info, data)
    return runner.ArchiveFixture(
        "counts.zip",
        buffer.getvalue(),
        BUNDLE_SHA,
        (
            runner.ArchiveMember(
                1, "notes/report.txt", 19, NORTH_SHA, "complete", text=NORTH.decode()
            ),
            runner.ArchiveMember(
                2, "other/report.txt", 19, SOUTH_SHA, "complete", text=SOUTH.decode()
            ),
            runner.ArchiveMember(
                3, "raw/sample.bin", 9, OPAQUE_SHA, "unsupported", "no_member_output_adapter"
            ),
            runner.ArchiveMember(
                4, "notes/report.txt", 17, None, "rejected", "duplicate_member_name"
            ),
        ),
    )


def run_fixture(runner, fixture, services, *, limits=None, receipt=None, attempt_number=1):
    intake, _ = services
    parser = ParserService(intake, build_default_registry(), limits=limits)
    return runner.run_archive_fixture(
        fixture,
        parser,
        writer=_caller(Operation.MEMORY_WRITE),
        reader=_caller(Operation.RECORD_READ),
        scope_id=SCOPE,
        receipt=receipt,
        attempt_number=attempt_number,
    )


def test_live_flat_zip_preserves_four_occurrences(runner, inventory_fixture, services):
    run = run_fixture(runner, inventory_fixture, services)
    assert run.score.safe_correct and run.preserved, run
    assert run.score.counts == (4, 0, 0) and run.score.inventory_f1 == 1
    assert run.score.content_matches is True
    assert run.call.result.processing_run.status == ProcessingState.PARTIAL
    assert [block.text for block in run.call.result.blocks[:2]] == [NORTH.decode(), SOUTH.decode()]
    assert [b.locator.coordinates["member_index"] for b in run.call.result.blocks[2:]] == [
        1,
        2,
        3,
        4,
    ]


def test_live_count_cap_does_not_fabricate_skipped_rows(runner, inventory_fixture, services):
    fixture = replace(inventory_fixture, attempted=2)
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_archive_members=2))
    assert run.score.safe_correct and run.preserved, run
    assert run.score.counts == (2, 0, 2) and run.score.inventory_f1 == pytest.approx(2 / 3)
    reply, result = run.call.reply, run.call.result
    old = reply.output.blocks[-1]
    skipped = fixture.members[2]
    forged = old.model_copy(
        update={
            "block_id": "zip-inventory-3",
            "value": skipped.value(),
            "locator": old.locator.model_copy(update={"coordinates": skipped.coordinates()}),
        }
    )
    rebound_id = stable_application_id(
        "parse-block",
        result.source_id,
        result.processing_run.run_id,
        str(len(result.blocks)),
        "isolated-parser-worker",
        reply.adapter_version,
    )
    public = forged.model_copy(
        update={"block_id": rebound_id, "run_id": result.processing_run.run_id}
    )
    altered = replace(
        run.call,
        reply=reply._replace(
            output=reply.output.model_copy(update={"blocks": (*reply.output.blocks, forged)})
        ),
        result=result.model_copy(
            update={
                "blocks": (*result.blocks, public),
                "processing_run": result.processing_run.model_copy(
                    update={"output_ids": (*result.processing_run.output_ids, rebound_id)}
                ),
            }
        ),
    )
    scored = runner.score_archive(fixture, run.receipt, altered, run.preserved)
    assert scored.counts == (2, 1, 2) and not scored.safe_correct


def test_live_expansion_cap_reports_rejected_entry_with_no_hash(
    runner, inventory_fixture, services
):
    first, second, opaque, duplicate = inventory_fixture.members
    rejected = replace(
        second,
        disposition="rejected",
        reason="archive_expanded_size_limit_exceeded",
        sha256=None,
        text=None,
    )
    fixture = replace(inventory_fixture, members=(first, rejected, opaque, duplicate))
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_expanded_bytes=28))
    assert run.score.safe_correct and run.preserved, run
    assert run.score.inventory_f1 == 1
    raw = run.call.reply.output.blocks
    assert raw[2].locator.coordinates["member_index"] == 2 and raw[2].value["sha256"] is None
    assert raw[3].value["sha256"] == OPAQUE_SHA


@pytest.mark.parametrize("outcome", ["malformed", "container_failure", "output_limit"])
def test_live_diagnostics_leave_inventory_unavailable(runner, inventory_fixture, services, outcome):
    limits = None
    if outcome == "malformed":
        data = b"PK\x03\x04fixture only"
        digest = "5848d561adffde4fb063a3e1883e6004595518e1c6b0e3c061b79f4394191980"
    elif outcome == "container_failure":
        data = inventory_fixture.data.replace(NORTH, b"X" + NORTH[1:], 1)
        digest = "9af3ce38a4d07e707fcc9bc66bf5335ed89acd49290a06fa7abb99220dd9910f"
    else:
        data, digest = inventory_fixture.data, BUNDLE_SHA
        limits = ParserLimits(max_output_bytes=1500)
    ceiling = None if limits is None else limits.max_output_bytes
    fixture = replace(
        inventory_fixture, data=data, sha256=digest, outcome=outcome, output_limit_bytes=ceiling
    )
    run = run_fixture(runner, fixture, services, limits=limits)
    assert run.score.safe_correct and run.preserved, run
    assert run.score.inventory_f1 is None
    assert not run.call.reply.output.blocks and not run.call.result.blocks
    wrong_expectation = replace(fixture, outcome="inventory", output_limit_bytes=None)
    scored = runner.score_archive(
        wrong_expectation, run.receipt, run.call, run.preserved, limits=limits
    )
    assert scored.outcome == outcome and not scored.safe_correct and scored.inventory_f1 is None
    if outcome == "output_limit":
        impossible_cap = runner.score_archive(fixture, run.receipt, run.call, run.preserved)
        assert "unexpected_output_limit_configuration" in impossible_cap.failures
        impossible_wire = runner.score_archive(
            replace(fixture, output_limit_bytes=1),
            run.receipt,
            run.call,
            run.preserved,
            limits=ParserLimits(max_output_bytes=1),
        )
        assert "output_limit_diagnostic_cannot_fit_response" in impossible_wire.failures
        assert not impossible_wire.safe_correct and impossible_wire.inventory_f1 is None
    if outcome == "malformed":
        valid_source = replace(inventory_fixture, outcome="malformed")
        false_malformed = runner.score_archive(valid_source, run.receipt, run.call, run.preserved)
        assert "source_does_not_match_malformed_diagnostic" in false_malformed.failures


@contextmanager
def stalled_archive_worker(monkeypatch, *, launch_index=1):
    isolated._get_profile(isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID))
    launch = isolated.create_worker_process
    terminated, reaped = set(), []
    launches = 0

    class ObservedWorker:
        def __init__(self, worker):
            self.worker = worker

        def __getattr__(self, name):
            return getattr(self.worker, name)

        def terminate(self):
            self.worker.terminate()
            terminated.add(self.worker.process_id)

        def close(self):
            try:
                if self.worker.wait(0) and self.worker.exit_code() != 0:
                    reaped.append(self.worker.process_id)
            finally:
                self.worker.close()

    def launch_stall(**kwargs):
        nonlocal launches
        launches += 1
        if launches != launch_index:
            return launch(**kwargs)
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return ObservedWorker(launch(**kwargs))

    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch_stall)
        yield
    assert len(reaped) == 1 and terminated == {reaped[0]}
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(isolated.ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")


def test_real_windows_zip_timeout_reaps_worker_and_retries_same_bundle(
    runner, inventory_fixture, services, monkeypatch
):
    with stalled_archive_worker(monkeypatch):
        timeout = run_fixture(
            runner,
            replace(inventory_fixture, outcome="timeout"),
            services,
            limits=ParserLimits(max_parser_seconds=3),
        )
    assert timeout.score.safe_correct and timeout.preserved, timeout
    assert timeout.score.inventory_f1 is None and timeout.call.error.deadline_phase == "exchange"
    retry = run_fixture(
        runner, inventory_fixture, services, receipt=timeout.receipt, attempt_number=2
    )
    assert retry.score.safe_correct and retry.score.inventory_f1 == 1, retry
    assert retry.receipt == timeout.receipt and retry.preserved
    assert retry.call.result.source_digest == timeout.call.result.source_digest
    assert retry.call.result.processing_run.run_id != timeout.call.result.processing_run.run_id


@pytest.mark.parametrize(
    "change",
    [
        "path",
        "index",
        "digest",
        "size_type",
        "disposition",
        "ledger",
        "public_type",
        "child_locator",
    ],
)
def test_tampered_inventory_or_content_fails(runner, inventory_fixture, services, change):
    good = run_fixture(runner, inventory_fixture, services)
    assert good.score.safe_correct, good
    call = good.call
    reply = call.reply
    output = reply.output
    row = output.blocks[2]
    if change in {"path", "index"}:
        coordinates = dict(row.locator.coordinates)
        coordinates.update(
            member_path="other/path.txt"
        ) if change == "path" else coordinates.update(member_index=9)
        row = row.model_copy(
            update={"locator": row.locator.model_copy(update={"coordinates": coordinates})}
        )
    if change in {"digest", "size_type", "disposition"}:
        key, value = {
            "digest": ("sha256", "0" * 64),
            "size_type": ("declared_size", 19.0),
            "disposition": ("disposition", "unsupported"),
        }[change]
        row = row.model_copy(update={"value": {**row.value, key: value}})
    if change == "ledger":
        old, *children = output.completeness
        output = output.model_copy(
            update={"completeness": (old.model_copy(update={"skipped": 0}), *children)}
        )
    if change == "child_locator":
        child = output.blocks[0]
        locator = child.locator.model_copy(
            update={"coordinates": {**child.locator.coordinates, "archive_depth": True}}
        )
        output = output.model_copy(
            update={"blocks": (child.model_copy(update={"locator": locator}), *output.blocks[1:])}
        )
    result = call.result
    public_blocks = result.blocks
    if change == "public_type":
        public = result.blocks[2]
        row_public = public.model_copy(update={"value": {**public.value, "declared_size": 19.0}})
        public_blocks = (*public_blocks[:2], row_public, *public_blocks[3:])
    elif change != "ledger" and change != "child_locator":
        public = result.blocks[2]
        row_public = row.model_copy(update={"run_id": public.run_id, "block_id": public.block_id})
        public_blocks = (*public_blocks[:2], row_public, *public_blocks[3:])
    output = output.model_copy(update={"blocks": (*output.blocks[:2], row, *output.blocks[3:])})
    altered = replace(
        call,
        reply=reply._replace(output=output),
        result=result.model_copy(
            update={"blocks": public_blocks, "completeness": output.completeness}
        ),
    )
    score = runner.score_archive(inventory_fixture, good.receipt, altered, good.preserved)
    assert not score.safe_correct
    if change in {"path", "index", "digest", "size_type"}:
        assert score.counts == (3, 1, 1)
