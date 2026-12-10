"""Windows AppContainer/LPAC process creation and resource containment."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from memory_service.core.source_store import _AdvisoryFileLock


class WindowsSandboxError(RuntimeError):
    """A required Windows process, profile, or access control could not be applied."""


SandboxLevel = Literal["lpac", "appcontainer"]

BASELINE_RUNTIME_ID = "prototype"
TREE_SITTER_RUNTIME_ID = "tree-sitter-python"
DOCLING_RUNTIME_ID = "docling-parse"
DOCVORTEX_RUNTIME_ID = "docvortex-native-pdf"
PPOCR_RUNTIME_ID = "ppocr-v6-small"
SILERO_RUNTIME_ID = "silero-vad-6-2-3"
WHISPER_RUNTIME_ID = "whisper-base-cpu"
UNSTRUCTURED_RUNTIME_ID = "unstructured-pdf"
_PROFILE_NAMES = {
    BASELINE_RUNTIME_ID: "GraphMemoryRuntimeM6Parser",
    TREE_SITTER_RUNTIME_ID: "GraphMemoryRuntimeM6TreeSitterPython",
    DOCLING_RUNTIME_ID: "GraphMemoryRuntimeM6DoclingParse",
    DOCVORTEX_RUNTIME_ID: "GraphMemoryRuntimeM6DocVortexNativePdf",
    PPOCR_RUNTIME_ID: "GraphMemoryRuntimeM6PpOcrV6Small",
    SILERO_RUNTIME_ID: "GraphMemoryRuntimeM6SileroVad623",
    WHISPER_RUNTIME_ID: "GraphMemoryRuntimeM6WhisperBaseCpu",
    UNSTRUCTURED_RUNTIME_ID: "GraphMemoryRuntimeM6UnstructuredPdf",
}
_CREATE_SUSPENDED = 0x00000004
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_CREATE_NO_WINDOW = 0x08000000
_CREATE_UNICODE_ENVIRONMENT = 0x00000400
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY = 0x0002000E
_PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY = 0x0002000F
_PROCESS_CREATION_CHILD_PROCESS_RESTRICTED = 0x00000001
_PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT = 0x00000001
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_JOB_OBJECT_LIMIT_PROCESS_TIME = 0x00000002
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_INFINITE = 0xFFFFFFFF
_ERROR_ALREADY_EXISTS_HRESULT = 0x800700B7


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", wintypes.LPVOID),
        ("Capabilities", wintypes.LPVOID),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    ]


class _StartupInfo(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.POINTER(ctypes.c_ubyte)),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
    ]


class _StartupInfoEx(ctypes.Structure):
    _fields_ = [("StartupInfo", _StartupInfo), ("lpAttributeList", wintypes.LPVOID)]


class _ProcessInformation(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_ulonglong)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    ]


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


@dataclass(frozen=True)
class AppContainerProfile:
    sid_text: str
    local_data: Path
    acl_roots: tuple[Path, ...]
    runtime_id: str = BASELINE_RUNTIME_ID


class WindowsWorkerProcess:
    """A suspended-created AppContainer worker already assigned to its Job Object."""

    def __init__(
        self,
        *,
        process: int,
        thread: int,
        job: int,
        process_id: int,
    ) -> None:
        self.process = process
        self.thread = thread
        self.job = job
        self.process_id = process_id
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        _configure_kernel_apis(self._kernel)
        self._closed = False

    def wait(self, timeout_ms: int) -> bool:
        result = self._kernel.WaitForSingleObject(self.process, timeout_ms)
        if result == _WAIT_OBJECT_0:
            return True
        if result == _WAIT_TIMEOUT:
            return False
        raise _last_error("WaitForSingleObject failed")

    def exit_code(self) -> int:
        code = wintypes.DWORD()
        if not self._kernel.GetExitCodeProcess(self.process, ctypes.byref(code)):
            raise _last_error("GetExitCodeProcess failed")
        return int(code.value)

    def terminate(self) -> None:
        if self.job and not self._kernel.TerminateJobObject(self.job, 1):
            # The process may have exited between the supervisor check and termination.
            if self.wait(0):
                return
            raise _last_error("TerminateJobObject failed")

    def close(self) -> None:
        if self._closed:
            return
        if self.process and not self.wait(0):
            self.terminate()
            self.wait(_INFINITE)
        if self.thread:
            _close_handle(self.thread)
            self.thread = 0
        if self.process:
            _close_handle(self.process)
            self.process = 0
        if self.job:
            _close_handle(self.job)
            self.job = 0
        self._closed = True


def parser_profile_roots(
    runtime_id: str, python_prefix: Path, venv_root: Path, source_root: Path,
) -> tuple[Path, ...]:
    """Return the only read/execute grants made for this profile."""
    runtime_roots = (venv_root,)
    if runtime_id in {PPOCR_RUNTIME_ID, SILERO_RUNTIME_ID, WHISPER_RUNTIME_ID}:
        runtime_roots = (venv_root / "Lib" / "site-packages", venv_root / "models")
    return tuple(dict.fromkeys(
        root.resolve() for root in (python_prefix, *runtime_roots, source_root)
    ))


def prepare_appcontainer_profile(
    *,
    python_prefix: Path,
    venv_root: Path,
    source_root: Path,
    runtime_id: str = BASELINE_RUNTIME_ID,
) -> AppContainerProfile:
    """Create the named no-capability profile and grant read/execute to runtime paths."""
    if os.name != "nt":
        raise WindowsSandboxError("Windows AppContainer is available only on Windows")
    profile_name, manifest_path = _profile_identity(runtime_id)
    roots = parser_profile_roots(runtime_id, python_prefix, venv_root, source_root)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with _AdvisoryFileLock(manifest_path.parent / "profile-acl.lock"):
        return _prepare_appcontainer_profile(runtime_id, profile_name, manifest_path, roots)


def _prepare_appcontainer_profile(
    runtime_id: str, profile_name: str, manifest_path: Path, roots: tuple[Path, ...]
) -> AppContainerProfile:
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    userenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPCWSTR,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPVOID),
    ]
    userenv.CreateAppContainerProfile.restype = ctypes.c_long
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.LPVOID),
    ]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    userenv.GetAppContainerFolderPath.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    userenv.GetAppContainerFolderPath.restype = ctypes.c_long
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    advapi.FreeSid.argtypes = [wintypes.LPVOID]
    advapi.FreeSid.restype = wintypes.LPVOID
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoTaskMemFree.argtypes = [wintypes.LPVOID]
    ole32.CoTaskMemFree.restype = None

    sid = wintypes.LPVOID()
    hr = userenv.CreateAppContainerProfile(
        profile_name,
        "Graph Memory M6 parser worker",
        "No-network worker for parsing untrusted memory inputs",
        None,
        0,
        ctypes.byref(sid),
    )
    created = hr == 0
    if not created:
        if ctypes.c_uint32(hr).value != _ERROR_ALREADY_EXISTS_HRESULT:
            raise WindowsSandboxError(
                f"CreateAppContainerProfile failed: 0x{ctypes.c_uint32(hr).value:08x}"
            )
        hr = userenv.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(sid))
        if hr != 0:
            raise WindowsSandboxError(
                "DeriveAppContainerSidFromAppContainerName failed: "
                f"0x{ctypes.c_uint32(hr).value:08x}"
            )

    sid_text = wintypes.LPWSTR()
    local_path = wintypes.LPWSTR()
    manifest_created = False
    attempted_grants = []
    try:
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            raise _last_error("ConvertSidToStringSidW failed")
        sid_value = sid_text.value
        hr = userenv.GetAppContainerFolderPath(sid_value, ctypes.byref(local_path))
        if hr != 0:
            raise WindowsSandboxError(
                f"GetAppContainerFolderPath failed: 0x{ctypes.c_uint32(hr).value:08x}"
            )
        local_data = Path(local_path.value)
        (local_data / "Temp").mkdir(parents=True, exist_ok=True)
        manifest_created = _ensure_profile_acl_manifest(
            manifest_path,
            profile_name=profile_name,
            created=created,
            sid=sid_value,
            roots=roots,
        )
        for root in roots:
            if not root.is_dir():
                raise WindowsSandboxError(f"sandbox runtime path is missing: {root}")
            attempted_grants.append(root)
            _grant_read_execute(root, sid_value)
        return AppContainerProfile(sid_value, local_data, roots, runtime_id)
    except Exception:
        if created:
            # Remove any partial grants before deleting the profile created here.
            if sid_text and sid_text.value:
                for root in attempted_grants:
                    _remove_read_execute(root, sid_text.value)
            _delete_profile(userenv, profile_name)
            if manifest_created:
                manifest_path.unlink()
        raise
    finally:
        if sid_text:
            kernel.LocalFree(sid_text)
        if local_path:
            ole32.CoTaskMemFree(local_path)
        if sid:
            advapi.FreeSid(sid)


def cleanup_appcontainer_profile(*, runtime_id: str = BASELINE_RUNTIME_ID) -> None:
    """Remove only this profile's recorded runtime ACL grants, then delete its profile."""
    if os.name != "nt":
        raise WindowsSandboxError("Windows AppContainer is available only on Windows")
    from memory_service.core.parsing.isolated import _approved_runtime_roots

    profile_name, manifest_path = _profile_identity(runtime_id)
    roots = parser_profile_roots(runtime_id, *_approved_runtime_roots(runtime_id))
    with runtime_profile_lease(runtime_id, exclusive=True), _AdvisoryFileLock(
        manifest_path.parent / "profile-acl.lock"
    ):
        if not manifest_path.is_file():
            raise WindowsSandboxError("no managed M6 AppContainer profile manifest exists")
        sid = _derive_profile_sid(profile_name)
        _ensure_profile_acl_manifest(
            manifest_path, profile_name=profile_name, created=False, sid=sid, roots=roots,
            allow_pending_cleanup=True,
        )
        if runtime_id != BASELINE_RUNTIME_ID:
            state = _profile_acl_metadata(profile_name, sid, roots)
            _write_profile_manifest(manifest_path, {**state, "cleanup_pending": True})
        for root in roots:
            if root.exists():
                _remove_read_execute(root, sid)
        _delete_profile(ctypes.WinDLL("userenv", use_last_error=True), profile_name)
        manifest_path.unlink()


