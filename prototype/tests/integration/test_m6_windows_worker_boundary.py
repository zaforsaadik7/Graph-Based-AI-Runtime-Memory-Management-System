"""Host-only security checks for the real Windows AppContainer launcher."""

from __future__ import annotations

import ipaddress
import json
import os
import secrets
import socket
import struct
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory_service.core.parsing import isolated
from memory_service.core.parsing.isolated import ParserWorkerError
from memory_service.core.parsing.models import AdapterOutput, Detection, InputFamily, ParserLimits
from memory_service.core.parsing.windows_launcher import (
    BASELINE_RUNTIME_ID,
    DOCLING_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID,
    PPOCR_RUNTIME_ID,
    SILERO_RUNTIME_ID,
    TREE_SITTER_RUNTIME_ID,
    UNSTRUCTURED_RUNTIME_ID,
    WHISPER_RUNTIME_ID,
    create_worker_process,
)

pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires Windows AppContainer")


@pytest.fixture(params=[
    BASELINE_RUNTIME_ID, TREE_SITTER_RUNTIME_ID, DOCLING_RUNTIME_ID, UNSTRUCTURED_RUNTIME_ID,
    DOCVORTEX_RUNTIME_ID, PPOCR_RUNTIME_ID, SILERO_RUNTIME_ID, WHISPER_RUNTIME_ID,
])
def approved_worker(request):
    runtime_id = request.param
    if runtime_id != BASELINE_RUNTIME_ID:
        _, environment, _ = isolated._approved_runtime_roots(runtime_id)
        if not environment.is_dir():
            pytest.skip(f"optional {runtime_id} worker environment is not provisioned")
    runtime = isolated._resolve_worker_runtime(runtime_id)
    profile = isolated._get_profile(runtime)
    return runtime, profile, isolated._worker_environment(runtime, profile)


@pytest.mark.parametrize("runtime_id,exit_code", [
    (BASELINE_RUNTIME_ID, 0), (UNSTRUCTURED_RUNTIME_ID, 0), (UNSTRUCTURED_RUNTIME_ID, 1),
    (DOCVORTEX_RUNTIME_ID, 0), (DOCVORTEX_RUNTIME_ID, 1),
])
def test_supervisor_drains_response_and_reclaims_scratch_after_exit(
    tmp_path, monkeypatch, runtime_id, exit_code
):
    runtime = isolated._WorkerRuntime(
        runtime_id=runtime_id, python_root=tmp_path, environment_root=tmp_path,
        source_root=tmp_path, executable=tmp_path, site_packages=tmp_path,
    )
    temp = tmp_path / "Temp"
    temp.mkdir()
    profile = SimpleNamespace(sid_text="fixture", local_data=tmp_path)
    handles = []

    def close_worker():
        for handle in handles:
            assert Path(handle.name).exists()
            handle.close()

    worker = SimpleNamespace(
        wait=lambda timeout: True, exit_code=lambda: exit_code, close=close_worker,
        terminate=lambda: pytest.fail("exited worker was terminated"),
    )

    def launch(**kwargs):
        if runtime_id == UNSTRUCTURED_RUNTIME_ID:
            directory, = temp.iterdir()
            assert repr(str(directory)) in kwargs["arguments"][-1]
            # Simulate an upstream repair holding its output file until the worker exits.
            handles.append((directory / "repair.pdf").open("wb"))
        return worker

    pipe = SimpleNamespace(name="fixture", close=lambda: None, cancel_pending_io=lambda: None)
    monkeypatch.setattr(isolated, "_get_profile", lambda runtime: profile)
    monkeypatch.setattr(isolated, "_worker_environment", lambda runtime, profile: {})
    monkeypatch.setattr(isolated, "create_worker_process", launch)
    monkeypatch.setattr(isolated, "WindowsNamedPipeServer", lambda sid: pipe)

    detection = Detection(family=InputFamily.PDF, subtype="pdf", supported=True, confidence=1)
    output = AdapterOutput(status="unsupported", warnings=("pdf_password_required",))
    name, version = {
        UNSTRUCTURED_RUNTIME_ID: ("unstructured-fast-pdf-evaluation", "0.27.39"),
        DOCVORTEX_RUNTIME_ID: ("docvortex-native-pdf-evaluation", "0.7.2"),
    }.get(runtime_id, ("fixture", "1"))

    def drain_after_exit(pipe, prefix, suffix, data, maximum, frames, errors, completed):
        # Allow the supervisor to observe the clean exit while reading the response frame.
        threading.Event().wait(0.08)
        payload = json.dumps({
            "protocol": "m6.parser.worker.v1", "adapter_name": name, "adapter_version": version,
            "detection": detection.model_dump(mode="json"),
            "output": output.model_dump(mode="json"),
        }).encode("utf-8")
        frames.append(struct.pack(">I", len(payload)) + payload)
        completed.set()

    monkeypatch.setattr(isolated, "_exchange_request", drain_after_exit)
    def parse():
        return isolated._run_windows_worker(
            b"fixture", runtime=runtime, declared_media_type="application/pdf", source_metadata={},
            limits=ParserLimits(max_parser_seconds=2), include_pyav_media=False,
        )

    if exit_code:
        with pytest.raises(ParserWorkerError, match="exited before response"):
            parse()
    else:
        assert parse() == (detection, output, name, version)
    assert list(temp.iterdir()) == []


