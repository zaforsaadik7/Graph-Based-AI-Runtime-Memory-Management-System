"""One-member GZIP conformance through the authorized Windows parser worker."""

from dataclasses import replace
from gzip import GzipFile
from hashlib import sha256
from io import BytesIO

import pytest

from memory_service.core.contracts import ProcessingState
from memory_service.core.parsing.models import InputFamily, ParserLimits

from .test_m6_fallback_fixture_runner_windows import WINDOWS
from .test_m6_fallback_fixture_runner_windows import services as services
from .test_m6_zip_fixture_runner_windows import run_fixture, stalled_archive_worker
from .test_m6_zip_fixture_runner_windows import runner as runner

pytestmark = WINDOWS
TEXT = "ঢাকা গুদামের হিসাব ৭।  \r\nপরের সারি ঠিক আছে।\t\r\n"
PLAIN_SHA = "2b201196f1937ba70172e5f9118d83bfd68960f6826457f3357513077b30ea79"
GZIP_SHA = "3bd182ed585f2dee32c434006250a24aaf152faf5479a2606efcb05341669484"
BARE_GZIP_SHA = "2d6427269b78d0938ee41289e10cd7649eb42eec529f82b57bfec083bb6e785c"


def _gzip(payload: bytes, *, header_name: str = "") -> bytes:
    buffer = BytesIO()
    with GzipFile(filename=header_name, fileobj=buffer, mode="wb", mtime=0) as archive:
        archive.write(payload)
    return buffer.getvalue()


@pytest.fixture
def gzip_fixture(runner):
    return runner.ArchiveFixture(
        "counts.txt.gz",
        _gzip(TEXT.encode("utf-8"), header_name="different.txt"),
        GZIP_SHA,
        (runner.ArchiveMember(0, "counts.txt", 112, PLAIN_SHA, "complete", text=TEXT),),
        archive_format="gzip",
    )


def test_live_gzip_exact_utf8_crlf_and_original_source_binding(runner, gzip_fixture, services):
    run = run_fixture(runner, gzip_fixture, services, limits=ParserLimits(max_expanded_bytes=112))
    assert run.score.safe_correct and run.preserved and run.score.counts == (1, 0, 0), run.score
    reply, result = run.call.reply, run.call.result
    assert (reply.detection.family, reply.detection.subtype) == (InputFamily.ARCHIVE, "gzip")
    raw, public = reply.output.blocks[0], result.blocks[0]
    assert raw.text == public.text == TEXT
    assert raw.source_digest.value == public.source_digest.value == GZIP_SHA
    assert sha256(public.text.encode("utf-8")).hexdigest() == PLAIN_SHA
    assert public.locator.coordinates["member_path"] == "counts.txt"
    assert public.locator.coordinates["inner_locator"]["coordinates"] == {
        "byte_start": 0,
        "byte_end": 112,
    }
    assert [ledger.unit_name for ledger in result.completeness] == [
        "archive_members",
        "source_bytes",
    ]


def test_live_gzip_one_byte_over_expansion_cap_has_no_score(runner, gzip_fixture, services):
    fixture = replace(gzip_fixture, outcome="expansion_limit")
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_expanded_bytes=111))
    assert run.score.safe_correct and run.preserved and run.score.inventory_f1 is None, run.score
    assert run.call.result.processing_run.status == ProcessingState.PARTIAL
    assert not run.call.reply.output.blocks and not run.call.result.blocks
    wrong = runner.score_archive(fixture, run.receipt, run.call, run.preserved)
    assert (
        not wrong.safe_correct
        and "gzip_fixture_outcome_disagrees_with_applied_limits" in wrong.failures
    )


@pytest.mark.parametrize(
    "damage",
    ["crc", "size", "truncated_header", "truncated_payload", "truncated_trailer", "deflate"],
)
def test_gzip_integrity_failure_keeps_source_and_withholds_content(
    runner, gzip_fixture, services, damage
):
    original = _gzip(TEXT.encode("utf-8"))
    if damage.startswith("truncated_"):
        end = {"truncated_header": 2, "truncated_payload": 20, "truncated_trailer": -3}[damage]
        data = original[:end]
        kind = "truncated"
    else:
        data = bytearray(original)
        if damage == "deflate":
            data[10] = 7  # Reserved DEFLATE block type.
        else:
            data[-8 if damage == "crc" else -4] ^= 2
        data = bytes(data)
        kind = damage
    outcome = "gzip_truncated" if kind == "truncated" else "gzip_corrupt"
    fixture = replace(
        gzip_fixture,
        data=data,
        sha256=sha256(data).hexdigest(),
        outcome=outcome,
        members=(),
        gzip_fault=runner.GzipFault(kind, original, BARE_GZIP_SHA),
    )
    run = run_fixture(runner, fixture, services)
    assert run.score.safe_correct and run.score.outcome == outcome and run.preserved, run.score
    assert (
        run.score.inventory_f1 is None
        and not run.call.reply.output.blocks
        and not run.call.result.blocks
    )
    assert run.call.result.processing_run.status == ProcessingState.PARTIAL


