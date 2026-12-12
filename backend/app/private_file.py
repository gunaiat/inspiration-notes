"""Exclusive creation of local secrets with access limited to the owner."""

import os
from pathlib import Path


def _windows_fd(path: Path) -> int:
    # os.open(..., 0o600) does not restrict the ACL on Windows. Set it at creation,
    # before any data is written, without inheriting the directory's permissions.
    import ctypes as ct
    from ctypes.wintypes import BOOL, DWORD, HANDLE, LPCWSTR, LPVOID
    import msvcrt

    class SecurityAttributes(ct.Structure):
        _fields_ = [("size", DWORD), ("descriptor", LPVOID), ("inherit", BOOL)]

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    convert = ct.WinDLL("advapi32", use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [LPCWSTR, DWORD, ct.POINTER(LPVOID), LPVOID]
    create = kernel.CreateFileW
    create.argtypes = [LPCWSTR, DWORD, DWORD, ct.POINTER(SecurityAttributes), DWORD, DWORD, HANDLE]
    create.restype = HANDLE
    descriptor = LPVOID()
    if not convert("D:P(A;;FA;;;OW)", 1, ct.byref(descriptor), None):
        raise ct.WinError(ct.get_last_error())
    try:
        attributes = SecurityAttributes(ct.sizeof(SecurityAttributes), descriptor, False)
        # GENERIC_WRITE, no sharing, CREATE_NEW.
        handle = create(str(path), 0x40000000, 0, ct.byref(attributes), 1, 0, None)
        if handle == HANDLE(-1).value:
            raise ct.WinError(ct.get_last_error())
    finally:
        kernel.LocalFree(descriptor)
    try:
        return msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(HANDLE(handle))
        raise


def create_private_file(path: Path, data: bytes) -> None:
    if os.name == "nt":
        fd = _windows_fd(path)
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