@contextmanager
def runtime_profile_lease(runtime_id: str, *, exclusive: bool = False):
    """Keep candidate cleanup exclusive with respect to running candidate workers."""
    if runtime_id == BASELINE_RUNTIME_ID:
        yield
        return
    _, manifest = _profile_identity(runtime_id)
    manifest.parent.mkdir(parents=True, exist_ok=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    generic_read, file_share_read, open_always = 0x80000000, 0x1, 4
    handle = kernel.CreateFileW(
        str(manifest.with_suffix(".use")),
        generic_read,
        0 if exclusive else file_share_read,
        None,
        open_always,
        0,
        None,
    )
    if not handle or handle == ctypes.c_void_p(-1).value:
        raise _last_error("candidate profile use and cleanup cannot overlap")
    try:
        yield
    finally:
        kernel.CloseHandle(handle)


def candidate_profile_is_current(profile: AppContainerProfile) -> bool:
    """Check the cached candidate profile against its manifest while leased."""
    name, path = _profile_identity(profile.runtime_id)
    if not path.is_file():
        return False
    _ensure_profile_acl_manifest(
        path, profile_name=name, created=False, sid=profile.sid_text, roots=profile.acl_roots
    )
    return True


def _derive_profile_sid(profile_name: str) -> str:
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID)
    ]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    advapi.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    advapi.FreeSid.argtypes = [wintypes.LPVOID]
    advapi.FreeSid.restype = wintypes.LPVOID
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    sid = wintypes.LPVOID()
    sid_text = wintypes.LPWSTR()
    hr = userenv.DeriveAppContainerSidFromAppContainerName(profile_name, ctypes.byref(sid))
    if hr != 0:
        raise WindowsSandboxError(f"DeriveAppContainerSidFromAppContainerName failed: {hr:#x}")
    try:
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            raise _last_error("ConvertSidToStringSidW failed")
        return sid_text.value
    finally:
        if sid_text:
            kernel.LocalFree(sid_text)
        advapi.FreeSid(sid)