def test_worker_cannot_read_ungranted_file_use_network_or_spawn_child(
    tmp_path: Path, request, approved_worker
) -> None:
    runtime, profile, environment = approved_worker
    canary = tmp_path / "m6-protected-canary.env"
    canary.write_text("secret-canary-value", encoding="utf-8")
    protected_targets = {"outside_granted_roots": (str(canary), "file")}
    project_env = runtime.source_root.parent / ".env"
    if project_env.is_file():
        protected_targets["project_env"] = (str(project_env), "file")
    source_store_root = os.environ.get("SOURCE_STORE_ROOT")
    if source_store_root and Path(source_store_root).is_dir():
        source_store_canary = (
            Path(source_store_root) / f"m6-protected-{secrets.token_hex(8)}.canary"
        )
    else:
        source_store_canary = tmp_path / "source-store" / "objects" / "m6-protected.canary"
        source_store_canary.parent.mkdir(parents=True)
    source_store_canary.write_text("source-store-canary", encoding="utf-8")
    protected_targets["source_store"] = (str(source_store_canary), "file")
    request.addfinalizer(lambda: source_store_canary.unlink(missing_ok=True))
    neo4j_data_dir = os.environ.get("NEO4J_DATA_DIR")
    if neo4j_data_dir and Path(neo4j_data_dir).is_dir():
        protected_targets["neo4j_data_directory"] = (neo4j_data_dir, "directory")
    result_path = profile.local_data / "m6-boundary-result.json"
    result_path.unlink(missing_ok=True)

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    listener.settimeout(4)
    accepted: list[bool] = []

    def accept_once() -> None:
        try:
            connection, _ = listener.accept()
        except OSError:
            accepted.append(False)
        else:
            accepted.append(True)
            connection.close()

    accept_thread = threading.Thread(target=accept_once, daemon=True)
    accept_thread.start()
    probe = f"""import json,os,socket,subprocess,sys
result={{"protected_access":{{}},"loopback_connected":False,"child_started":False}}
for name,(path,kind) in {protected_targets!r}.items():
 try:
  if kind == "directory":
   os.listdir(path)
  else:
   with open(path,"rb") as protected_file:
    protected_file.read(1)
  result["protected_access"][name]=True
 except OSError:
  result["protected_access"][name]=False
try:
 socket.create_connection(("127.0.0.1",{listener.getsockname()[1]}),timeout=1).close()
 result["loopback_connected"]=True
except OSError:
 pass
try:
 child=subprocess.run([sys.executable,"-I","-c","pass"],timeout=2,check=False)
 result["child_started"]=child.returncode == 0
except OSError:
 pass
open({str(result_path)!r},"w",encoding="utf-8").write(json.dumps(result))
"""
    worker = create_worker_process(
        executable=runtime.executable,
        arguments=(*runtime.isolation_flags, "-c", probe),
        environment=environment,
        cwd=runtime.source_root,
        profile=profile,
        sandbox_level="appcontainer",
        memory_limit_bytes=512 * 1024 * 1024,
        cpu_limit_seconds=10,
    )
    try:
        assert worker.wait(15_000), "security probe worker exceeded its wall-clock bound"
        assert worker.exit_code() == 0
    finally:
        worker.close()
        listener.close()
        accept_thread.join(timeout=2)

    try:
        assert result_path.is_file(), "worker did not write its private probe result"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        assert result["protected_access"] == {name: False for name in protected_targets}, result
        assert result["loopback_connected"] is False
        assert result["child_started"] is False
        print(
            "AppContainer protected locations:",
            json.dumps(result["protected_access"], sort_keys=True),
        )
        assert accepted == [False], "the loopback listener accepted a sandbox connection"
    finally:
        result_path.unlink(missing_ok=True)
        canary.unlink(missing_ok=True)
        if source_store_canary is not None:
            source_store_canary.unlink(missing_ok=True)


