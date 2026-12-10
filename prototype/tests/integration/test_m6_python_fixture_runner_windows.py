"""Hand-checked Python inventory controls and live paired worker tests."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from memory_service.core.contracts import ContentDigest, _thaw_json
from memory_service.core.parsing import isolated
from memory_service.core.parsing.isolated import ParserCapacityError
from memory_service.core.parsing.models import ParserLimits
from memory_service.core.parsing.windows_launcher import BASELINE_RUNTIME_ID, TREE_SITTER_RUNTIME_ID

WINDOWS = pytest.mark.skipif(os.name != "nt", reason="requires the Windows AppContainer")
FUNCTION = 'async def কাজ():\r\n    return "বাংলা"'
CLASS = "class Entry:\r\n    def method(self):\r\n        return 42"
SOURCE = "# বাংলা\r\n@decorate\r\n" + FUNCTION + "\r\n\r\n" + CLASS + "\r\n"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_python_fixture

    return run_m6_python_fixture


def python_case(text, declarations=(), *, malformed=False):
    from score_m6_json_fixture import ENGINEERING_AUTHOR
    from score_m6_python_fixture import (
        PYTHON_DIAGNOSTIC,
        PYTHON_FIXTURE_PROTOCOL,
        PYTHON_MEDIA_TYPE,
    )

    data = text.encode("utf-8")
    identity = {
        "source_id": "isolated-python-fixture",
        "sha256": hashlib.sha256(data).hexdigest(),
        "byte_length": len(data),
        "media_type": PYTHON_MEDIA_TYPE,
        "input_family": "code",
        "subtype": "py",
        "lineage_group_id": "isolated-python-fixture",
        "provenance": "synthetic",
        "rights_status": "approved",
        "source_locator_ref": "fixture://rev-01/src/example.py",
    }
    segments = []
    for i, (kind, text) in enumerate(declarations):
        raw = text.encode("utf-8")
        start = data.index(raw)
        segments.append(
            {
                "segment_id": f"declaration-{i}",
                "ordinal": i,
                "segment_type": kind,
                "exact_text": text,
                "verification_status": "verified",
                "expected_route_status": "returned",
                "locator": {"scheme": "byte_offset", "start": start, "end": start + len(raw)},
            }
        )
    return (
        data,
        {**identity, "split": "calibration", "inclusion_status": "included"},
        {
            "schema_version": "m6-parser-reference.v1",
            "annotation_id": "isolated-python-fixture-label",
            "case_id": identity["source_id"],
            "source": identity,
            "evaluation": {
                "split": "calibration",
                "expected_support_status": "unsupported" if malformed else "supported",
                "route_contract_id": PYTHON_DIAGNOSTIC if malformed else None,
            },
            "annotation": {
                "kind": "independent",
                "status": "frozen",
                "protocol_version": PYTHON_FIXTURE_PROTOCOL,
                "reviewer_id": ENGINEERING_AUTHOR,
                "created_at": "2026-12-08T00:00:00Z",
            },
            "units": []
            if malformed
            else [
                {
                    "unit_id": "verified-fixture-file",
                    "ordinal": 0,
                    "unit_type": "code_file",
                    "segments": segments,
                }
            ],
        },
    )


@pytest.fixture
def valid_case(runner):
    return python_case(SOURCE, [("function", FUNCTION), ("class", CLASS)])


@WINDOWS
def test_real_parsers_share_top_level_inventory_without_running_code(runner, valid_case):
    result = runner.run_python_fixture(*valid_case)
    assert (result.path, result.revision) == ("src/example.py", "rev-01")
    baseline, candidate = result.profiles
    assert baseline.profile == "python_ast" and candidate.profile == "python_tree_sitter"
    for run in (baseline, candidate):
        assert run.failure is None and run.score.route_match
        assert run.score.inventory_f1 == 1 and len(run.score.matched) == 2
        assert not run.score.extra and not run.score.missing and not run.score.publishable
    assert baseline.score.matched == candidate.score.matched
    names = [
        (b.value["syntax_node"], b.value.get("module_declaration"))
        for b in candidate.reply.output.blocks
        if b.kind == "python_syntax_node"
    ]
    assert ("decorated_definition", None) in names and ("comment", None) in names
    assert names.count(("function_definition", True)) == 1
    assert names.count(("function_definition", False)) == 1
    start = len("# বাংলা\r\n@decorate\r\n".encode())
    function = next(decl for decl in baseline.score.matched if decl.kind == "function")
    assert (function.start, function.end) == (start, start + len(FUNCTION.encode("utf-8")))


@WINDOWS
def test_real_syntax_error_and_recovery_are_reported_without_inventory_credit(runner):
    text = "broken =\n\ndef usable():\n    return 1\n"
    baseline, candidate = runner.run_python_fixture(*python_case(text, malformed=True)).profiles
    for run in (baseline, candidate):
        assert run.failure is None and run.score.observed_status == "syntax_error"
        assert run.score.route_match and run.score.inventory_f1 is None
        assert run.score.unavailable_reason == "syntax_diagnostic"
    assert len(baseline.reply.output.blocks) == 1 and baseline.reply.output.blocks[0].text == text
    issues, recovered = candidate.reply.output.blocks
    assert issues.kind == "python_syntax_issue"
    assert recovered.value["module_declaration"] is True and recovered.text.startswith("def usable")


@WINDOWS
def test_real_output_caps_preserve_eligible_denominator_for_both_profiles(runner, monkeypatch):
    small = "def first():\n    return 1"
    large = 'def later():\n    return "' + "x" * 16_000 + '"'
    case = python_case(small + "\n\n" + large + "\n", [("function", small), ("function", large)])
    capped = runner.run_python_fixture(*case, limits=ParserLimits(max_output_bytes=4096))
    normal = runner.run_python_fixture(*case)
    baseline, candidate = capped.profiles
    for run in (baseline, candidate):
        assert (
            run.failure is None
            and not run.score.route_match
            and run.score.observed_status == "capped"
        )
    assert baseline.score.inventory_f1 == 0 and len(baseline.score.missing) == 2
    assert (
        candidate.score.inventory_f1 == pytest.approx(2 / 3) and len(candidate.score.missing) == 1
    )
    assert normal.source_sha256 == capped.source_sha256
    assert [run.score.inventory_f1 for run in normal.profiles] == [1, 1]
    output = candidate.reply.output
    (ledger,) = output.completeness
    invalid = candidate.reply._replace(
        output=output.model_copy(
            update={
                "completeness": (ledger.model_copy(update={"failed": 1, "skipped": 0}),),
            }
        )
    )
    monkeypatch.setattr(
        runner,
        "run_fixture_worker",
        lambda *a, runtime_id, **kw: (
            baseline.reply if runtime_id == BASELINE_RUNTIME_ID else invalid,
            None,
        ),
    )
    _, rejected = runner.run_python_fixture(
        *case, limits=ParserLimits(max_output_bytes=4096)
    ).profiles
    assert rejected.failure.category == "invalid_reply" and rejected.score.inventory_f1 is None


@WINDOWS
def test_empty_shared_inventory_stays_unavailable(runner):
    case = python_case("raise RuntimeError('static source only')\n")
    for run in runner.run_python_fixture(*case).profiles:
        assert run.failure is None and run.score.route_match
        assert run.score.inventory_f1 is None and run.score.unavailable_reason == "zero_denominator"


@WINDOWS
def test_top_level_control_flow_does_not_promote_nested_declarations(runner):
    core = "def direct():\n    return 1"
    text = (
        'description = """\ndef embedded():\n    return 2\n"""\n'
        "if flag:\n    @alias\n    def conditional():\n        return 3\n"
        "match flag:\n    case True:\n        class Picked:\n            pass\n" + core + "\n"
    )
    baseline, candidate = runner.run_python_fixture(
        *python_case(text, [("function", core)])
    ).profiles
    for run in (baseline, candidate):
        assert run.failure is None and run.score.inventory_f1 == 1
        assert len(run.score.matched) == 1 and not run.score.extra
    flags = [
        block.value["module_declaration"]
        for block in candidate.reply.output.blocks
        if block.kind == "python_syntax_node" and "module_declaration" in block.value
    ]
    assert flags == [False, False, True]


def test_declaration_inside_string_cannot_be_used_as_scored_reference(runner, monkeypatch):
    mimic = "def embedded():\n    return 2"
    case = python_case(f'description = """\n{mimic}\n"""\n', [("function", mimic)])
    monkeypatch.setattr(
        runner,
        "run_fixture_worker",
        lambda *a, **kw: pytest.fail(
            "a reference inside a string reached the worker",
        ),
    )
    with pytest.raises(runner.ValidationError, match="top-level"):
        runner.run_python_fixture(*case)


@WINDOWS
@pytest.mark.parametrize(
    ("target_runtime", "profile"),
    [(BASELINE_RUNTIME_ID, "python_ast"), (TREE_SITTER_RUNTIME_ID, "python_tree_sitter")],
)
def test_real_timeout_reaps_each_profile_and_releases_both_slots(
    runner,
    valid_case,
    monkeypatch,
    target_runtime,
    profile,
):
    runtime = isolated._resolve_worker_runtime(target_runtime)
    isolated._get_profile(runtime)
    launch_real, exits = isolated.create_worker_process, []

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

    def launch(**kwargs):
        # Both profiles share pythonw.exe. Their isolated import paths and flags differ.
        is_target = (len(kwargs["arguments"]) == 5) == (target_runtime == TREE_SITTER_RUNTIME_ID)
        if is_target:
            kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
            return ObservedWorker(launch_real(**kwargs))
        return launch_real(**kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(isolated, "create_worker_process", launch)
        result = runner.run_python_fixture(*valid_case, limits=ParserLimits(max_parser_seconds=3))
    runs = {run.profile: run for run in result.profiles}
    stalled = runs.pop(profile)
    assert stalled.failure.category == "timeout" and stalled.failure.deadline_phase == "exchange"
    assert stalled.reply is None and stalled.score.inventory_f1 is None
    assert stalled.score.observed_status == "timeout"
    assert len(exits) == 1 and exits[0] not in {None, 0}
    assert next(iter(runs.values())).score.inventory_f1 == 1
    with isolated.parser_capacity_slot(), isolated.parser_capacity_slot():
        with pytest.raises(ParserCapacityError), isolated.parser_capacity_slot():
            pytest.fail("a third slot was available")
    retry = runner.run_python_fixture(*valid_case)
    assert retry.source_sha256 == result.source_sha256
    assert [run.score.inventory_f1 for run in retry.profiles] == [1, 1]


def test_hand_checked_inaccurate_span_counts_as_miss_and_extra(runner, valid_case):
    from score_m6_python_fixture import (
        Declaration,
        PythonObservation,
        prepare_python_fixture,
        score_prepared_python_fixture,
    )

    fixture = prepare_python_fixture(*valid_case)
    class_decl, function_decl = sorted(fixture.expected)
    shortened = Declaration("class", class_decl.start, class_decl.end - 1)
    score = score_prepared_python_fixture(
        fixture, PythonObservation("complete", (function_decl, shortened))
    )
    assert (score.matched, score.missing, score.extra) == (
        (function_decl,),
        (class_decl,),
        (shortened,),
    )
    assert score.inventory_f1 == 0.5


@pytest.mark.parametrize(
    "issue", ["hash", "draft", "revision", "path", "span", "text", "duplicate", "bom"]
)
def test_reference_preflight_bars_worker_launch(runner, valid_case, monkeypatch, issue):
    data, source, reference = valid_case
    segment = reference["units"][0]["segments"][1]
    if issue == "hash":
        data = data.replace(b"42", b"43")
    elif issue == "draft":
        reference["annotation"]["status"] = "draft"
    elif issue == "revision":
        reference["source"]["source_locator_ref"] = "fixture://rev-02/src/example.py"
    elif issue == "path":
        locator = "fixture://rev-01/src/../example.py"
        source["source_locator_ref"] = reference["source"]["source_locator_ref"] = locator
    elif issue == "span":
        segment["locator"]["end"] += 1
    elif issue == "text":
        segment["exact_text"] += " "
    elif issue == "duplicate":
        segment["segment_id"] = reference["units"][0]["segments"][0]["segment_id"]
    else:
        data = b"\xef\xbb\xbf" + data
        identity = {"sha256": hashlib.sha256(data).hexdigest(), "byte_length": len(data)}
        source.update(identity)
        reference["source"].update(identity)
    monkeypatch.setattr(
        runner,
        "run_fixture_worker",
        lambda *a, **kw: pytest.fail(
            "ineligible Python fixture reached the worker",
        ),
    )
    with pytest.raises(runner.ValidationError):
        runner.run_python_fixture(data, source, reference)


@WINDOWS
@pytest.mark.parametrize(
    "fault", ["digest", "ancestry", "location", "duplicate", "identity", "ledger"]
)
def test_inconsistent_candidate_reply_earns_no_score(runner, valid_case, monkeypatch, fault):
    baseline, candidate = runner.run_python_fixture(*valid_case).profiles
    reply = candidate.reply
    output = reply.output
    blocks = list(output.blocks)
    i = next(i for i, block in enumerate(blocks) if block.value.get("module_declaration"))
    block = blocks[i]
    if fault == "digest":
        blocks[i] = block.model_copy(
            update={"source_digest": ContentDigest(algorithm="sha256", value="0" * 64)}
        )
    elif fault == "ancestry":
        value = _thaw_json(block.value)
        value["module_declaration"] = False
        blocks[i] = block.model_copy(update={"value": value})
    elif fault == "location":
        coords = dict(block.locator.coordinates)
        coords["line_start"] += 1
        blocks[i] = block.model_copy(
            update={
                "locator": block.locator.model_copy(update={"coordinates": coords}),
            }
        )
    elif fault == "duplicate":
        blocks.append(block)
        ledger = output.completeness[0]
        output = output.model_copy(
            update={
                "completeness": (
                    ledger.model_copy(
                        update={
                            "expected": len(blocks),
                            "attempted": len(blocks),
                            "completed": len(blocks),
                        }
                    ),
                )
            }
        )
    elif fault == "identity":
        reply = reply._replace(adapter_version="unapproved")
    else:
        output = output.model_copy(update={"completeness": ()})
    reply = reply._replace(output=output.model_copy(update={"blocks": tuple(blocks)}))

    def fake_worker(data, *, filename, media_type, limits, runtime_id):
        assert data == valid_case[0] and filename == "fixture.py"
        assert media_type == "application/octet-stream" and limits == ParserLimits()
        return (baseline.reply if runtime_id == BASELINE_RUNTIME_ID else reply), None

    monkeypatch.setattr(runner, "run_fixture_worker", fake_worker)
    untouched, invalid = runner.run_python_fixture(*valid_case).profiles
    assert untouched.score.inventory_f1 == 1
    assert invalid.failure.category == "invalid_reply" and invalid.score.inventory_f1 is None