def _delete_profile(userenv, profile_name: str) -> None:
    userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    userenv.DeleteAppContainerProfile.restype = ctypes.c_long
    hr = userenv.DeleteAppContainerProfile(profile_name)
    if hr != 0:
        raise WindowsSandboxError(
            f"DeleteAppContainerProfile failed: 0x{ctypes.c_uint32(hr).value:08x}"
        )


def create_worker_process(
    *,
    executable: Path,
    arguments: tuple[str, ...],
    environment: dict[str, str],
    cwd: Path,
    profile: AppContainerProfile,
    sandbox_level: SandboxLevel,
    memory_limit_bytes: int,
    cpu_limit_seconds: int,
) -> WindowsWorkerProcess:
    """Create a suspended, no-network sandbox worker; assign limits before resume."""
    if os.name != "nt":
        raise WindowsSandboxError("Windows AppContainer is available only on Windows")
    if not executable.is_file() or not cwd.is_dir():
        raise WindowsSandboxError("worker executable or working directory is missing")
    if sandbox_level not in ("lpac", "appcontainer"):
        raise WindowsSandboxError("unsupported AppContainer security level")

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    _configure_kernel_apis(kernel)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi.ConvertStringSidToSidW.argtypes = [
        wintypes.LPCWSTR,
        ctypes.POINTER(wintypes.LPVOID),
    ]
    advapi.ConvertStringSidToSidW.restype = wintypes.BOOL
    job = _create_job(kernel, memory_limit_bytes, cpu_limit_seconds)
    sid_pointer = wintypes.LPVOID()
    process_info = _ProcessInformation()
    created = False
    try:
        if not advapi.ConvertStringSidToSidW(profile.sid_text, ctypes.byref(sid_pointer)):
            raise _last_error("ConvertStringSidToSidW failed")
        attributes = [
            (
                _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                _SecurityCapabilities(sid_pointer, None, 0, 0),
            ),
            (
                _PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY,
                wintypes.DWORD(_PROCESS_CREATION_CHILD_PROCESS_RESTRICTED),
            ),
        ]
        if sandbox_level == "lpac":
            attributes.append((
                _PROC_THREAD_ATTRIBUTE_ALL_APPLICATION_PACKAGES_POLICY,
                wintypes.DWORD(_PROCESS_CREATION_ALL_APPLICATION_PACKAGES_OPT_OUT),
            ))

        startup = _StartupInfoEx()
        startup.StartupInfo.cb = ctypes.sizeof(_StartupInfoEx)
        command = subprocess.list2cmdline([str(executable), *arguments])
        command_buffer = ctypes.create_unicode_buffer(command)
        env_string = (
            "\0".join(f"{key}={value}" for key, value in sorted(environment.items())) + "\0\0"
        )
        environment_buffer = ctypes.create_unicode_buffer(env_string)
        with _process_attribute_list(kernel, attributes) as attribute_list:
            startup.lpAttributeList = attribute_list
            if not kernel.CreateProcessW(
                str(executable),
                command_buffer,
                None,
                None,
                False,
                _EXTENDED_STARTUPINFO_PRESENT
                | _CREATE_SUSPENDED
                | _CREATE_NO_WINDOW
                | _CREATE_UNICODE_ENVIRONMENT,
                environment_buffer,
                str(cwd),
                ctypes.byref(startup),
                ctypes.byref(process_info),
            ):
                raise _last_error("CreateProcessW for AppContainer worker failed")
            created = True
        if not kernel.AssignProcessToJobObject(job, process_info.hProcess):
            raise _last_error("AssignProcessToJobObject failed before worker resume")
        if kernel.ResumeThread(process_info.hThread) == 0xFFFFFFFF:
            raise _last_error("ResumeThread failed")
        worker = WindowsWorkerProcess(
            process=int(process_info.hProcess),
            thread=int(process_info.hThread),
            job=job,
            process_id=int(process_info.dwProcessId),
        )
        process_info.hProcess = 0
        process_info.hThread = 0
        job = 0
        return worker
    except Exception:
        if created and process_info.hProcess:
            kernel.TerminateProcess(process_info.hProcess, 1)
            kernel.WaitForSingleObject(process_info.hProcess, _INFINITE)
        if process_info.hThread:
            _close_handle(process_info.hThread)
        if process_info.hProcess:
            _close_handle(process_info.hProcess)
        if job:
            _close_handle(job)
        raise
    finally:
        if sid_pointer:
            kernel.LocalFree(sid_pointer)


