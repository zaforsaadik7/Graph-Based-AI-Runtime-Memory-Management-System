import ctypes
import os
import weakref
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import pytest

from memory_service.core.parsing import windows_launcher as launcher

pytestmark = pytest.mark.skipif(os.name != "nt", reason="requires Windows process attribute types")


def _initialize_attribute_list(pointer, count, flags, required):
    if pointer is None:
        ctypes.cast(required, ctypes.POINTER(ctypes.c_size_t)).contents.value = 128
        return False
    return True


def test_attribute_update_failure_keeps_the_other_launch_storage(monkeypatch):
    first_updating = Event()
    second_ready = Event()
    first_failed = Event()
    deleted = []
    buffers = {}
    create_buffer = ctypes.create_string_buffer

    def observe_buffer(size):
        buffer = create_buffer(size)
        buffers[ctypes.addressof(buffer)] = weakref.ref(buffer)
        return buffer

    def update(pointer, flags, key, *_):
        if key == 1:
            first_updating.set()
            assert second_ready.wait(5)
            return False
        return True

    def delete(pointer):
        assert buffers[pointer.value]() is not None
        deleted.append(pointer.value)

    monkeypatch.setattr(launcher.ctypes, "create_string_buffer", observe_buffer)
    kernel = Mock(
        InitializeProcThreadAttributeList=_initialize_attribute_list,
        UpdateProcThreadAttribute=update,
        DeleteProcThreadAttributeList=delete,
    )

    def fail_update():
        with launcher._process_attribute_list(kernel, [(1, launcher.wintypes.DWORD(1))]):
            pytest.fail("a failed attribute update must not permit process creation")

    def finish_update():
        value = launcher.wintypes.DWORD(2)
        value_ref = weakref.ref(value)
        context = launcher._process_attribute_list(kernel, [(2, value)])
        del value
        with context as pointer:
            second_ready.set()
            assert first_failed.wait(5)
            assert len(deleted) == 1 and pointer not in deleted
            assert buffers[pointer]() is not None and value_ref() is not None
        return pointer

    with ThreadPoolExecutor(2) as pool:
        failed = pool.submit(fail_update)
        assert first_updating.wait(5)
        successful = pool.submit(finish_update)
        try:
            with pytest.raises(
                launcher.WindowsSandboxError, match="UpdateProcThreadAttribute failed",
            ):
                failed.result(timeout=6)
        finally:
            first_failed.set()
        successful_pointer = successful.result(timeout=6)

    assert len(deleted) == len(set(deleted)) == 2
    assert successful_pointer == deleted[-1]


@pytest.mark.parametrize("failure", [None, "update", "create", "delete", "assign", "resume"])
def test_worker_launch_disposes_of_its_attributes_sid_and_handles(monkeypatch, tmp_path, failure):
    events = []
    disposed = []
    job, process, thread, pid, sid = 70, 71, 72, 73, 74

    def convert_sid(_text, pointer):
        ctypes.cast(pointer, ctypes.POINTER(ctypes.c_void_p)).contents.value = sid
        return True

    def create_process(*args):
        events.append("create")
        assert not disposed
        if failure == "create":
            return False
        info = ctypes.cast(args[-1], ctypes.POINTER(launcher._ProcessInformation)).contents
        info.hProcess = process
        info.hThread = thread
        info.dwProcessId = pid
        return True

    def assign_job(job_handle, process_handle):
        assert (job_handle, process_handle) == (job, process)
        assert disposed == ["attributes"]
        events.append("assign")
        return failure != "assign"

    def resume_thread(thread_handle):
        assert thread_handle == thread
        events.append("resume")
        return 0xFFFFFFFF if failure == "resume" else 1

    def delete_attributes(pointer):
        disposed.append("attributes")
        if failure == "delete":
            raise RuntimeError("injected attribute cleanup failure")

    kernel = Mock(
        InitializeProcThreadAttributeList=_initialize_attribute_list,
        UpdateProcThreadAttribute=Mock(return_value=failure != "update"),
        DeleteProcThreadAttributeList=delete_attributes,
        LocalFree=Mock(side_effect=lambda pointer: disposed.append(pointer.value)),
        CreateProcessW=create_process,
        AssignProcessToJobObject=assign_job,
        ResumeThread=resume_thread,
        WaitForSingleObject=Mock(return_value=launcher._WAIT_OBJECT_0),
    )
    advapi = Mock(ConvertStringSidToSidW=Mock(side_effect=convert_sid))
    monkeypatch.setattr(
        launcher.ctypes, "WinDLL", lambda name, **_: advapi if name == "advapi32" else kernel,
    )
    monkeypatch.setattr(launcher, "_configure_kernel_apis", lambda kernel: None)
    monkeypatch.setattr(launcher, "_create_job", lambda *args: job)
    closed = []
    monkeypatch.setattr(launcher, "_close_handle", closed.append)
    executable = tmp_path / "worker.exe"
    executable.touch()
    options = {
        "executable": executable,
        "arguments": (),
        "environment": {},
        "cwd": tmp_path,
        "profile": launcher.AppContainerProfile("test-sid", tmp_path, (tmp_path,), "test"),
        "sandbox_level": "appcontainer",
        "memory_limit_bytes": 2 * 1024**3,
        "cpu_limit_seconds": 30,
    }

    match failure:
        case "update":
            with pytest.raises(
                launcher.WindowsSandboxError, match="UpdateProcThreadAttribute failed",
            ):
                launcher.create_worker_process(**options)
            assert closed == [job]
        case "create":
            with pytest.raises(launcher.WindowsSandboxError, match="CreateProcessW"):
                launcher.create_worker_process(**options)
            assert closed == [job]
        case "delete":
            with pytest.raises(RuntimeError, match="injected attribute cleanup failure"):
                launcher.create_worker_process(**options)
            assert closed == [thread, process, job]
        case "assign" | "resume":
            expected = "AssignProcessToJobObject" if failure == "assign" else "ResumeThread"
            with pytest.raises(launcher.WindowsSandboxError, match=expected):
                launcher.create_worker_process(**options)
            assert closed == [thread, process, job]
        case _:
            worker = launcher.create_worker_process(**options)
            assert worker.process_id == pid and not closed
            worker.close()
            worker.close()
            assert closed == [thread, process, job]

    assert disposed == ["attributes", sid]
    assert events == {
        "update": [],
        "create": ["create"],
        "delete": ["create"],
        "assign": ["create", "assign"],
        "resume": ["create", "assign", "resume"],
        None: ["create", "assign", "resume"],
    }[failure]
    if failure in {"delete", "assign", "resume"}:
        kernel.TerminateProcess.assert_called_once_with(process, 1)
        kernel.WaitForSingleObject.assert_called_once_with(process, launcher._INFINITE)
    else:
        kernel.TerminateProcess.assert_not_called()
