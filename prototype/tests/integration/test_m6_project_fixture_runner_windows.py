"""Project roster and content evidence through the real Windows worker."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from memory_service.core.parsing.models import InputFamily, ParserLimits
from memory_service.core.source_intake import IdempotencyConflictError, IntakeDeniedError

from .test_m6_fallback_fixture_runner_windows import WINDOWS
from .test_m6_upload_fixture_runner_windows import credentials
from .test_m6_upload_fixture_runner_windows import make_parser as make_parser
from .test_m6_zip_fixture_runner_windows import stalled_archive_worker

pytestmark = WINDOWS
SOURCE = 'def label():\r\n    return "ঢাকা"\r\n'
TOOLS = 'def label():\n    return "tools"\n'
LOG = "event=ready  \r\ncode=004\r\n"
BINARY = b"\x00\xff\x81\x00data"


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[2] / "scripts"))
    import run_m6_project_fixture

    return run_m6_project_fixture


@pytest.fixture
def project(runner):
    expected = []
    supplied = []
    for revision, path, text, size, digest, subtype, col in (
        (
            "r1",
            "src/label.py",
            SOURCE,
            41,
            "acfed14843a4cdba66c45a07a2fefbfe666b7a5ced709cafe4bc455e8473dd5e",
            "py",
            25,
        ),
        (
            "r2",
            "src/label.py",
            SOURCE,
            41,
            "acfed14843a4cdba66c45a07a2fefbfe666b7a5ced709cafe4bc455e8473dd5e",
            "py",
            25,
        ),
        (
            "r2",
            "tools/label.py",
            TOOLS,
            32,
            "0eed8ae88bb089755002a0a909d554e50b2df36509af356835a342d99be7a720",
            "py",
            18,
        ),
        (
            "r2",
            "events/display.log",
            LOG,
            25,
            "820d7ae429bf609889ef1ae3d3f2924310ae30a1f15d5c57f56b487abdc3c7d1",
            "log",
            None,
        ),
        (
            "r2",
            "assets/sample.bin",
            None,
            8,
            "ef708c8ba97fa4381869949a84aa14d16af4361675424e2d349856a997e2dee3",
            "binary",
            None,
        ),
    ):
        identity = runner.ProjectPath("press", revision, path)
        statements = (
            ()
            if col is None
            else (
                runner.StatementReference(
                    "FunctionDef", "label", text.rstrip("\r\n"), 1, 2, 0, col
                ),
            )
        )
        expected.append(
            runner.ProjectFileReference(
                identity,
                size,
                digest,
                (InputFamily.UNKNOWN if text is None else InputFamily.CODE, subtype),
                "unsupported" if text is None else "python" if subtype == "py" else "source_text",
                text,
                None if text is None else 2,
                statements,
            )
        )
        supplied.append(
            runner.SubmittedProjectFile(identity, BINARY if text is None else text.encode())
        )
    return runner.ProjectFixture("project-roster", tuple(expected)), tuple(supplied)


def test_project_paths_revisions_and_content_are_distinct(runner, project, make_parser):
    fixture, files = project
    run = runner.run_project_fixture(
        fixture, tuple(reversed(files)), make_parser(), **credentials()
    )
    assert run.score.safe_correct and run.score.counts == (5, 0, 0), run.score
    assert run.score.checked_content == run.score.matched_content == 4
    assert len({row.receipt.source_id for row in run.rows}) == 5
    one, two = run.rows[-1], run.rows[-2]
    assert one.original.payload_ref == two.original.payload_ref
    assert [row.original.source_metadata["revision"] for row in (one, two)] == ["r1", "r2"]
    assert {row.original.source_metadata["project_path"] for row in run.rows[-3:]} == {
        "src/label.py",
        "tools/label.py",
    }


@pytest.mark.parametrize("revision", ["r3", None, "missing_file"])
def test_missing_and_wrong_revisions_count_separately(runner, project, make_parser, revision):
    fixture, files = project
    submitted = (
        files[1:]
        if revision == "missing_file"
        else (replace(files[0], identity=replace(files[0].identity, revision=revision)), *files[1:])
    )
    run = runner.run_project_fixture(fixture, submitted, make_parser(), **credentials())
    assert not run.score.safe_correct
    assert run.score.counts == (4, int(revision != "missing_file"), 1)


@pytest.mark.parametrize(
    "path", ["./src/label.py", "src/../label.py", "/label.py", "src\\label.py", "src//label.py"]
)
def test_ambiguous_paths_are_rejected_before_intake(runner, project, make_parser, path):
    fixture, files = project
    parser = make_parser()
    file = replace(files[0], identity=replace(files[0].identity, path=path))
    with pytest.raises(runner.ValidationError):
        runner.run_project_fixture(fixture, (file,), parser, **credentials())
    assert not parser.source_intake.repository.receipts


def test_duplicate_replay_and_retry_require_original_identity_and_bytes(
    runner, project, make_parser
):
    fixture, files = project
    parser = make_parser()
    with pytest.raises(runner.ValidationError, match="distinct"):
        runner.run_project_fixture(fixture, (files[0], files[0]), parser, **credentials())
    assert not parser.source_intake.repository.receipts
    initial = runner.run_project_fixture(fixture, (files[0],), parser, **credentials())
    changed = replace(files[0], data=TOOLS.encode())
    with pytest.raises(IdempotencyConflictError):
        runner.run_project_fixture(fixture, (changed,), parser, **credentials())
    for wrong in (files[1], files[2], changed):
        with pytest.raises(runner.ValidationError, match="retry requires"):
            runner.retry_project_file(
                fixture.replay, wrong, initial.rows[0], parser, **credentials()
            )


@pytest.mark.parametrize(
    ("change", "counts"),
    [
        ("path", (4, 1, 1)),
        ("revision", (4, 1, 1)),
        ("alias", (3, 2, 2)),
        ("wrong_run", (5, 0, 0)),
        ("span", (5, 0, 0)),
        ("text", (5, 0, 0)),
    ],
)
def test_false_identity_or_parser_evidence_is_detected(
    runner, project, make_parser, change, counts
):
    fixture, files = project
    run = runner.run_project_fixture(fixture, files, make_parser(), **credentials())
    assert run.score.safe_correct, run.score
    first, second, *others = run.rows
    if change == "alias":
        first = replace(first, receipt=second.receipt)
    elif change in {"path", "revision"}:
        key = "project_path" if change == "path" else "revision"
        value = "tools/label.py" if change == "path" else "r2"
        first = replace(
            first,
            original=first.original.model_copy(
                update={"source_metadata": {**first.original.source_metadata, key: value}}
            ),
        )
    elif change == "wrong_run":
        first = replace(first, call=replace(first.call, result=second.call.result))
    else:
        result = first.call.result
        block, *rest = result.blocks
        if change == "span":
            locator = block.locator.model_copy(
                update={"coordinates": {"line_start": 1, "line_end": 2.0}}
            )
            corrupted = block.model_copy(update={"locator": locator})
        else:
            corrupted = block.model_copy(update={"text": SOURCE.replace("\r\n", "\n")})
        first = replace(
            first,
            call=replace(
                first.call, result=result.model_copy(update={"blocks": (corrupted, *rest)})
            ),
        )
    score = runner.score_project_fixture(
        fixture, (first, second, *others), scope_id=credentials()["scope_id"]
    )
    assert not score.safe_correct and score.counts == counts, score


@pytest.mark.parametrize(
    ("limits", "outcome", "retained"),
    [
        (ParserLimits(max_input_bytes=40), "input_limit", 0),
        (ParserLimits(max_output_bytes=730), "output_empty", 0),
        (ParserLimits(max_output_bytes=1230), "output_prefix", 1),
        (ParserLimits(max_output_bytes=300), "wire_limit", 0),
    ],
)
def test_project_limits_keep_inventory_and_check_output_envelopes(
    runner, project, make_parser, limits, outcome, retained
):
    fixture, files = project
    fixture = replace(fixture, expected=(replace(fixture.expected[0], outcome=outcome),))
    run = runner.run_project_fixture(
        fixture, files[:1], make_parser(limits=limits), **credentials()
    )
    assert run.score.safe_correct and run.score.inventory_f1 == 1, (run.score, run.rows[0].call)
    call = run.rows[0].call
    assert len(call.result.blocks) == retained
    assert bool(call.inputs) == (outcome != "input_limit")
    if retained:
        assert call.result.blocks[0].text == SOURCE and run.score.matched_content == 1
    altered = replace(run.rows[0], limits=ParserLimits())
    score = runner.score_project_fixture(fixture, (altered,), scope_id=credentials()["scope_id"])
    assert not score.safe_correct and score.inventory_f1 == 1


def test_real_windows_project_timeout_allows_siblings_and_same_receipt_retry(
    runner, project, make_parser, monkeypatch
):
    fixture, files = project
    parser = make_parser(limits=ParserLimits(max_parser_seconds=3))
    stalled = replace(
        fixture,
        expected=(
            fixture.expected[0],
            replace(fixture.expected[1], outcome="timeout"),
            *fixture.expected[2:],
        ),
    )
    with stalled_archive_worker(monkeypatch, launch_index=2):
        run = runner.run_project_fixture(stalled, files, parser, **credentials())
    assert run.score.safe_correct and run.score.inventory_f1 == 1, run.score
    first, failed, *siblings = run.rows
    assert failed.call.error.deadline_phase == "exchange" and not failed.call.result.blocks
    assert all(row.call.reply is not None for row in siblings)
    retry = runner.retry_project_file(fixture.replay, files[1], failed, parser, **credentials())
    assert retry.receipt == failed.receipt and retry.data == failed.data
    assert retry.call.result.processing_run.run_id != failed.call.result.processing_run.run_id
    score = runner.score_project_fixture(
        fixture, (first, retry, *siblings), scope_id=credentials()["scope_id"]
    )
    assert score.safe_correct and score.matched_content == 4, score


@pytest.mark.parametrize("change", ["duplicate", "missing", "invented"])
def test_python_statement_reference_requires_the_exact_top_level_roster(
    runner, project, make_parser, change
):
    fixture, files = project
    reference = fixture.expected[0]
    (label,) = reference.statements
    labels = {
        "duplicate": (label, label),
        "missing": (),
        "invented": (replace(label, kind="ClassDef"),),
    }[change]
    fixture = replace(fixture, expected=(replace(reference, statements=labels),))
    parser = make_parser()
    with pytest.raises(runner.ValidationError, match="each top-level statement once"):
        runner.run_project_fixture(fixture, files[:1], parser, **credentials())
    assert not parser.source_intake.repository.receipts


@pytest.mark.parametrize("outcome", ["input_limit", "timeout"])
def test_project_diagnostic_reference_cannot_bypass_content_route(
    runner, project, make_parser, outcome
):
    fixture, files = project
    data = b'{"status": "ready"}\n'
    reference = replace(
        fixture.expected[0],
        outcome=outcome,
        text=data.decode(),
        size=len(data),
        sha256=sha256(data).hexdigest(),
        line_end=1,
        statements=(),
    )
    parser = make_parser(limits=ParserLimits(max_input_bytes=4))
    with pytest.raises(runner.ValidationError, match="frozen route"):
        runner.run_project_fixture(
            replace(fixture, expected=(reference,)),
            (replace(files[0], data=data),),
            parser,
            **credentials(),
        )
    assert not parser.source_intake.repository.receipts


def test_project_readback_authorization_denial_propagates(
    runner, project, make_parser, monkeypatch
):
    fixture, files = project
    parser = make_parser()
    read_source = parser.source_intake.read_source
    reads = 0

    def deny_readback(**kwargs):
        nonlocal reads
        reads += 1
        if reads == 2:
            raise IntakeDeniedError("readback permission revoked")
        return read_source(**kwargs)

    monkeypatch.setattr(parser.source_intake, "read_source", deny_readback)
    with pytest.raises(IntakeDeniedError, match="permission revoked"):
        runner.run_project_fixture(fixture, files[:1], parser, **credentials())
    assert reads == 2