def _configure_kernel_apis(kernel: ctypes.WinDLL) -> None:
    kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel.SetInformationJobObject.restype = wintypes.BOOL
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.TerminateJobObject.restype = wintypes.BOOL
    kernel.CreateProcessW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.LPCWSTR,
        ctypes.POINTER(_StartupInfoEx),
        ctypes.POINTER(_ProcessInformation),
    ]
    kernel.CreateProcessW.restype = wintypes.BOOL
    kernel.ResumeThread.argtypes = [wintypes.HANDLE]
    kernel.ResumeThread.restype = wintypes.DWORD
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetExitCodeProcess.restype = wintypes.BOOL
    kernel.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel.TerminateProcess.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    kernel.InitializeProcThreadAttributeList.argtypes = [
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel.UpdateProcThreadAttribute.argtypes = [
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.c_size_t,
        wintypes.LPVOID,
        ctypes.c_size_t,
        wintypes.LPVOID,
        wintypes.LPVOID,
    ]
    kernel.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel.DeleteProcThreadAttributeList.argtypes = [wintypes.LPVOID]
    kernel.DeleteProcThreadAttributeList.restype = None


def _create_job(kernel: ctypes.WinDLL, memory_limit: int, cpu_seconds: int) -> int:
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise _last_error("CreateJobObjectW failed")
    info = _ExtendedLimitInformation()
    info.BasicLimitInformation.LimitFlags = (
        _JOB_OBJECT_LIMIT_PROCESS_TIME
        | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
        | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    info.BasicLimitInformation.PerProcessUserTimeLimit = cpu_seconds * 10_000_000
    info.BasicLimitInformation.ActiveProcessLimit = 1
    info.ProcessMemoryLimit = memory_limit
    if not kernel.SetInformationJobObject(
        job,
        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        error = _last_error("SetInformationJobObject failed")
        _close_handle(job)
        raise error
    return int(job)


@contextmanager
def _process_attribute_list(
    kernel: ctypes.WinDLL,
    values: list[tuple[int, _SecurityCapabilities | wintypes.DWORD]],
) -> Iterator[int]:
    required = ctypes.c_size_t()
    count = len(values)
    kernel.InitializeProcThreadAttributeList(None, count, 0, ctypes.byref(required))
    if not required.value:
        raise _last_error("InitializeProcThreadAttributeList sizing failed")
    buffer = ctypes.create_string_buffer(required.value)
    pointer = ctypes.cast(buffer, wintypes.LPVOID)
    if not kernel.InitializeProcThreadAttributeList(pointer, count, 0, ctypes.byref(required)):
        raise _last_error("InitializeProcThreadAttributeList failed")
    # The context owns the backing buffer and values until Windows deletes the list.
    try:
        for key, value in values:
            if not kernel.UpdateProcThreadAttribute(
                pointer, 0, key, ctypes.byref(value), ctypes.sizeof(value), None, None
            ):
                raise _last_error("UpdateProcThreadAttribute failed")
        yield pointer.value
    finally:
        kernel.DeleteProcThreadAttributeList(pointer)


def _ensure_profile_acl_manifest(
    path: Path,
    *,
    profile_name: str,
    created: bool,
    sid: str,
    roots: tuple[Path, ...],
    allow_pending_cleanup: bool = False,
) -> bool:
    expected = _profile_acl_metadata(profile_name, sid, roots)
    if path.exists():
        existing = json.loads(path.read_text(encoding="utf-8"))
        if existing == {**expected, "cleanup_pending": True}:
            if not allow_pending_cleanup:
                raise WindowsSandboxError("candidate profile cleanup must finish before use")
            return False
        if existing != expected:
            raise WindowsSandboxError(
                "existing AppContainer ACL manifest does not match this runtime"
            )
        return False
    if not created:
        raise WindowsSandboxError(
            "AppContainer profile exists without a managed ACL manifest; refusing to alter it"
        )
    _write_profile_manifest(path, expected)
    return True


def _profile_acl_metadata(profile_name: str, sid: str, roots: tuple[Path, ...]) -> dict:
    return {"profile": profile_name, "sid": sid, "acl_roots": [str(root) for root in roots]}


def _write_profile_manifest(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _profile_identity(runtime_id: str) -> tuple[str, Path]:
    name = _PROFILE_NAMES.get(runtime_id)
    if name is None:
        raise WindowsSandboxError("parser AppContainer profile is not approved")
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        raise WindowsSandboxError("LOCALAPPDATA is missing; cannot record reversible ACL changes")
    manifest = "profile-acl.json"
    if runtime_id != BASELINE_RUNTIME_ID:
        manifest = f"{runtime_id}-profile-acl.json"
    return name, Path(local) / "GraphMemoryRuntime" / "M6Parser" / manifest


def _grant_read_execute(root: Path, sid: str) -> None:
    _run_icacls(root, "/grant", f"*{sid}:(OI)(CI)(RX)", "/T")


def _remove_read_execute(root: Path, sid: str) -> None:
    _run_icacls(root, "/remove:g", f"*{sid}", "/T")


def _run_icacls(path: Path, *args: str) -> None:
    completed = subprocess.run(
        ["icacls.exe", str(path), *args, "/C", "/Q"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    if completed.returncode != 0:
        message = completed.stderr.strip()[:300] or completed.stdout.strip()[:300]
        raise WindowsSandboxError(f"icacls failed for {path}: {message}")


def _last_error(message: str) -> WindowsSandboxError:
    return WindowsSandboxError(f"{message}: WinError {ctypes.get_last_error()}")


def _close_handle(handle: int) -> None:
    if handle:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        kernel.CloseHandle(handle)