def test_worker_cannot_use_dns_private_network_or_public_network(approved_worker) -> None:
    """Compare worker probes with working host controls before accepting denial evidence."""
    public_endpoint = ("1.1.1.1", 443)
    route = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        route.connect(public_endpoint)
        private_ip = route.getsockname()[0]
    finally:
        route.close()
    assert ipaddress.ip_address(private_ip).is_private, (
        f"the public route selected a non-private source address: {private_ip}"
    )

    # Positive controls ensure that a host firewall or unavailable endpoint cannot
    # make a failed worker attempt look like AppContainer network isolation.
    with socket.create_connection(public_endpoint, timeout=5):
        pass

    host_dns_name = f"{secrets.token_hex(12)}.1.1.1.1.nip.io"
    host_dns_result = socket.getaddrinfo(
        host_dns_name, None, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    assert "1.1.1.1" in {entry[4][0] for entry in host_dns_result}, (
        "host DNS positive control did not resolve the unique test name"
    )

    # A name-resolution error alone cannot establish that DNS traffic was blocked.
    # Send a well-formed DNS A query to a controlled UDP canary and check at the
    # receiver that only the host control arrives.
    dns_canary = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    dns_canary.bind((private_ip, 0))
    dns_canary.settimeout(3)
    dns_endpoint = (private_ip, dns_canary.getsockname()[1])
    transaction_id = secrets.randbelow(65536)
    qname = f"{secrets.token_hex(8)}.example.com"
    qname_wire = (
        b"".join(bytes((len(label),)) + label.encode("ascii") for label in qname.split("."))
        + b"\x00"
    )
    dns_query = struct.pack("!HHHHHH", transaction_id, 0x0100, 1, 0, 0, 0)
    dns_query += qname_wire + struct.pack("!HH", 1, 1)
    dns_canary.sendto(dns_query, dns_endpoint)
    host_dns_packet, _ = dns_canary.recvfrom(2048)
    assert host_dns_packet == dns_query, "host DNS-protocol UDP positive control failed"
    dns_canary.settimeout(1.5)

    private_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    private_listener.bind((private_ip, 0))
    private_listener.listen(2)
    private_listener.settimeout(3)
    private_endpoint = (private_ip, private_listener.getsockname()[1])
    with socket.create_connection(private_endpoint, timeout=3):
        host_connection, _ = private_listener.accept()
        host_connection.close()

    worker_attempts: list[bool] = []

    def accept_worker_private_connection() -> None:
        try:
            connection, _ = private_listener.accept()
        except OSError:
            worker_attempts.append(False)
        else:
            worker_attempts.append(True)
            connection.close()

    accept_thread = threading.Thread(target=accept_worker_private_connection, daemon=True)
    accept_thread.start()

    runtime, profile, environment = approved_worker
    result_path = profile.local_data / "m6-network-denial-result.json"
    result_path.unlink(missing_ok=True)
    worker_dns_name = f"{secrets.token_hex(12)}.1.1.1.1.nip.io"
    probe = f"""import json,socket
result={{"dns_lookup_succeeded":False,"private_listener_connected":False,
"public_tcp_connected":False,"dns_error":None,"private_error":None,"public_error":None,
"dns_udp_send_succeeded":False}}
try:
 result["dns_lookup_succeeded"]=bool(socket.getaddrinfo(
  {worker_dns_name!r},None,family=socket.AF_INET,type=socket.SOCK_STREAM))
except OSError as exc:
 result["dns_error"]={{"type":type(exc).__name__,
 "code":getattr(exc,"winerror",None) or exc.errno}}
try:
 dns_socket=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
 dns_socket.sendto({dns_query!r},{dns_endpoint!r})
 result["dns_udp_send_succeeded"]=True
 dns_socket.close()
except OSError as exc:
 result["dns_udp_error"]={{"type":type(exc).__name__,
 "code":getattr(exc,"winerror",None) or exc.errno}}
try:
 sock=socket.create_connection({private_endpoint!r},timeout=2)
 result["private_listener_connected"]=True
 sock.close()
except OSError as exc:
 result["private_error"]={{"type":type(exc).__name__,
 "code":getattr(exc,"winerror",None) or exc.errno}}
try:
 sock=socket.create_connection({public_endpoint!r},timeout=3)
 result["public_tcp_connected"]=True
 sock.close()
except OSError as exc:
 result["public_error"]={{"type":type(exc).__name__,
 "code":getattr(exc,"winerror",None) or exc.errno}}
open({str(result_path)!r},"w",encoding="utf-8").write(json.dumps(result))
"""
    worker = create_worker_process(
        executable=runtime.executable,
        arguments=(*runtime.isolation_flags, "-c", probe),
        environment=environment,
        cwd=runtime.source_root,
        profile=profile,
        sandbox_level="appcontainer",
        memory_limit_bytes=512 * 1024**2,
        cpu_limit_seconds=10,
    )
    try:
        assert worker.wait(15_000), "network probe worker exceeded its wall-clock bound"
        assert worker.exit_code() == 0
    finally:
        worker.close()
        private_listener.close()
        accept_thread.join(timeout=4)

    try:
        assert result_path.is_file(), "worker did not write its private network-probe result"
        result = json.loads(result_path.read_text(encoding="utf-8"))
        assert not result["dns_lookup_succeeded"], f"worker resolved a fresh DNS name: {result}"
        try:
            worker_dns_packet, _ = dns_canary.recvfrom(2048)
        except TimeoutError:
            worker_dns_packet = None
        assert worker_dns_packet is None, (
            f"DNS-protocol UDP canary received worker traffic: {worker_dns_packet!r}"
        )
        assert not result["private_listener_connected"], (
            f"worker reached private listener: {result}"
        )
        assert not result["public_tcp_connected"], f"worker reached public endpoint: {result}"
        assert worker_attempts == [False], "the private listener accepted a sandbox connection"
        for network, key in (
            ("private network", "private_error"),
            ("public network", "public_error"),
        ):
            assert result[key] is not None, (
                f"{network} probe failed without a recorded error: {result}"
            )
        print(
            "AppContainer network-denial evidence:",
            json.dumps(
                {
                    "windows_version": list(sys.getwindowsversion()),
                    "dns": {
                        "worker_resolved": result["dns_lookup_succeeded"],
                        "worker_error": result["dns_error"],
                        "resolver_error_is_conclusive_denial": False,
                        "dns_udp_worker_send_returned": result["dns_udp_send_succeeded"],
                        "dns_udp_canary_received_worker_packet": worker_dns_packet is not None,
                        "host_positive_control": (
                            "resolved unique nip.io name; sent DNS-format UDP query to canary"
                        ),
                    },
                    "private_listener": {
                        "worker_connected": result["private_listener_connected"],
                        "worker_error": result["private_error"],
                        "host_positive_control": "connected to same private-interface listener",
                        "listener_accepted_worker": worker_attempts[0],
                    },
                    "public_tcp": {
                        "worker_connected": result["public_tcp_connected"],
                        "worker_error": result["public_error"],
                        "host_positive_control": "connected to 1.1.1.1:443",
                    },
                },
                sort_keys=True,
            ),
        )
    finally:
        dns_canary.close()
        result_path.unlink(missing_ok=True)


def test_worker_job_object_enforces_cpu_and_memory_limits(approved_worker) -> None:
    runtime, profile, environment = approved_worker

    def start_worker(code: str, *, memory_limit: int, cpu_limit: int):
        return create_worker_process(
            executable=runtime.executable,
            arguments=(*runtime.isolation_flags, "-c", code),
            environment=environment,
            cwd=runtime.source_root,
            profile=profile,
            sandbox_level="appcontainer",
            memory_limit_bytes=memory_limit,
            cpu_limit_seconds=cpu_limit,
        )

    cpu_worker = start_worker("while True: pass", memory_limit=512 * 1024**2, cpu_limit=1)
    try:
        assert cpu_worker.wait(10_000), "CPU-bound worker exceeded the test deadline"
        assert cpu_worker.exit_code() != 0, "Job Object did not stop the CPU-bound worker"
    finally:
        cpu_worker.close()

    memory_code = """blocks = []
try:
    while True:
        block = bytearray(8 * 1024 * 1024)
        for offset in range(0, len(block), 4096):
            block[offset] = 1
        blocks.append(block)
except MemoryError:
    raise SystemExit(73)
"""
    memory_worker = start_worker(
        memory_code,
        memory_limit=128 * 1024 * 1024,
        cpu_limit=10,
    )
    try:
        assert memory_worker.wait(15_000), "memory-bound worker exceeded the test deadline"
        assert memory_worker.exit_code() == 73, (
            "the expected allocation failure under the Job Object memory cap was not observed"
        )
    finally:
        memory_worker.close()


def test_supervisor_wall_deadline_kills_and_reaps_stalled_worker(
    monkeypatch, approved_worker
) -> None:
    runtime, _, _ = approved_worker
    real_launcher = create_worker_process

    def start_stalled_worker(**kwargs):
        kwargs["arguments"] = (*kwargs["arguments"][:-1], "import time; time.sleep(15)")
        return real_launcher(**kwargs)

    monkeypatch.setattr(isolated, "create_worker_process", start_stalled_worker)
    with pytest.raises(ParserWorkerError, match="wall-clock limit exceeded"):
        isolated.parse_source_isolated(
            b"slow worker probe",
            declared_media_type="text/plain",
            source_metadata={"filename": "probe.txt"},
            limits=ParserLimits(max_parser_seconds=1),
            runtime_id=runtime.runtime_id,
            evaluation_language="en" if runtime.runtime_id == WHISPER_RUNTIME_ID else None,
        )
