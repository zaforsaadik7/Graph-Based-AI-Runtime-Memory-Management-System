"""One-request, package-SID-protected local named pipe for AppContainer IPC."""

from __future__ import annotations

import ctypes
import os
import uuid
from ctypes import wintypes

from memory_service.core.parsing.windows_launcher import WindowsSandboxError

_PIPE_ACCESS_DUPLEX = 0x00000003
_PIPE_TYPE_BYTE = 0x00000000
_PIPE_READMODE_BYTE = 0x00000000
_PIPE_WAIT = 0x00000000
_PIPE_REJECT_REMOTE_CLIENTS = 0x00000008
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
_ERROR_PIPE_CONNECTED = 535
_ERROR_MORE_DATA = 234
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_PACKAGE_PIPE_READ_WRITE_SYNCHRONIZE = 0x0012019B
_OPEN_EXISTING = 3
_SECURITY_SQOS_PRESENT = 0x00100000
_SECURITY_IDENTIFICATION = 0x00010000
_PIPE_BUFFER_SIZE = 64 * 1024


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class WindowsNamedPipeServer:
    """A single client may connect using the designated AppContainer package SID."""

    def __init__(self, package_sid: str) -> None:
        self._kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self._advapi = ctypes.WinDLL("advapi32", use_last_error=True)
        self._configure_apis()
        pipe_leaf = f"GraphMemoryM6-{uuid.uuid4().hex}"
        self.name = rf"\\.\pipe\LOCAL\{pipe_leaf}"
        owner_sid = _current_owner_sid(self._advapi, self._kernel)
        session_id = wintypes.DWORD()
        self._kernel.GetCurrentProcessId.restype = wintypes.DWORD
        self._kernel.ProcessIdToSessionId.argtypes = [
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._kernel.ProcessIdToSessionId.restype = wintypes.BOOL
        if not self._kernel.ProcessIdToSessionId(
            self._kernel.GetCurrentProcessId(), ctypes.byref(session_id)
        ):
            raise _last_error("ProcessIdToSessionId failed")
        server_name = (
            rf"\\.\pipe\Sessions\{session_id.value}\AppContainerNamedObjects"
            rf"\{package_sid}\{pipe_leaf}"
        )
        descriptor = wintypes.LPVOID()
        # The host SID satisfies the normal token check; the exact package SID satisfies
        # the restricted-token check. Package rights exclude FILE_CREATE_PIPE_INSTANCE.
        sddl = f"D:P(A;;GA;;;{owner_sid})(A;;0x0012019B;;;{package_sid})S:(ML;;NW;;;LW)"
        if not self._advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(descriptor), None
        ):
            raise _last_error("could not create the parser pipe ACL")
        try:
            security = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
            handle = self._kernel.CreateNamedPipeW(
                server_name,
                _PIPE_ACCESS_DUPLEX | _FILE_FLAG_FIRST_PIPE_INSTANCE,
                _PIPE_TYPE_BYTE | _PIPE_READMODE_BYTE | _PIPE_WAIT | _PIPE_REJECT_REMOTE_CLIENTS,
                1,
                _PIPE_BUFFER_SIZE,
                _PIPE_BUFFER_SIZE,
                0,
                ctypes.byref(security),
            )
        finally:
            self._kernel.LocalFree(descriptor)
        if not handle or handle == _INVALID_HANDLE_VALUE:
            raise _last_error("CreateNamedPipeW failed")
        self.handle = int(handle)
        self.connected = False

    def connect(self) -> None:
        if self._kernel.ConnectNamedPipe(self.handle, None):
            self.connected = True
            return
        error = ctypes.get_last_error()
        if error == _ERROR_PIPE_CONNECTED:
            self.connected = True
            return
        raise WindowsSandboxError(f"ConnectNamedPipe failed: WinError {error}")

    def write_all(self, data: bytes) -> None:
        offset = 0
        while offset < len(data):
            amount = min(_PIPE_BUFFER_SIZE, len(data) - offset)
            written = wintypes.DWORD()
            buffer = ctypes.create_string_buffer(data[offset : offset + amount])
            if not self._kernel.WriteFile(self.handle, buffer, amount, ctypes.byref(written), None):
                raise _last_error("parser named pipe write failed")
            if written.value == 0:
                raise WindowsSandboxError("parser named pipe closed during write")
            offset += written.value

    def read_exact(self, size: int) -> bytes:
        output = bytearray()
        while len(output) < size:
            amount = min(_PIPE_BUFFER_SIZE, size - len(output))
            buffer = ctypes.create_string_buffer(amount)
            received = wintypes.DWORD()
            if not self._kernel.ReadFile(self.handle, buffer, amount, ctypes.byref(received), None):
                error = ctypes.get_last_error()
                if error != _ERROR_MORE_DATA:
                    raise WindowsSandboxError(f"parser named pipe read failed: WinError {error}")
            if received.value == 0:
                raise WindowsSandboxError("parser named pipe closed before the frame completed")
            output.extend(buffer.raw[: received.value])
        return bytes(output)

    def cancel_pending_io(self) -> None:
        if self.handle:
            self._kernel.CancelIoEx(self.handle, None)
            self._kernel.DisconnectNamedPipe(self.handle)

    def close(self) -> None:
        if self.handle:
            self.cancel_pending_io()
            self._kernel.CloseHandle(self.handle)
            self.handle = 0

    def _configure_apis(self) -> None:
        self._advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.DWORD),
        ]
        self._advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        self._kernel.LocalFree.argtypes = [wintypes.HLOCAL]
        self._kernel.LocalFree.restype = wintypes.HLOCAL
        self._kernel.CreateNamedPipeW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(_SecurityAttributes),
        ]
        self._kernel.CreateNamedPipeW.restype = wintypes.HANDLE
        self._kernel.ConnectNamedPipe.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        self._kernel.ConnectNamedPipe.restype = wintypes.BOOL
        self._kernel.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self._kernel.WriteFile.restype = wintypes.BOOL
        self._kernel.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self._kernel.ReadFile.restype = wintypes.BOOL
        self._kernel.CancelIoEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID]
        self._kernel.CancelIoEx.restype = wintypes.BOOL
        self._kernel.DisconnectNamedPipe.argtypes = [wintypes.HANDLE]
        self._kernel.DisconnectNamedPipe.restype = wintypes.BOOL
        self._kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel.CloseHandle.restype = wintypes.BOOL


