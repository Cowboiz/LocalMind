"""Windows handle and volume queries, with the CI-only POSIX final-path fallback."""

import ctypes
import os
import stat
import sys
from ctypes import wintypes

DRIVE_UNKNOWN = 0
DRIVE_NO_ROOT_DIR = 1
DRIVE_REMOVABLE = 2
DRIVE_FIXED = 3
DRIVE_REMOTE = 4
DRIVE_CDROM = 5
DRIVE_RAMDISK = 6

EXCLUDED_ATTRIBUTES = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM
CLOUD_ATTRIBUTES = stat.FILE_ATTRIBUTE_OFFLINE | 0x40000 | 0x400000
MAX_PATH_BUFFER = 32_768

if sys.platform == "win32":
    import msvcrt

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    _final_path = _kernel32.GetFinalPathNameByHandleW
    _final_path.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    _final_path.restype = wintypes.DWORD

    _drive_type = _kernel32.GetDriveTypeW
    _drive_type.argtypes = [wintypes.LPCWSTR]
    _drive_type.restype = wintypes.UINT

    _volume_path = _kernel32.GetVolumePathNameW
    _volume_path.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
    _volume_path.restype = wintypes.BOOL

    _volume_information = _kernel32.GetVolumeInformationW
    _volume_information.argtypes = [
        wintypes.LPCWSTR,
        wintypes.LPWSTR,
        wintypes.DWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPDWORD,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    _volume_information.restype = wintypes.BOOL


def get_final_path(fd: int) -> str | None:
    if sys.platform == "win32":
        buffer = ctypes.create_unicode_buffer(MAX_PATH_BUFFER)
        # FILE_NAME_NORMALIZED | VOLUME_NAME_DOS
        length = _final_path(msvcrt.get_osfhandle(fd), buffer, len(buffer), 0)
        if not length:
            raise ctypes.WinError(ctypes.get_last_error())
        if length >= len(buffer):
            raise OSError("The handle path exceeds the supported length.")
        return buffer.value
    if os.path.isdir("/proc/self/fd"):
        return os.readlink(f"/proc/self/fd/{fd}")
    return None


def get_drive_type(drive_root: str) -> int:
    if sys.platform == "win32":
        # UNKNOWN and NO_ROOT_DIR are valid API results that PathGuard refuses.
        return int(_drive_type(drive_root))
    return DRIVE_FIXED


def get_volume_path(path: str) -> str:
    if sys.platform == "win32":
        buffer = ctypes.create_unicode_buffer(MAX_PATH_BUFFER)
        if not _volume_path(path, buffer, len(buffer)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value
    return "/"


def get_filesystem(drive_root: str) -> str:
    if sys.platform == "win32":
        buffer = ctypes.create_unicode_buffer(256)
        if not _volume_information(drive_root, None, 0, None, None, None, buffer, len(buffer)):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value
    return "POSIX"
