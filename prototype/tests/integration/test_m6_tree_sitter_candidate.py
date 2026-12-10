"""Feasibility and containment checks for the optional Tree-sitter Python runtime."""

from __future__ import annotations

import json
import os
import shutil
from hashlib import sha256
from importlib.metadata import PackageNotFoundError
from io import BytesIO
from types import SimpleNamespace
from uuid import uuid4

import pytest

from memory_service.core.contracts import ContentDigest, Locator, ProcessingState
from memory_service.core.parsing import (
    candidate_deployment,
    isolated,
    tree_sitter_adapter,
    windows_ipc,
    windows_launcher,
    worker,
)
from memory_service.core.parsing.models import (
    AdapterOutput,
    Detection,
    InputFamily,
    ParseBlock,
    ParserLimits,
)
from memory_service.core.parsing.windows_launcher import (
    BASELINE_RUNTIME_ID,
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    TREE_SITTER_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
    WindowsSandboxError,
    _profile_identity,
    cleanup_appcontainer_profile,
    create_worker_process,
    runtime_profile_lease,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires Windows AppContainer")
VALID = b"# check\n@tag\ndef outer():\n    def inner():\n        return 1\n    return inner\n"
INCOMPLETE = b"pending =\n\ndef usable():\n    return 1\n"


@pytest.fixture
def installed_candidate():
    _, environment, _ = isolated._approved_runtime_roots(TREE_SITTER_RUNTIME_ID)
    if not environment.is_dir():
        pytest.skip("optional Tree-sitter worker environment is not provisioned")
    return isolated._resolve_worker_runtime(TREE_SITTER_RUNTIME_ID)


def _parse(source, filename="snapshot.py", limits=None):
    return isolated.parse_source_isolated(
        source,
        declared_media_type="application/octet-stream",
        source_metadata={"filename": filename},
        limits=limits or ParserLimits(),
        runtime_id=TREE_SITTER_RUNTIME_ID,
    )


def _assert_source_span(block, data):
    span = block.locator.coordinates
    start, end = span["start_byte"], span["end_byte_exclusive"]
    assert 0 <= start <= end <= len(data)
    if block.text is not None:
        assert data[start:end] == block.text.encode("utf-8")
    assert span["line_start"] == data.count(b"\n", 0, start) + 1
    assert span["line_end"] == data.count(b"\n", 0, max(start, end - 1)) + 1
    assert span["column_start_utf8_bytes"] == start - (data.rfind(b"\n", 0, start) + 1)
    assert block.source_digest.value == sha256(data).hexdigest()


def test_candidate_parses_decorator_nested_function_and_comment(installed_candidate, monkeypatch):
    launches = []
    launch_worker = isolated.create_worker_process

    def observe_launch(**kwargs):
        launches.append(kwargs)
        return launch_worker(**kwargs)

    monkeypatch.setattr(isolated, "create_worker_process", observe_launch)
    detection, output, name, version = _parse(VALID)

    assert detection.subtype == "py"
    assert name == "tree-sitter-python-evaluation" and version == "0.27.0+python.0.25.0"
    assert output.status == ProcessingState.COMPLETE and output.completeness[0].is_complete()
    nodes = [(b.value["syntax_node"], b.locator.coordinates["line_start"]) for b in output.blocks]
    assert nodes == [
        ("comment", 1),
        ("decorated_definition", 2),
        ("decorator", 2),
        ("function_definition", 3),
        ("function_definition", 4),
    ]
    for block in output.blocks:
        _assert_source_span(block, VALID)
    launch, = launches
    assert launch["arguments"][:4] == ("-I", "-S", "-B", "-c")
    assert launch["executable"] == installed_candidate.executable
    assert repr(str(installed_candidate.site_packages)) in launch["arguments"][4]
    assert launch["sandbox_level"] == "appcontainer"
    assert launch["memory_limit_bytes"] == ParserLimits().max_worker_memory_bytes
    assert launch["cpu_limit_seconds"] == ParserLimits().max_parser_seconds


def test_candidate_recovers_a_verified_function_after_incomplete_assignment(installed_candidate):
    _, output, _, _ = _parse(INCOMPLETE)

    assert output.status == ProcessingState.PARTIAL
    assert output.completeness[0].failed == 1
    issue, function = output.blocks
    assert issue.kind == "python_syntax_issue" and issue.text is None
    assert issue.locator.coordinates["start_byte"] == 0
    assert issue.locator.coordinates["end_byte_exclusive"] == 9
    assert function.text == "def usable():\n    return 1"
    assert function.locator.coordinates["line_start"] == 3
    for block in output.blocks:
        _assert_source_span(block, INCOMPLETE)


def test_candidate_uses_original_utf8_byte_positions_with_crlf(installed_candidate):
    source = '# বাংলা\r\ndef পরীক্ষা():\r\n    return "কথা"\r\n'.encode()
    _, output, _, _ = _parse(source)

    assert output.status == ProcessingState.COMPLETE
    comment, function = output.blocks
    assert comment.text == "# বাংলা\r"
    assert function.text == 'def পরীক্ষা():\r\n    return "কথা"'
    assert function.locator.coordinates["start_byte"] == source.index(b"def")
    assert function.locator.coordinates["line_start"] == 2
    assert function.locator.coordinates["line_end"] == 3
    for block in output.blocks:
        _assert_source_span(block, source)


def test_candidate_keeps_non_python_and_non_utf8_separate(installed_candidate):
    detection, output, name, _ = _parse(b'{"source":"fixture"}', "snapshot.json")
    assert detection.subtype == "json"
    assert name == "unsupported-content-router"
    assert output.status == ProcessingState.UNSUPPORTED and output.blocks == ()

    non_utf8_python = b"\xfe\xff" + "def demo():\n    return 1\n".encode("utf-16-be")
    _, output, name, _ = _parse(non_utf8_python)
    assert name == "tree-sitter-python-evaluation"
    assert output.status == ProcessingState.UNSUPPORTED and output.blocks == ()
    assert "tree_sitter_requires_utf8" in output.warnings


def test_candidate_retains_bounded_output_and_rejects_oversize_input(installed_candidate):
    source = b"".join(f"def item_{i}():\n    return {i}\n".encode() for i in range(60))
    _, output, _, _ = _parse(source, limits=ParserLimits(max_output_bytes=4096))
    assert output.status == ProcessingState.PARTIAL
    assert "adapter_output_byte_limit_reached" in output.warnings
    assert 0 < len(output.blocks) < 60
    for block in output.blocks:
        _assert_source_span(block, source)

    with pytest.raises(isolated.ParserWorkerError, match="input exceeds"):
        _parse(VALID, limits=ParserLimits(max_input_bytes=12))

    budget = ParserLimits(max_output_bytes=4096)
    _, malformed, _, _ = _parse(b"pending =\n\n" + source, limits=budget)
    assert malformed.status == ProcessingState.PARTIAL
    assert {"adapter_output_byte_limit_reached", "tree_sitter_syntax_error"} <= set(
        malformed.warnings
    )
    assert malformed.completeness[0].expected is None and malformed.completeness[0].failed == 1

def test_missing_candidate_environment_fails_before_profile_setup(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    def unexpected_setup(*args, **kwargs):
        pytest.fail("missing candidate environment reached profile setup")

    monkeypatch.setattr(isolated, "_get_profile", unexpected_setup)
    with pytest.raises(isolated.ParserWorkerError, match="no valid package directory"):
        _parse(VALID)


@pytest.mark.parametrize("mode", ["missing", "wrong-version", "incompatible-grammar"])
def test_unusable_candidate_package_raises_explicit_error(monkeypatch, tmp_path, mode):
    class Installed:
        version = "0.26.0" if mode == "wrong-version" else "0.27.0"

        def locate_file(self, name):
            return tmp_path / name

    def find_distribution(package):
        if mode == "missing":
            raise PackageNotFoundError(package)
        result = Installed()
        if package == "tree-sitter-python":
            result.version = "0.25.0"
        return result

    def set_language(*args):
        raise ValueError("fixture grammar mismatch")

    class Modules:
        Language = staticmethod(set_language)
        language = staticmethod(lambda: None)
        Parser = staticmethod(lambda language: pytest.fail("incompatible language was accepted"))

    monkeypatch.setattr(tree_sitter_adapter, "distribution", find_distribution)
    monkeypatch.setattr(
        tree_sitter_adapter,
        "find_spec",
        lambda name: SimpleNamespace(origin=str(tmp_path / name / "__init__.py")),
    )
    monkeypatch.setattr(tree_sitter_adapter, "import_module", lambda _: Modules())
    with pytest.raises(tree_sitter_adapter.TreeSitterRuntimeError):
        tree_sitter_adapter._load_parser(tmp_path)


def test_candidate_unavailable_is_returned_in_the_worker_frame(monkeypatch, tmp_path):
    response = BytesIO()
    monkeypatch.setattr(windows_ipc, "open_named_pipe_client", lambda name: 1)
    fake_stream = SimpleNamespace(write=response.write, close=lambda: None)
    monkeypatch.setattr(windows_ipc, "WindowsNamedPipeStream", lambda handle: fake_stream)
    monkeypatch.setattr(worker, "_apply_memory_limit", lambda amount: None)
    header = {
        "limits": ParserLimits().model_dump(),
        "include_pyav_media": False,
        "declared_media_type": "application/octet-stream",
        "source_metadata": {"filename": "snapshot.py"},
    }
    monkeypatch.setattr(worker, "_read_request", lambda pipe: (header, VALID))

    def broken_package(root):
        raise tree_sitter_adapter.TreeSitterRuntimeError("unavailable fixture package")

    monkeypatch.setattr(tree_sitter_adapter, "_load_parser", broken_package)
    assert worker.main(
        "fixture-pipe", runtime_id=TREE_SITTER_RUNTIME_ID, package_root=str(tmp_path)
    ) == 0
    framed = response.getvalue()
    assert int.from_bytes(framed[:4], "big") == len(framed) - 4
    assert json.loads(framed[4:]) == {
        "protocol": "m6.parser.worker.v1",
        "error": "tree_sitter_runtime_unavailable",
    }


@pytest.mark.parametrize(
    "fault",
    ["identity", "byte", "line", "text", "digest", "unsupported-route", "running", "missing-span"],
)
def test_candidate_rejects_unverified_worker_evidence(fault):
    data = b"entry = 1\n"
    name, version = tree_sitter_adapter.TREE_SITTER_NAME, tree_sitter_adapter.TREE_SITTER_VERSION
    value = data[:9].decode()
    kind, issue, status = "python_syntax_node", None, ProcessingState.COMPLETE
    source_digest = sha256(data).hexdigest()
    coords = {
        "start_byte": 0, "end_byte_exclusive": 9, "line_start": 1, "line_end": 1,
        "column_start_utf8_bytes": 0,
    }
    if fault == "identity":
        version = "wrong-version"
    elif fault == "byte":
        coords["end_byte_exclusive"] = 99
    elif fault == "line":
        coords["line_start"] = 2
    elif fault == "text":
        value = "entry = 2"
    elif fault == "digest":
        source_digest = "0" * 64
    elif fault == "missing-span":
        kind, issue, status = "python_syntax_issue", {"issue": "missing"}, ProcessingState.PARTIAL
        value = None
    block = ParseBlock(
        block_id="fixture", kind=kind, text=value, value=issue,
        locator=Locator(kind="source_byte_range", coordinates=coords),
        source_digest=ContentDigest(algorithm="sha256", value=source_digest),
        run_id="fixture", selector_version="m6-locator.v1",
    )
    output = AdapterOutput(status=status, blocks=(block,))
    if fault == "unsupported-route":
        name, version = "unsupported-content-router", "0.1.0"
        output = AdapterOutput(status=ProcessingState.UNSUPPORTED)
    elif fault == "running":
        output = AdapterOutput(status=ProcessingState.RUNNING)
    detection = Detection(family=InputFamily.CODE, subtype="py", supported=True, confidence=1)
    with pytest.raises(isolated.ParserWorkerError, match="candidate"):
        isolated._verify_tree_sitter_response(data, detection, output, name, version)


def test_deployment_verification_rejects_changed_native_artifact(installed_candidate, tmp_path):
    root = installed_candidate.environment_root
    config = installed_candidate.source_root.parent / "config" / "m6-tree-sitter-windows-x64.txt"
    shutil.copytree(root / "Lib", tmp_path / "Lib")
    manifest = "m6-tree-sitter-deployment.json"
    shutil.copyfile(root / manifest, tmp_path / manifest)
    candidate_deployment.verify_deployment(tmp_path, config)
    native = next((tmp_path / "Lib" / "site-packages" / "tree_sitter").glob("*.pyd"))
    with native.open("ab") as stream:
        stream.write(b"engineering-integrity-check")
    with pytest.raises(ValueError, match="differs from its verified installation"):
        candidate_deployment.verify_deployment(tmp_path, config)
    candidate_deployment.verify_deployment(root, config)


def test_candidate_cleanup_excludes_active_use_and_keeps_the_baseline(
    installed_candidate, monkeypatch
):
    baseline = isolated._resolve_worker_runtime(BASELINE_RUNTIME_ID)
    isolated._get_profile(baseline)
    isolated._get_profile(installed_candidate)
    _, manifest = _profile_identity(BASELINE_RUNTIME_ID)
    before = manifest.read_bytes()
    with runtime_profile_lease(TREE_SITTER_RUNTIME_ID):
        with pytest.raises(WindowsSandboxError, match="cannot overlap"):
            cleanup_appcontainer_profile(runtime_id=TREE_SITTER_RUNTIME_ID)

    remove_grant = windows_launcher._remove_read_execute

    def interrupted_cleanup(root, sid):
        if root == installed_candidate.environment_root:
            raise WindowsSandboxError("fixture candidate cleanup interrupted")
        remove_grant(root, sid)

    with monkeypatch.context() as patch:
        patch.setattr(windows_launcher, "_remove_read_execute", interrupted_cleanup)
        with pytest.raises(WindowsSandboxError, match="cleanup interrupted"):
            cleanup_appcontainer_profile(runtime_id=TREE_SITTER_RUNTIME_ID)
    candidate_manifest = _profile_identity(TREE_SITTER_RUNTIME_ID)[1]
    assert json.loads(candidate_manifest.read_text(encoding="utf-8"))["cleanup_pending"] is True
    with pytest.raises(isolated.ParserWorkerError, match="profile cannot be used safely"):
        _parse(VALID)
    assert manifest.read_bytes() == before
    cleanup_appcontainer_profile(runtime_id=TREE_SITTER_RUNTIME_ID)

    grant = windows_launcher._grant_read_execute

    def interrupted_grant(root, sid):
        if root == installed_candidate.environment_root:
            raise WindowsSandboxError("fixture candidate grant interrupted")
        grant(root, sid)

    with monkeypatch.context() as patch:
        patch.setattr(windows_launcher, "_grant_read_execute", interrupted_grant)
        with pytest.raises(isolated.ParserWorkerError, match="profile could not be prepared"):
            _parse(VALID)
    assert not _profile_identity(TREE_SITTER_RUNTIME_ID)[1].exists()
    assert manifest.read_bytes() == before

    _, output, name, _ = _parse(VALID)
    assert output.status == ProcessingState.COMPLETE and name == "tree-sitter-python-evaluation"
    _, output, name, _ = isolated.parse_source_isolated(
        VALID,
        declared_media_type="application/octet-stream",
        source_metadata={"filename": "snapshot.py"},
        limits=ParserLimits(),
    )
    assert output.status == ProcessingState.COMPLETE and name == "non-executing-code-parser"
    assert manifest.read_bytes() == before


@pytest.mark.parametrize(
    "runtime_pair",
    [
        (BASELINE_RUNTIME_ID, TREE_SITTER_RUNTIME_ID),
        (BASELINE_RUNTIME_ID, DOCLING_RUNTIME_ID),
        (TREE_SITTER_RUNTIME_ID, DOCLING_RUNTIME_ID),
        (BASELINE_RUNTIME_ID, UNSTRUCTURED_RUNTIME_ID),
        (TREE_SITTER_RUNTIME_ID, UNSTRUCTURED_RUNTIME_ID),
        (DOCLING_RUNTIME_ID, UNSTRUCTURED_RUNTIME_ID),
        (BASELINE_RUNTIME_ID, DOCVORTEX_RUNTIME_ID),
        (TREE_SITTER_RUNTIME_ID, DOCVORTEX_RUNTIME_ID),
        (DOCLING_RUNTIME_ID, DOCVORTEX_RUNTIME_ID),
        (UNSTRUCTURED_RUNTIME_ID, DOCVORTEX_RUNTIME_ID),
    ],
)
def test_profiles_cannot_share_private_packages_or_scratch(monkeypatch, runtime_pair):
    for runtime_id in runtime_pair:
        _, environment, _ = isolated._approved_runtime_roots(runtime_id)
        if not environment.is_dir():
            pytest.skip(f"worker environment {runtime_id} is not provisioned")
    monkeypatch.setattr(isolated, "_PROFILES", {})
    runtimes = [isolated._resolve_worker_runtime(runtime_id) for runtime_id in runtime_pair]
    profiles = [isolated._get_profile(runtime) for runtime in runtimes]
    assert profiles[0].sid_text != profiles[1].sid_text
    assert profiles[0].local_data != profiles[1].local_data
    assert runtimes[0].site_packages != runtimes[1].site_packages
    suffix = uuid4().hex
    package_files = [r.site_packages / f"r3-check-{suffix}.txt" for r in runtimes]
    temp_files = [p.local_data / "Temp" / f"r3-check-{suffix}.txt" for p in profiles]
    shared_file = runtimes[0].python_root / f"r3-shared-check-{suffix}.txt"
    created = package_files + temp_files + [shared_file]
    try:
        for path in created:
            path.write_text("engineering-canary", encoding="ascii")
        for index, (runtime, profile) in enumerate(zip(runtimes, profiles, strict=True)):
            other = 1 - index
            result = temp_files[index].with_suffix(".json")
            created.append(result)
            targets = {
                "own_package": (str(package_files[index]), "rb"),
                "other_package": (str(package_files[other]), "rb"),
                "own_scratch": (str(temp_files[index]), "r+b"),
                "other_scratch": (str(temp_files[other]), "rb"),
                "own_package_write": (str(package_files[index]), "r+b"),
                "shared_python_read": (str(shared_file), "rb"),
                "shared_python_write": (str(shared_file), "r+b"),
            }
            probe = f"""import json
checks = {{}}
for label, (path, mode) in {targets!r}.items():
    try:
        with open(path, mode) as stream:
            checks[label] = stream.read(1) == b'e'
    except OSError:
        checks[label] = False
with open({str(result)!r}, 'w', encoding='utf-8') as stream:
    json.dump(checks, stream)
"""
            worker = create_worker_process(
                executable=runtime.executable,
                arguments=(*runtime.isolation_flags, "-c", probe),
                environment=isolated._worker_environment(runtime, profile),
                cwd=runtime.source_root,
                profile=profile,
                sandbox_level="appcontainer",
                memory_limit_bytes=ParserLimits().max_worker_memory_bytes,
                cpu_limit_seconds=ParserLimits().max_parser_seconds,
            )
            try:
                assert worker.wait(10_000) and worker.exit_code() == 0
            finally:
                worker.close()
            assert json.loads(result.read_text(encoding="utf-8")) == {
                "own_package": True,
                "other_package": False,
                "own_scratch": True,
                "other_scratch": False,
                "own_package_write": False,
                "shared_python_read": True,
                "shared_python_write": False,
            }
    finally:
        for path in created:
            path.unlink(missing_ok=True)