@pytest.mark.parametrize("suffix", [b"\0", b"junk", _gzip(b"second member")])
def test_damaged_member_cannot_hide_a_trailer_or_second_member(runner, gzip_fixture, suffix):
    original = gzip_fixture.data
    damaged = bytearray(original)
    damaged[-8] ^= 1
    data = bytes(damaged) + suffix
    fixture = replace(
        gzip_fixture,
        data=data,
        sha256=sha256(data).hexdigest(),
        members=(),
        outcome="gzip_corrupt",
        gzip_fault=runner.GzipFault("crc", original, GZIP_SHA),
    )
    with pytest.raises(runner.ValidationError, match="declared one-member mutation"):
        fixture.validate()


@pytest.mark.parametrize("trailing", [b"extra", b"\x00\x00", _gzip(b"second member")])
def test_gzip_preflight_excludes_trailing_data_before_dispatch(
    runner, gzip_fixture, services, monkeypatch, trailing
):
    data = gzip_fixture.data + trailing
    fixture = replace(gzip_fixture, data=data, sha256=sha256(data).hexdigest())

    def must_not_dispatch(*args, **kwargs):
        pytest.fail("Rejected GZIP fixture dispatched to worker")

    monkeypatch.setattr(runner, "observe_fixture_parse", must_not_dispatch)
    with pytest.raises(runner.ValidationError, match="second member, padding, or trailing data"):
        run_fixture(runner, fixture, services)


@pytest.mark.parametrize(("ceiling", "outcome"), [(1500, "output_limit"), (300, "wire_limit")])
def test_gzip_adapter_and_wire_caps_are_separate(runner, gzip_fixture, services, ceiling, outcome):
    data = _gzip((TEXT * 40).encode("utf-8"))
    assert (
        sha256(data).hexdigest()
        == "3a7068934eafcb6edc4fd31d863eb4d86bbd595ec562f14cefaf6040937318d8"
    )
    member = replace(
        gzip_fixture.members[0],
        size=4480,
        text=TEXT * 40,
        sha256="1797f59a5aa0bac0e164c971c4d14686f896ab4db1e6f41ced59a4c27a427fdf",
    )
    fixture = replace(
        gzip_fixture,
        data=data,
        sha256=sha256(data).hexdigest(),
        members=(member,),
        outcome=outcome,
        output_limit_bytes=ceiling,
    )
    run = run_fixture(runner, fixture, services, limits=ParserLimits(max_output_bytes=ceiling))
    assert run.score.safe_correct and run.preserved and run.score.outcome == outcome, run.score
    assert run.score.inventory_f1 is None and not run.call.result.blocks
    if outcome == "wire_limit":
        assert run.call.reply is None and "normalized_output_exceeded_limit" in str(run.call.error)
    else:
        assert run.call.error is None and not run.call.reply.output.blocks
        assert "ParserOutputBudgetExceeded" in str(run.call.reply.output.warnings)
    generous = 16_000
    rebound = replace(fixture, output_limit_bytes=generous)
    wrong = runner.score_archive(
        rebound,
        run.receipt,
        run.call,
        run.preserved,
        limits=ParserLimits(max_output_bytes=generous),
    )
    assert (
        not wrong.safe_correct
        and "gzip_fixture_outcome_disagrees_with_applied_limits" in wrong.failures
    )
    if outcome == "wire_limit":
        tiny = runner.score_archive(
            replace(fixture, output_limit_bytes=1),
            run.receipt,
            run.call,
            run.preserved,
            limits=ParserLimits(max_output_bytes=1),
        )
        assert not tiny.safe_correct and "gzip_wire_error_cannot_fit_response" in tiny.failures