def open_named_pipe_client(name: str) -> int:
    """Connect the sandbox worker to its unique, parent-created local pipe."""
    if os.name != "nt" or not name.startswith(r"\\.\pipe\LOCAL\GraphMemoryM6-"):
        raise WindowsSandboxError("invalid or unsupported parser pipe name")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel.CreateFileW.restype = wintypes.HANDLE
    handle = kernel.CreateFileW(
        name,
        _PACKAGE_PIPE_READ_WRITE_SYNCHRONIZE,
        0,
        None,
        _OPEN_EXISTING,
        _SECURITY_SQOS_PRESENT | _SECURITY_IDENTIFICATION,
        None,
    )
    if not handle or handle == _INVALID_HANDLE_VALUE:
        raise _last_error("worker could not connect to its parser pipe")
    return int(handle)


class WindowsNamedPipeStream:
    """Small binary stream wrapper over a connected named-pipe client handle."""

    def __init__(self, handle: int) -> None:
        self.handle = handle
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.ReadFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self.kernel.ReadFile.restype = wintypes.BOOL
        self.kernel.WriteFile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPCVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
            wintypes.LPVOID,
        ]
        self.kernel.WriteFile.restype = wintypes.BOOL
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.CloseHandle.restype = wintypes.BOOL

    def read(self, size: int) -> bytes:
        amount = min(size, _PIPE_BUFFER_SIZE)
        if amount <= 0:
            return b""
        buffer = ctypes.create_string_buffer(amount)
        received = wintypes.DWORD()
        if not self.kernel.ReadFile(self.handle, buffer, amount, ctypes.byref(received), None):
            if ctypes.get_last_error() == 109:  # ERROR_BROKEN_PIPE
                return b""
            raise _last_error("worker parser pipe read failed")
        return buffer.raw[: received.value]

    def write(self, data: bytes) -> int:
        offset = 0
        while offset < len(data):
            amount = min(_PIPE_BUFFER_SIZE, len(data) - offset)
            buffer = ctypes.create_string_buffer(data[offset : offset + amount])
            written = wintypes.DWORD()
            if not self.kernel.WriteFile(self.handle, buffer, amount, ctypes.byref(written), None):
                raise _last_error("worker parser pipe write failed")
            if written.value == 0:
                raise WindowsSandboxError("worker parser pipe closed during write")
            offset += written.value
        return len(data)

    def close(self) -> None:
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = 0


def _last_error(message: str) -> WindowsSandboxError:
    return WindowsSandboxError(f"{message}: WinError {ctypes.get_last_error()}")


def _current_owner_sid(advapi: ctypes.WinDLL, kernel: ctypes.WinDLL) -> str:
    """Return the host token owner SID needed for restricted-token pipe access checks."""
    token = wintypes.HANDLE()
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.HANDLE),
    ]
    advapi.OpenProcessToken.restype = wintypes.BOOL
    advapi.GetTokenInformation.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.LPWSTR),
    ]
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):
        raise _last_error("could not open host token for named-pipe ACL")
    try:
        required = wintypes.DWORD()
        advapi.GetTokenInformation(token, 4, None, 0, ctypes.byref(required))  # TokenOwner
        if required.value < ctypes.sizeof(ctypes.c_void_p):
            raise WindowsSandboxError("host token did not return an owner SID")
        owner = ctypes.create_string_buffer(required.value)
        if not advapi.GetTokenInformation(token, 4, owner, required, ctypes.byref(required)):
            raise _last_error("could not read host token owner SID")
        owner_sid_pointer = ctypes.cast(owner, ctypes.POINTER(ctypes.c_void_p))[0]
        owner_sid_text = wintypes.LPWSTR()
        if not advapi.ConvertSidToStringSidW(owner_sid_pointer, ctypes.byref(owner_sid_text)):
            raise _last_error("could not format host token owner SID")
        try:
            return owner_sid_text.value
        finally:
            kernel.LocalFree(owner_sid_text)
    finally:
        kernel.CloseHandle(token)