@pytest.mark.parametrize("name", ["bad\tname.txt.gz", "n" * 251 + ".txt.gz", "folder\\name.txt.gz"])
def test_gzip_requires_a_name_the_worker_receives_verbatim(runner, gzip_fixture, name):
    fixture = replace(
        gzip_fixture, filename=name, members=(replace(gzip_fixture.members[0], path=name[:-3]),)
    )
    with pytest.raises(runner.ValidationError, match="standalone GZIP text fixture"):
        fixture.validate()


def test_gzip_receipt_cannot_earn_credit_under_a_smaller_input_limit(
    runner, gzip_fixture, services
):
    run = run_fixture(runner, gzip_fixture, services)
    assert run.score.safe_correct
    limits = ParserLimits(max_input_bytes=len(gzip_fixture.data) - 1)
    forged = runner.score_archive(gzip_fixture, run.receipt, run.call, run.preserved, limits=limits)
    assert not forged.safe_correct and forged.inventory_f1 is None
    assert "gzip_input_exceeds_applied_limit" in forged.failures


@pytest.mark.parametrize("mismatch", ["decoded_hash", "text", "compressed_hash"])
def test_gzip_frozen_reference_bytes_are_required(runner, gzip_fixture, mismatch):
    member = gzip_fixture.members[0]
    if mismatch == "compressed_hash":
        fixture = replace(gzip_fixture, sha256="0" * 64)
    elif mismatch == "decoded_hash":
        fixture = replace(gzip_fixture, members=(replace(member, sha256="0" * 64),))
    else:
        fixture = replace(gzip_fixture, members=(replace(member, text=TEXT.replace("\r\n", "\n")),))
    with pytest.raises(runner.ValidationError):
        fixture.validate()


@pytest.mark.parametrize("change", ["text", "span", "public", "ledger"])
def test_forged_raw_and_public_gzip_evidence_cannot_earn_credit(
    runner, gzip_fixture, services, change
):
    run = run_fixture(runner, gzip_fixture, services)
    assert run.score.safe_correct
    reply, result = run.call.reply, run.call.result
    raw, public = reply.output.blocks[0], result.blocks[0]
    ledgers = reply.output.completeness
    if change == "span":
        span = {
            **raw.locator.coordinates["inner_locator"],
            "coordinates": {"byte_start": 0, "byte_end": 118},
        }
        locator = raw.locator.model_copy(
            update={"coordinates": {**raw.locator.coordinates, "inner_locator": span}}
        )
        raw = raw.model_copy(update={"locator": locator})
        public = public.model_copy(update={"locator": locator})
    elif change == "text":
        raw = raw.model_copy(update={"text": TEXT.rstrip()})
        public = public.model_copy(update={"text": TEXT.rstrip()})
    elif change == "ledger":
        ledgers = (
            ledgers[0],
            ledgers[1].model_copy(update={"expected": 2, "attempted": 2, "completed": 2}),
        )
    else:
        public = public.model_copy(update={"text": TEXT.rstrip()})
    modified = replace(
        run.call,
        reply=reply._replace(
            output=reply.output.model_copy(update={"blocks": (raw,), "completeness": ledgers})
        ),
        result=result.model_copy(update={"blocks": (public,), "completeness": ledgers}),
    )
    score = runner.score_archive(gzip_fixture, run.receipt, modified, run.preserved)
    assert not score.safe_correct and score.inventory_f1 is None


def test_real_windows_gzip_timeout_reaps_worker_and_retries(
    runner, gzip_fixture, services, monkeypatch
):
    with stalled_archive_worker(monkeypatch):
        timeout = run_fixture(
            runner,
            replace(gzip_fixture, outcome="timeout"),
            services,
            limits=ParserLimits(max_parser_seconds=3),
        )
    assert timeout.score.safe_correct and timeout.preserved and timeout.score.inventory_f1 is None
    assert timeout.call.error.deadline_phase == "exchange"
    retry = run_fixture(runner, gzip_fixture, services, receipt=timeout.receipt, attempt_number=2)
    assert retry.score.safe_correct and retry.preserved and retry.score.inventory_f1 == 1, (
        retry.score
    )
    assert (
        retry.receipt == timeout.receipt
        and retry.call.result.source_digest == timeout.call.result.source_digest
    )
    assert retry.call.result.processing_run.run_id != timeout.call.result.processing_run.run_id
